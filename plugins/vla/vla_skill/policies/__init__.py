"""Orthogonal System 1 policy client registry (OpenPI / ACT / Mock / future RUA & WAM)."""

from __future__ import annotations

from typing import Any, Protocol

from ..config import EXTRA_POLICY_MODES, VlaSkillConfig
from .act_policy import ActPolicyFactory, validate_act_server_metadata
from .mock_policy import MockPolicyFactory
from .openpi_policy import OpenPiPolicyFactory


class PolicyClientFactory(Protocol):
    """Policy transport & observation-packing boundary decoupled from hardware runtimes."""

    name: str

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]: ...

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any: ...


POLICY_REGISTRY: dict[str, PolicyClientFactory] = {
    "mock": MockPolicyFactory(),
    "openpi": OpenPiPolicyFactory(),
    "act": ActPolicyFactory(),
}


def register_policy_factory(name: str, factory: PolicyClientFactory) -> None:
    """Register a new System 1 policy (e.g. 'rua', 'wam') without touching runtime/hardware code."""
    key = name.strip().lower()
    if not key:
        raise ValueError("policy name must be non-empty")
    POLICY_REGISTRY[key] = factory
    EXTRA_POLICY_MODES.add(key)


def select_policy_factory(config: VlaSkillConfig) -> PolicyClientFactory:
    key = config.policy_mode.lower()
    factory = POLICY_REGISTRY.get(key)
    if factory is None:
        raise ValueError(
            f"unknown VLA policy_mode={config.policy_mode!r}; registered={sorted(POLICY_REGISTRY)}"
        )
    return factory


__all__ = [
    "ActPolicyFactory",
    "MockPolicyFactory",
    "OpenPiPolicyFactory",
    "POLICY_REGISTRY",
    "PolicyClientFactory",
    "register_policy_factory",
    "select_policy_factory",
    "validate_act_server_metadata",
]
