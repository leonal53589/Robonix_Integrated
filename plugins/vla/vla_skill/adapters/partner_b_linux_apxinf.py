"""Partner B compatibility adapter: Linux SocketCAN runtime + OpenPI/APXinf policy client."""

from __future__ import annotations

from typing import Any

from ..config import VlaSkillConfig
from ..policies import MockPolicyFactory, OpenPiPolicyFactory
from ..runtimes.linux_runtime import LinuxSocketCanRuntime, _load_linux_toolkit

# Exposed at module scope so tests can monkeypatch cleanly.
OpenPIRemotePolicy = None  # type: ignore[assignment]
_load_toolkit = _load_linux_toolkit


class PartnerBLinuxApxinfAdapter:
    """Backward-compatible Partner B preset composing LinuxSocketCanRuntime × (OpenPI/APXinf | Mock)."""

    name = "partner_b_linux_apxinf"

    def __init__(self) -> None:
        self._runtime = LinuxSocketCanRuntime(toolkit_loader=lambda: _load_toolkit())
        self._mock_factory = MockPolicyFactory()

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.backend == "windows_can" or config.policy_mode == "act":
            return (
                False,
                f"partner_b_linux_apxinf 不支持 backend={config.backend!r} / policy_mode={config.policy_mode!r}",
            )
        ok, msg = self._runtime.check_ready(config)
        if not ok:
            return False, msg
        if config.policy_mode == "openpi":
            return OpenPiPolicyFactory(remote_cls=OpenPIRemotePolicy).check_ready(config)
        return True, f"partner_b adapter ready (policy_mode={config.policy_mode})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        return self._runtime.build_env(config, execute=execute)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        if config.policy_mode == "mock":
            return self._mock_factory.build_policy(config, prompt, execute=execute)
        return OpenPiPolicyFactory(remote_cls=OpenPIRemotePolicy).build_policy(
            config, prompt, execute=execute
        )

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        return self._runtime.build_smoother(config)
