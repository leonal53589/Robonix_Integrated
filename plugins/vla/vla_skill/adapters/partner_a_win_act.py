"""Partner A adapter: Windows candle CAN + ACT / Windows policy server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ..config import SONGLING_ROOT, TOOLKIT_ROOT, VlaSkillConfig, check_tcp_endpoint, ensure_songling_paths
from .base import FallbackActionSmoother
from .mock_adapter import MockDualArmEnv, MockVlaPolicy


def validate_act_server_metadata(metadata: dict[str, Any]) -> tuple[int, int]:
    """Mirror SongLing_Arm/act/live_inference_windows.py metadata constraints."""
    if metadata.get("model_type") != "act" or metadata.get("action_horizon") != 50:
        raise ValueError("ACT client requires the ACT server on port 8002 (model_type='act', action_horizon=50)")
    if metadata.get("joint_unit") != "radian" or metadata.get("gripper_unit") != "meter":
        raise ValueError("ACT server uses incompatible physical units")
    image_size = metadata.get("image_size") or (240, 320)
    return int(image_size[0]), int(image_size[1])


class _ActRemotePolicyProxy:
    """Thin WebSocket/OpenPI-compatible proxy targeting Partner A's ACT/OpenPI server."""

    def __init__(self, config: VlaSkillConfig, prompt: str) -> None:
        self.config = config
        self.prompt = prompt
        ensure_songling_paths()
        from openpi_client import websocket_client_policy

        self._client = websocket_client_policy.WebsocketClientPolicy(
            host=config.policy_host,
            port=config.policy_port,
        )
        metadata = {}
        if hasattr(self._client, "get_server_metadata"):
            metadata = self._client.get_server_metadata() or {}
        if config.policy_mode == "act" and metadata:
            validate_act_server_metadata(metadata)
        self._metadata = metadata
        self._queue: list[Any] = []

    def get_server_metadata(self) -> dict[str, Any]:
        return dict(self._metadata)

    def needs_images(self) -> bool:
        return len(self._queue) == 0

    def predict(self, images: dict[str, Any], state: Any):
        if not self._queue:
            obs = {
                "prompt": self.prompt,
                "state": state,
                "images": {
                    key.removesuffix("_color"): img.transpose(2, 0, 1)
                    if getattr(img, "ndim", 0) == 3 and img.shape[-1] == 3
                    else img
                    for key, img in images.items()
                },
            }
            result = self._client.infer(obs)
            actions = result.get("actions")
            if actions is None:
                raise RuntimeError(f"ACT/OpenPI server response missing 'actions': {list(result)}")
            self._queue = list(actions[: max(1, self.config.exec_chunk_size)])
        return self._queue.pop(0)

    def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            close_fn()


class _WindowsPreviewMockEnv(MockDualArmEnv):
    """Dry-run / non-actuating env for Windows ACT offline checks."""

    def connect(self) -> None:
        if self.config.backend == "windows_can" and sys.platform != "win32":
            raise RuntimeError(
                "partner_a_win_act backend='windows_can' 仅支持在 Windows 宿主机运行物理 CAN；"
                "在 Linux 上验证请使用 backend='mock' 做 dry-run"
            )
        super().connect()


def build_windows_deploy_argv(
    config: VlaSkillConfig,
    prompt: str,
    *,
    execute: bool,
    timeout_s: float,
    python_executable: str = sys.executable,
) -> list[str]:
    """Build Partner A's exact CLI invocation for deploy_act.py / deploy_policy.py."""
    script = (
        SONGLING_ROOT / "deploy_act.py"
        if config.policy_mode == "act"
        else SONGLING_ROOT / "deploy_policy.py"
    )
    argv = [
        python_executable,
        "-B",
        str(script),
        "--execute" if execute else "--preview",
        "--headless",
        "--duration",
        f"{max(1.0, float(timeout_s)):.2f}",
        "--host",
        config.policy_host,
        "--port",
        str(int(config.policy_port)),
        "--inference-hz",
        f"{max(0.0, float(config.hz)):.2f}",
    ]
    if prompt.strip():
        argv.extend(["--prompt", prompt.strip()])
    return argv


