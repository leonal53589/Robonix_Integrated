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
    from piperx_toolkit.env.cameras import CameraConfig
    from piperx_toolkit.utils.config import load_env_config

    return DualPiperXEnv, OpenPIRemotePolicy, BimanualActionSmoother, CameraConfig, load_env_config


# Exposed at module scope so tests can monkeypatch OpenPIRemotePolicy cleanly.
OpenPIRemotePolicy = None  # type: ignore[assignment]


class PartnerBLinuxApxinfAdapter:
    """Adapter wrapping SongLing_Arm's Linux SocketCAN + OpenPI/APXinf deployment stack."""

    name = "partner_b_linux_apxinf"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.policy_mode == "openpi":
            return check_tcp_endpoint(config.policy_host, config.policy_port, timeout_s=3.0)
        return True, f"partner_b adapter ready (policy_mode={config.policy_mode})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        DualPiperXEnv, _, _, CameraConfig, load_env_config = _load_toolkit()
        env_cfg = load_env_config(
            config.env_config_path,
            backend=config.backend,
            camera_backend=config.camera_backend,
        )
        for cam_cfg in env_cfg.cameras.values():
            cam_cfg.backend = config.camera_backend

        if config.desktop_config_path:
            from piperx_toolkit.can_input import socketcan_ports
            from ui.device_mapping import arm_pairs, load_device_settings

            settings = load_device_settings(Path(config.desktop_config_path))
            if settings:
                pairs = arm_pairs(settings)
                ports = socketcan_ports()
                for side in ("left", "right"):
                    if side in pairs:
                        port_key = pairs[side].port
                        setattr(env_cfg, f"{side}_can", ports.get(port_key, port_key))
                cameras: dict[str, Any] = {}
                for cam in ("front", "left_wrist", "right_wrist"):
                    serial = settings.get(cam)
                    if serial:
                        base = env_cfg.cameras.get(cam)
                        cameras[cam] = CameraConfig(
                            name=cam,
                            backend=config.camera_backend,
                            device=str(serial)
                            if config.camera_backend == "realsense"
                            else (base.device if base else 0),
                            width=base.width if base else 640,
                            height=base.height if base else 480,
                            fps=base.fps if base else 30,
                            max_frame_age_s=base.max_frame_age_s if base else 0.5,
                        )
                if cameras:
                    env_cfg.cameras = cameras

        if config.left_can:
            env_cfg.left_can = config.left_can
        if config.right_can:
            env_cfg.right_can = config.right_can

        if config.backend == "sdk":
            if env_cfg.left_can == env_cfg.right_can:
                raise ValueError(f"左右臂 CAN 端口重复 ({env_cfg.left_can!r})，拒绝启动")
            if execute and config.camera_backend == "mock":
                raise ValueError("实机执行模式（backend='sdk', execute=True）禁止使用 mock 相机")
            if execute and config.policy_mode == "mock":
                raise ValueError("实机执行模式（backend='sdk', execute=True）禁止使用 mock 策略")
            if execute and not config.guard_motion_mode:
                raise ValueError("实机执行模式（backend='sdk', execute=True）禁止关闭 guard_motion_mode")

        env_cfg.enable_on_connect = False
        env_cfg.gripper_unit = config.gripper_unit
        env_cfg.speed_ratio = config.speed_ratio
        return DualPiperXEnv(env_cfg, auto_connect=False)

    def build_policy(self, config: VlaSkillConfig, prompt: str) -> Any:
        if config.policy_mode == "mock":
            return MockVlaPolicy(prompt=prompt, action_dim=config.action_dim)
        remote_cls = OpenPIRemotePolicy
        if remote_cls is None:
            _, remote_cls, _, _, _ = _load_toolkit()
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
            infer_timeout_s=min(5.0, float(config.default_timeout_s)),
            control_hz=config.hz,
            require_all_cameras=bool(config.allow_execute and config.backend == "sdk"),
        )

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        if not config.smooth_actions:
            return None
        try:
            _, _, BimanualActionSmoother, _, _ = _load_toolkit()
            return BimanualActionSmoother(
                action_mode=config.action_mode,
                max_joint_delta_rad=config.max_joint_delta_rad,
                max_gripper_delta=config.max_gripper_delta,
                gripper_min=0.0,
                gripper_max=0.08 if config.gripper_unit == "meter" else 1.0,
                lowpass_alpha=config.lowpass_alpha,
            )
        except ImportError:
            return FallbackActionSmoother(
                max_joint_delta_rad=config.max_joint_delta_rad,
                max_gripper_delta=config.max_gripper_delta,
                gripper_min=0.0,
                gripper_max=0.08 if config.gripper_unit == "meter" else 1.0,
                lowpass_alpha=config.lowpass_alpha,
            )
