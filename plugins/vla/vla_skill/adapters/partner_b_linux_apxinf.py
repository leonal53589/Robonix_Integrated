"""Partner B adapter: Linux SocketCAN + RealSense + APXinf/OpenPI policy server."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import VlaSkillConfig, check_tcp_endpoint, ensure_songling_paths
from .base import FallbackActionSmoother
from .mock_adapter import MockVlaPolicy


def _load_toolkit():
    ensure_songling_paths()
    from piperx_toolkit import DualPiperXEnv
    from piperx_toolkit.deploy.openpi_remote import OpenPIRemotePolicy
    from piperx_toolkit.deploy.policy_runner import BimanualActionSmoother
    from piperx_toolkit.deploy.preflight import (
        apply_desktop_config,
        validate_execution_safety_flags,
    )
    from piperx_toolkit.utils.config import load_env_config

    return (
        DualPiperXEnv,
        OpenPIRemotePolicy,
        BimanualActionSmoother,
        load_env_config,
        apply_desktop_config,
        validate_execution_safety_flags,
    )


# Exposed at module scope so tests can monkeypatch OpenPIRemotePolicy cleanly.
OpenPIRemotePolicy = None  # type: ignore[assignment]


class PartnerBLinuxApxinfAdapter:
    """Adapter wrapping SongLing_Arm's Linux SocketCAN + OpenPI/APXinf deployment stack."""

    name = "partner_b_linux_apxinf"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.backend == "windows_can" or config.policy_mode == "act":
            return (
                False,
                f"partner_b_linux_apxinf 不支持 backend={config.backend!r} / policy_mode={config.policy_mode!r}",
            )
        if config.policy_mode == "openpi":
            return check_tcp_endpoint(config.policy_host, config.policy_port, timeout_s=3.0)
        return True, f"partner_b adapter ready (policy_mode={config.policy_mode})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        (
            DualPiperXEnv,
            _,
            _,
            load_env_config,
            apply_desktop_config,
            validate_execution_safety_flags,
        ) = _load_toolkit()
        env_cfg = load_env_config(
            config.env_config_path,
            backend=config.backend,
            camera_backend=config.camera_backend,
        )
        for cam_cfg in env_cfg.cameras.values():
            cam_cfg.backend = config.camera_backend

        if config.desktop_config_path:
            desktop_path = Path(config.desktop_config_path)
            if config.backend == "sdk" or desktop_path.is_file():
                apply_desktop_config(
                    env_cfg,
                    desktop_path,
                    camera_backend=config.camera_backend,
                    require_both_arms=bool(config.backend == "sdk" and not (config.left_can and config.right_can)),
                )

        if config.left_can:
            env_cfg.left_can = config.left_can
        if config.right_can:
            env_cfg.right_can = config.right_can

        validate_execution_safety_flags(
            execute=execute,
            backend=config.backend,
            camera_backend=config.camera_backend,
            allow_teaching_mode=not config.guard_motion_mode,
        )
        if config.backend == "sdk":
            if env_cfg.left_can == env_cfg.right_can:
                raise ValueError(f"左右臂 CAN 端口重复 ({env_cfg.left_can!r})，拒绝启动")
            if execute and config.policy_mode == "mock":
                raise ValueError("实机执行模式（backend='sdk', execute=True）禁止使用 mock 策略")

        env_cfg.enable_on_connect = False
        env_cfg.gripper_unit = config.gripper_unit
        env_cfg.speed_ratio = int(config.speed_ratio)
        return DualPiperXEnv(env_cfg, auto_connect=False)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        if execute and config.backend == "sdk" and config.policy_mode == "mock":
            raise ValueError("实机执行模式（backend='sdk', execute=True）禁止使用 mock 策略")
        if config.policy_mode == "mock":
            return MockVlaPolicy(prompt=prompt, action_dim=config.action_dim)
        remote_cls = OpenPIRemotePolicy
        if remote_cls is None:
            _, remote_cls, _, _, _, _ = _load_toolkit()
        return remote_cls(
            host=config.policy_host,
            port=config.policy_port,
            prompt=prompt,
            observation_format=config.observation_format,
            resize=config.image_resize,
            action_dim=config.action_dim,
            chunk_size=config.chunk_size,
            exec_chunk_size=config.exec_chunk_size,
            async_prefetch=config.async_prefetch,
            prefetch_lead_steps=config.prefetch_lead_steps,
            blend_steps=config.chunk_blend_steps,
            infer_timeout_s=min(float(config.infer_timeout_s), float(config.default_timeout_s)),
            control_hz=config.hz,
            require_all_cameras=bool(execute and config.backend == "sdk"),
        )

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        if not config.smooth_actions:
            return None
        gripper_max = 0.07 if config.gripper_unit == "meter" else 1.0
        try:
            _, _, BimanualActionSmoother, _, _, _ = _load_toolkit()
            return BimanualActionSmoother(
                action_mode=config.action_mode,
                max_joint_delta_rad=config.max_joint_delta_rad,
                max_gripper_delta=config.max_gripper_delta,
                gripper_min=0.0,
                gripper_max=gripper_max,
                lowpass_alpha=config.lowpass_alpha,
            )
        except ImportError:
            if config.backend == "sdk":
                raise RuntimeError(
                    "实机模式（backend='sdk'）无法导入 piperx_toolkit.BimanualActionSmoother，禁止静默降级为 FallbackActionSmoother"
                )
            return FallbackActionSmoother(
                max_joint_delta_rad=config.max_joint_delta_rad,
                max_gripper_delta=config.max_gripper_delta,
                gripper_min=0.0,
                gripper_max=gripper_max,
                lowpass_alpha=config.lowpass_alpha,
            )
