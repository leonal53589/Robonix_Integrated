"""Windows candle CAN dual-arm robot runtime (policy-agnostic for supported Windows entrypoints)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections import deque
from typing import Any, Callable

from ..adapters.base import FallbackActionSmoother
from ..adapters.mock_adapter import MockDualArmEnv
from ..config import SONGLING_ROOT, VlaSkillConfig

SUPPORTED_WINDOWS_LIVE_POLICIES = ("act", "openpi")


class _WindowsPreviewMockEnv(MockDualArmEnv):
    """Dry-run / non-actuating env for Windows offline/preview checks."""

    def connect(self) -> None:
        if self.config.backend == "windows_can" and sys.platform != "win32":
            raise RuntimeError(
                "windows runtime backend='windows_can' 仅支持在 Windows 宿主机运行物理 CAN；"
                "在 Linux 上验证请使用 backend='mock' 做 dry-run"
            )
        super().connect()


def build_windows_deploy_argv(
    config: VlaSkillConfig,
    prompt: str,
    *,
    execute: bool,
    timeout_s: float,
    max_steps: int = 0,
    python_executable: str = sys.executable,
) -> list[str]:
    """Build Partner A's exact CLI invocation for deploy_act.py / deploy_policy.py."""
    if config.policy_mode not in SUPPORTED_WINDOWS_LIVE_POLICIES:
        raise ValueError(
            f"windows live execute 仅支持 policy_mode={SUPPORTED_WINDOWS_LIVE_POLICIES}，"
            f"当前为 {config.policy_mode!r}，拒绝回退到不匹配的 OpenPI 脚本"
        )
    script = (
        SONGLING_ROOT / "deploy_act.py"
        if config.policy_mode == "act"
        else SONGLING_ROOT / "deploy_policy.py"
    )
    effective_timeout = max(1.0, float(timeout_s))
    argv = [
        python_executable,
        "-B",
        str(script),
        "--execute" if execute else "--preview",
        "--headless",
        "--duration",
        f"{effective_timeout:.2f}",
        "--host",
        config.policy_host,
        "--port",
        str(int(config.policy_port)),
        "--inference-hz",
        f"{max(0.0, float(config.hz)):.2f}",
    ]
    if max_steps > 0:
        argv.extend(["--max-steps", str(int(max_steps))])
    if prompt.strip():
        argv.extend(["--prompt", prompt.strip()])
    return argv


class WindowsCandleRuntime:
    """Windows candle CAN + Partner A desktop runtime."""

    name = "windows"

    def __init__(self, *, process_factory: Callable[..., Any] | None = None) -> None:
        self._process_factory = process_factory

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.backend == "sdk":
            return False, "windows runtime 不支持 Linux SocketCAN backend='sdk'"
        if config.backend == "windows_can" and config.policy_mode not in ("mock", *SUPPORTED_WINDOWS_LIVE_POLICIES):
            return (
                False,
                f"windows runtime 暂不支持 policy_mode={config.policy_mode!r} 实机执行（仅支持 {SUPPORTED_WINDOWS_LIVE_POLICIES}）",
            )
        if config.backend == "windows_can" and sys.platform != "win32" and self._process_factory is None:
            return (
                False,
                "windows runtime backend='windows_can' requires Windows host (current platform is non-Windows)",
            )
        return True, f"windows runtime ready (backend={config.backend}, camera={config.camera_backend})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        if execute and config.backend == "windows_can":
            if config.policy_mode == "mock":
                raise ValueError("实机执行模式（backend='windows_can', execute=True）禁止使用 mock 策略")
            if config.policy_mode not in SUPPORTED_WINDOWS_LIVE_POLICIES:
                raise ValueError(
                    f"windows runtime 暂不支持 policy_mode={config.policy_mode!r} 实机执行"
                )
            if sys.platform != "win32" and self._process_factory is None:
                raise RuntimeError("windows runtime live execute requires Windows host")
        return _WindowsPreviewMockEnv(config)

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
        if config.policy_mode == "mock":
            return (
                "FAILED",
                "实机执行模式（backend='windows_can', execute=True）禁止使用 mock 策略",
            )
        if config.policy_mode not in SUPPORTED_WINDOWS_LIVE_POLICIES:
            return (
                "FAILED",
                f"windows live execute 仅支持 policy_mode={SUPPORTED_WINDOWS_LIVE_POLICIES}，当前为 {config.policy_mode!r}",
            )
        if sys.platform != "win32" and self._process_factory is None:
            return (
                "FAILED",
                "windows runtime live execute (backend='windows_can') requires Windows host",
            )
        if cancel_event.is_set():
            return "CANCELED", "canceled cleanly before launching Windows ACT/CAN controller"

        argv = build_windows_deploy_argv(
            config,
            prompt,
            execute=True,
            timeout_s=timeout_s,
            max_steps=max_steps,
        )
        env = os.environ.copy()
        extra_paths = [
            str(SONGLING_ROOT),
            str(SONGLING_ROOT.parent / "piper_sdk"),
            str(SONGLING_ROOT / "piper_sdk"),
            str(SONGLING_ROOT / "deploy" / "windows"),
            str(SONGLING_ROOT / "policies" / "openpi" / "scripts"),
            str(SONGLING_ROOT / "policies" / "openpi" / "packages" / "openpi-client" / "src"),
            str(SONGLING_ROOT / "data-collecting"),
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

        def _terminate_proc() -> bool:
            """Terminate subprocess tree and return True ONLY if process-tree exit is confirmed."""
            if proc.poll() is not None:
                return True
            pid = getattr(proc, "pid", None)
            tree_kill_ok = True
            try:
                if self._process_factory is None and isinstance(pid, int) and pid > 0:
                    if sys.platform == "win32":
                        tree_kill_ok = False
                        res = subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5.0,
                            check=False,
                        )
                        if res.returncode == 0:
                            tree_kill_ok = True
                        elif proc.poll() is None:
                            proc.kill()
                    else:
                        os.killpg(os.getpgid(pid), signal.SIGTERM)
                else:
                    proc.terminate()
                proc.wait(timeout=3.0)
                return tree_kill_ok and proc.poll() is not None
            except Exception:  # noqa: BLE001
                if self._process_factory is None and sys.platform == "win32":
                    tree_kill_ok = False
                try:
                    if self._process_factory is None and isinstance(pid, int) and pid > 0 and sys.platform != "win32":
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    else:
                        proc.kill()
                    proc.wait(timeout=2.0)
                    return tree_kill_ok and proc.poll() is not None
                except Exception:  # noqa: BLE001
                    return False

        try:
            while proc.poll() is None:
                if cancel_event.is_set():
                    stopped = _terminate_proc()
                    if not stopped:
                        return (
                            "FAILED",
                            f"failed to confirm termination of Windows ACT/CAN subprocess tree after {time.monotonic() - t_start:.2f}s",
                        )
                    return (
                        "CANCELED",
                        f"canceled Windows ACT/CAN subprocess cleanly after {time.monotonic() - t_start:.2f}s",
                    )
                if time.monotonic() >= hard_deadline:
                    stopped = _terminate_proc()
                    if not stopped:
                        return (
                            "FAILED",
                            f"Windows ACT/CAN subprocess exceeded timeout {timeout_s:.1f}s and termination could not be confirmed",
                        )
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
