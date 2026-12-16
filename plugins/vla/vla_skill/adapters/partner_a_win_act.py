"""Partner A compatibility adapter: Windows candle CAN runtime + ACT/OpenPI policy client."""

from __future__ import annotations

import json
from typing import Any, Callable

from ..config import SONGLING_ROOT, VlaSkillConfig
from ..policies import ActPolicyFactory, MockPolicyFactory, OpenPiPolicyFactory, validate_act_server_metadata
from ..runtimes.windows_runtime import (
    WindowsCandleRuntime,
    _WindowsPreviewMockEnv,
    build_windows_deploy_argv,
)


class PartnerAWinActAdapter:
    """Backward-compatible Partner A preset composing WindowsCandleRuntime × (ACT | OpenPI | Mock)."""

    name = "partner_a_win_act"

    def __init__(self, *, process_factory: Callable[..., Any] | None = None) -> None:
        self._runtime = WindowsCandleRuntime(process_factory=process_factory)
        self._act_factory = ActPolicyFactory()
        self._openpi_factory = OpenPiPolicyFactory()
        self._mock_factory = MockPolicyFactory()

    def _policy_factory(self, config: VlaSkillConfig):
        if config.policy_mode == "act":
            return self._act_factory
        if config.policy_mode == "openpi":
            return self._openpi_factory
        return self._mock_factory

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        ok, msg = self._runtime.check_ready(config)
        if not ok:
            return False, msg
        if config.policy_mode in ("act", "openpi"):
            return self._policy_factory(config).check_ready(config)
        return True, f"partner_a_win_act ready (policy_mode={config.policy_mode}, backend={config.backend})"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        return self._runtime.build_env(config, execute=execute)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        return self._policy_factory(config).build_policy(config, prompt, execute=execute)

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        return self._runtime.build_smoother(config)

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
        return self._runtime.run_live_if_needed(
            config,
            prompt,
            max_steps=max_steps,
            timeout_s=timeout_s,
            execute=execute,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )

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


__all__ = [
    "PartnerAWinActAdapter",
    "_WindowsPreviewMockEnv",
    "build_windows_deploy_argv",
    "validate_act_server_metadata",
]