class PartnerAWinActAdapter:
    """Adapter for Partner A's Windows desktop dual-arm workstation (ACT & candle CAN)."""

    name = "partner_a_win_act"

    def __init__(self, *, process_factory: Callable[..., Any] | None = None) -> None:
        self._process_factory = process_factory

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.backend == "windows_can" and sys.platform != "win32" and self._process_factory is None:
            return (
                False,
                "partner_a_win_act backend='windows_can' requires Windows host (current platform is non-Windows)",
            )
        if config.policy_mode in ("act", "openpi"):
            return check_tcp_endpoint(config.policy_host, config.policy_port, timeout_s=3.0)
        return True, f"partner_a_win_act ready (policy_mode={config.policy_mode}, backend={config.backend})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        if execute and config.backend == "windows_can" and sys.platform != "win32" and self._process_factory is None:
            raise RuntimeError("partner_a_win_act live execute requires Windows host")
        return _WindowsPreviewMockEnv(config)

    def build_policy(self, config: VlaSkillConfig, prompt: str) -> Any:
        if config.policy_mode == "mock":
            return MockVlaPolicy(prompt=prompt, action_dim=config.action_dim)
        return _ActRemotePolicyProxy(config, prompt)

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        if not config.smooth_actions:
            return None
        return FallbackActionSmoother(
            max_joint_delta_rad=config.max_joint_delta_rad,
            max_gripper_delta=config.max_gripper_delta,
            gripper_min=0.0,
            gripper_max=0.08 if config.gripper_unit == "meter" else 1.0,
            lowpass_alpha=config.lowpass_alpha,
        )

    def run_live_if_needed(
        self,
        config: VlaSkillConfig,
        prompt: str,
        *,
        max_steps: int,
        timeout_s: float,
        execute: bool,
        cancel_event: Any,
        progress_cb: Callable[[str], None] | None = None,
    ) -> tuple[str, str] | None:
        """Delegate live Windows CAN execution to Partner A's verified deploy_act/deploy_policy loop."""
        if not (execute and config.backend == "windows_can"):
            return None
        if sys.platform != "win32" and self._process_factory is None:
            return (
                "FAILED",
                "partner_a_win_act live execute (backend='windows_can') requires Windows host",
            )
        if cancel_event.is_set():
            return "CANCELED", "canceled cleanly before launching Windows ACT/CAN controller"

        argv = build_windows_deploy_argv(
            config,
            prompt,
            execute=True,
            timeout_s=timeout_s,
        )
        env = os.environ.copy()
        extra_paths = [
            str(SONGLING_ROOT),
            str(TOOLKIT_ROOT),
            str(TOOLKIT_ROOT / "scripts"),
            str(SONGLING_ROOT / "vla" / "scripts"),
            str(SONGLING_ROOT / "vla" / "packages" / "openpi-client" / "src"),
        ]
        env["PYTHONPATH"] = os.pathsep.join([*extra_paths, env.get("PYTHONPATH", "")]).rstrip(os.pathsep)

        popen_fn = self._process_factory or subprocess.Popen
        popen_kwargs: dict[str, Any] = {
            "cwd": str(SONGLING_ROOT),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
        }
        if self._process_factory is None:
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                popen_kwargs["start_new_session"] = True

        proc = popen_fn(argv, **popen_kwargs)
        t_start = time.monotonic()
        hard_deadline = t_start + float(timeout_s) + 5.0
        tail_lines: deque[str] = deque(maxlen=20)

        def _terminate_proc() -> None:
            if proc.poll() is not None:
                return
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:  # noqa: BLE001
                    pass

        try:
            while proc.poll() is None:
                if cancel_event.is_set():
                    _terminate_proc()
                    return (
                        "CANCELED",
                        f"canceled Windows ACT/CAN subprocess cleanly after {time.monotonic() - t_start:.2f}s",
                    )
                if time.monotonic() >= hard_deadline:
                    _terminate_proc()
                    return (
                        "TIMEOUT",
                        f"Windows ACT/CAN subprocess exceeded timeout {timeout_s:.1f}s",
                    )
                if progress_cb is not None:
                    progress_cb(
                        f"running Windows ACT/CAN subprocess elapsed={time.monotonic() - t_start:.2f}s"
                    )
                cancel_event.wait(timeout=0.1)

            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                try:
                    for line in stdout.read().splitlines():
                        if line.strip():
                            tail_lines.append(line.strip())
                except Exception:  # noqa: BLE001
                    pass
            rc = proc.returncode
            elapsed_s = time.monotonic() - t_start
            if rc == 0:
                return (
                    "SUCCEEDED",
                    f"Windows ACT/CAN deployment completed in {elapsed_s:.2f}s (mode={config.policy_mode}, port={config.policy_port})",
                )
            tail = " | ".join(tail_lines)
            return (
                "FAILED",
                f"Windows ACT/CAN deployment exited rc={rc}: {tail or 'no output'}",
            )
        finally:
            _terminate_proc()

    @staticmethod
    def build_partner_manifest_hint(config: VlaSkillConfig) -> str:
        return json.dumps(
            {
                "adapter": "partner_a_win_act",
                "policy_mode": config.policy_mode,
                "host": config.policy_host,
                "port": config.policy_port,
                "win_can_channels": config.win_can_channels or [config.left_can, config.right_can],
                "script": str(SONGLING_ROOT / ("deploy_act.py" if config.policy_mode == "act" else "deploy_policy.py")),
            },
            ensure_ascii=False,
        )
