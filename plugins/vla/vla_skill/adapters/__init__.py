"""Adapter registry: orthogonal `RobotRuntime × PolicyClient` composition + legacy presets."""

from __future__ import annotations

from typing import Any, Callable

from ..config import ADAPTER_ALIASES, VlaSkillConfig
from ..policies import PolicyClientFactory, select_policy_factory
from ..runtimes import RobotRuntime, resolve_runtime_name, select_runtime
from .base import PolicyBackendAdapter
from .mock_adapter import MockVlaAdapter
from .partner_a_win_act import PartnerAWinActAdapter
from .partner_b_linux_apxinf import PartnerBLinuxApxinfAdapter


class ComposedVlaAdapter:
    """Orthogonal adapter pairing any `RobotRuntime` (OS/hardware) with any `PolicyClientFactory`."""

    def __init__(self, runtime: RobotRuntime, policy_factory: PolicyClientFactory) -> None:
        self.runtime = runtime
        self.policy_factory = policy_factory
        self.name = f"{runtime.name}+{policy_factory.name}"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        ok_rt, msg_rt = self.runtime.check_ready(config)
        if not ok_rt:
            return False, msg_rt
        ok_pol, msg_pol = self.policy_factory.check_ready(config)
        if not ok_pol:
            return False, msg_pol
        return True, f"{self.name} ready ({msg_rt}; {msg_pol})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        return self.runtime.build_env(config, execute=execute)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        return self.policy_factory.build_policy(config, prompt, execute=execute)

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        return self.runtime.build_smoother(config)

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
        live_fn = getattr(self.runtime, "run_live_if_needed", None)
        if not callable(live_fn):
            return None
        return live_fn(
            config,
            prompt,
            max_steps=max_steps,
            timeout_s=timeout_s,
            execute=execute,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )


def select_adapter(config: VlaSkillConfig) -> PolicyBackendAdapter:
    """Resolve the active VLA backend adapter (supports orthogonal `runtime × policy_mode` and legacy presets)."""
    requested = ADAPTER_ALIASES.get(config.adapter.lower(), config.adapter.lower())
    if requested == "composed":
        return ComposedVlaAdapter(select_runtime(config), select_policy_factory(config))
    if requested == "mock":
        return MockVlaAdapter()
    if requested == "partner_a_win_act":
        return PartnerAWinActAdapter()
    if requested == "partner_b_linux_apxinf":
        return PartnerBLinuxApxinfAdapter()

    if requested == "auto":
        # Explicit runtime OR cross-platform/custom policy combinations use orthogonal composition directly.
        if config.runtime != "auto":
            return ComposedVlaAdapter(select_runtime(config), select_policy_factory(config))
        if config.policy_mode not in ("mock", "openpi", "act"):
            return ComposedVlaAdapter(select_runtime(config), select_policy_factory(config))
        if config.backend == "sdk" and config.policy_mode == "act":
            return ComposedVlaAdapter(select_runtime(config), select_policy_factory(config))
        if config.policy_mode == "act" or config.backend == "windows_can":
            return PartnerAWinActAdapter()
        if config.policy_mode == "mock" and config.backend == "mock" and not config.desktop_config_path:
            return MockVlaAdapter()
        if resolve_runtime_name(config) == "linux":
            return PartnerBLinuxApxinfAdapter()
        return ComposedVlaAdapter(select_runtime(config), select_policy_factory(config))

    raise ValueError(f"unknown VLA adapter: {config.adapter!r}")


__all__ = [
    "ComposedVlaAdapter",
    "MockVlaAdapter",
    "PartnerAWinActAdapter",
    "PartnerBLinuxApxinfAdapter",
    "PolicyBackendAdapter",
    "select_adapter",
]
