"""Adapter registry and automatic selection for unified VLA backends."""

from __future__ import annotations

from ..config import ADAPTER_ALIASES, VlaSkillConfig
from .base import PolicyBackendAdapter
from .mock_adapter import MockVlaAdapter
from .partner_a_win_act import PartnerAWinActAdapter
from .partner_b_linux_apxinf import PartnerBLinuxApxinfAdapter


def select_adapter(config: VlaSkillConfig) -> PolicyBackendAdapter:
    """Resolve the active VLA backend adapter from config (supports auto-detection)."""
    requested = ADAPTER_ALIASES.get(config.adapter.lower(), config.adapter.lower())
    if requested == "auto":
        if config.policy_mode == "act" or config.backend == "windows_can":
            requested = "partner_a_win_act"
        elif config.policy_mode == "mock" and config.backend == "mock" and not config.desktop_config_path:
            requested = "mock"
        else:
            requested = "partner_b_linux_apxinf"

    if requested == "mock":
        return MockVlaAdapter()
    if requested == "partner_a_win_act":
        return PartnerAWinActAdapter()
    if requested == "partner_b_linux_apxinf":
        return PartnerBLinuxApxinfAdapter()
    raise ValueError(f"unknown VLA adapter: {config.adapter!r}")


__all__ = [
    "MockVlaAdapter",
    "PartnerAWinActAdapter",
    "PartnerBLinuxApxinfAdapter",
    "PolicyBackendAdapter",
    "select_adapter",
]
