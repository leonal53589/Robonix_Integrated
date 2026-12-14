"""Zero-hardware mock VLA adapter for offline tests and dry-run pipeline checks."""

from __future__ import annotations

from typing import Any

import numpy as np

from ..config import VlaSkillConfig
from .base import FallbackActionSmoother


class MockVlaPolicy:
    """Offline mock policy returning current state + small safe echo vector."""

    def __init__(self, prompt: str, action_dim: int = 14) -> None:
        self.prompt = prompt
        self.action_dim = action_dim
        self.calls = 0

    def needs_images(self) -> bool:
        return self.calls % 10 == 0

    def predict(self, images: dict[str, np.ndarray], state: np.ndarray) -> np.ndarray:
        self.calls += 1
        out = np.zeros((self.action_dim,), dtype=np.float32)
        n = min(self.action_dim, state.shape[0])
        out[:n] = state[:n]
        return out

    def close(self) -> None:
        return


class MockDualArmEnv:
    """In-memory dual-arm observation/actuation double with zero external dependencies."""

    def __init__(self, config: VlaSkillConfig) -> None:
        self.config = config
        self.connected = False
        self.enabled = False
        self.closed = False
        self.safe_stopped = False
        self.left_pos = np.zeros((7,), dtype=np.float32)
        self.right_pos = np.zeros((7,), dtype=np.float32)

    def connect(self) -> None:
        self.connected = True

    def guard_can_accept_motion(self) -> None:
        if not self.connected:
            raise RuntimeError("MockDualArmEnv not connected")

    def enable_arms(self) -> None:
        self.enabled = True

    def get_observation(self, include_arm: bool = True, include_camera: bool = True) -> dict[str, np.ndarray]:
        obs: dict[str, np.ndarray] = {}
        if include_arm:
            obs["left_joint_pos"] = self.left_pos.copy()
            obs["right_joint_pos"] = self.right_pos.copy()
        if include_camera:
            img = np.zeros((64, 64, 3), dtype=np.uint8)
            obs["front_color"] = img
            obs["left_wrist_color"] = img
            obs["right_wrist_color"] = img
        return obs

    def validate_action(self, action: dict[str, np.ndarray], action_mode: str = "absolute_joint") -> None:
        for side in ("left", "right"):
            vec = np.asarray(action[side], dtype=np.float32)
            if vec.shape != (7,) or not np.all(np.isfinite(vec)):
                raise ValueError(f"invalid action shape or non-finite values on {side}")

    def step(self, action: dict[str, np.ndarray], action_mode: str = "absolute_joint", return_observation: bool = False) -> None:
        self.left_pos = np.asarray(action["left"], dtype=np.float32).copy()
        self.right_pos = np.asarray(action["right"], dtype=np.float32).copy()

    def safe_stop(self) -> None:
        self.safe_stopped = True
        self.enabled = False

    def close(self) -> None:
        self.closed = True


class MockVlaAdapter:
    """Adapter exposing zero-hardware dual-arm mock environment and policy."""

    name = "mock"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        return True, "mock VLA backend ready"

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any:
        if execute and config.backend == "sdk":
            raise ValueError("mock adapter cannot execute physical SDK arms")
        return MockDualArmEnv(config)

    def build_policy(self, config: VlaSkillConfig, prompt: str) -> Any:
        return MockVlaPolicy(prompt=prompt, action_dim=config.action_dim)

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
