"""Zero-hardware mock robot runtime."""

from __future__ import annotations

from typing import Any

from ..adapters.base import FallbackActionSmoother
from ..adapters.mock_adapter import MockDualArmEnv
from ..config import VlaSkillConfig


class MockRobotRuntime:
    """Offline mock hardware runtime with zero external dependencies."""

    name = "mock"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        if config.backend != "mock":
            return False, f"mock runtime 不支持 backend={config.backend!r}"
        return True, "mock robot runtime ready"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        if execute and config.backend in ("sdk", "windows_can"):
            raise ValueError("mock runtime cannot execute physical arms")
        return MockDualArmEnv(config)

    def build_smoother(self, config: VlaSkillConfig) -> Any | None:
        if not config.smooth_actions:
            return None
        return FallbackActionSmoother(
            max_joint_delta_rad=config.max_joint_delta_rad,
            max_gripper_delta=config.max_gripper_delta,
            gripper_min=0.0,
            gripper_max=0.07 if config.gripper_unit == "meter" else 1.0,
            lowpass_alpha=config.lowpass_alpha,
        )
