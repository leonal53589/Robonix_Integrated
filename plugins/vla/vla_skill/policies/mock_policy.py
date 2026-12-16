"""Mock System 1 policy client factory."""

from __future__ import annotations

from typing import Any

from ..adapters.mock_adapter import MockVlaPolicy
from ..config import VlaSkillConfig


class MockPolicyFactory:
    """Offline mock policy factory (explicitly blocked from live hardware execute)."""

    name = "mock"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        return True, "mock policy client ready"

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        if execute and config.backend in ("sdk", "windows_can"):
            raise ValueError(f"实机执行模式（backend={config.backend!r}, execute=True）禁止使用 mock 策略")
        return MockVlaPolicy(prompt=prompt, action_dim=config.action_dim)
