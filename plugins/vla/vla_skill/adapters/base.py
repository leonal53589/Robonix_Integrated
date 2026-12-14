"""Shared VLA adapter interface and pure-numpy fallback helpers."""

from __future__ import annotations

from typing import Any, Protocol

import numpy as np

from ..config import VlaSkillConfig


class PolicyBackendAdapter(Protocol):
    """Protocol separating policy/hardware transport from the Robonix VLA runner."""

    name: str

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]: ...

    def build_env(self, config: VlaSkillConfig, *, execute: bool) -> Any: ...

    def build_policy(self, config: VlaSkillConfig, prompt: str) -> Any: ...

    def build_smoother(self, config: VlaSkillConfig) -> Any | None: ...


def split_bimanual_action(action_vec: np.ndarray) -> dict[str, np.ndarray]:
    vec = np.asarray(action_vec, dtype=np.float32).reshape(-1)
    if vec.shape[0] < 14:
        padded = np.zeros((14,), dtype=np.float32)
        padded[: vec.shape[0]] = vec
        vec = padded
    return {"left": vec[:7].copy(), "right": vec[7:14].copy()}


def default_state(obs: dict[str, Any]) -> np.ndarray:
    left = np.asarray(obs.get("left_joint_pos", np.zeros((7,), dtype=np.float32)), dtype=np.float32)
    right = np.asarray(obs.get("right_joint_pos", np.zeros((7,), dtype=np.float32)), dtype=np.float32)
    return np.concatenate([left[:7], right[:7]], axis=0).astype(np.float32)


def default_images(obs: dict[str, Any]) -> dict[str, np.ndarray]:
    return {
        key: np.asarray(obs[key])
        for key in ("front_color", "left_wrist_color", "right_wrist_color")
        if key in obs
    }


def read_observation(env: Any, *, include_camera: bool = True) -> dict[str, Any]:
    return env.get_observation(include_arm=True, include_camera=include_camera)


def predict_with_policy(policy: Any, images: dict[str, np.ndarray], state: np.ndarray) -> np.ndarray:
    return np.asarray(policy.predict(images, state), dtype=np.float32)


class FallbackActionSmoother:
    """Zero-dependency delta-clamped low-pass smoother used when piperx_toolkit is absent."""

    def __init__(
        self,
        *,
        max_joint_delta_rad: float = 0.08,
        max_gripper_delta: float = 0.025,
        gripper_min: float = 0.0,
        gripper_max: float = 0.08,
        lowpass_alpha: float = 0.8,
    ) -> None:
        self.max_joint_delta_rad = max(0.001, float(max_joint_delta_rad))
        self.max_gripper_delta = max(0.001, float(max_gripper_delta))
        self.gripper_min = float(gripper_min)
        self.gripper_max = float(gripper_max)
        self.lowpass_alpha = min(1.0, max(0.05, float(lowpass_alpha)))

    def filter(
        self,
        action: dict[str, np.ndarray],
        obs: dict[str, Any],
        previous_action: dict[str, np.ndarray | None] | None,
    ) -> dict[str, np.ndarray]:
        out: dict[str, np.ndarray] = {}
        for side in ("left", "right"):
            target = np.asarray(action[side], dtype=np.float32).copy()
            prev = (previous_action or {}).get(side)
            if prev is None:
                prev = np.asarray(obs.get(f"{side}_joint_pos", target), dtype=np.float32)
            else:
                prev = np.asarray(prev, dtype=np.float32)
            joint_delta = np.clip(target[:6] - prev[:6], -self.max_joint_delta_rad, self.max_joint_delta_rad)
            grip_delta = np.clip(target[6] - prev[6], -self.max_gripper_delta, self.max_gripper_delta)
            bounded = np.empty_like(target)
            bounded[:6] = prev[:6] + joint_delta
            bounded[6] = np.clip(prev[6] + grip_delta, self.gripper_min, self.gripper_max)
            out[side] = self.lowpass_alpha * bounded + (1.0 - self.lowpass_alpha) * prev
        return out
