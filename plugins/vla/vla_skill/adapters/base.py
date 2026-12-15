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
        raise ValueError(f"Policy action must have at least 14 values, got {vec.shape[0]}")
    return {"left": vec[:7].copy(), "right": vec[7:14].copy()}


def default_state(obs: dict[str, Any]) -> np.ndarray:
    parts: list[np.ndarray] = []
    for key in ("left_joint_pos", "right_joint_pos"):
        if key not in obs or obs[key] is None:
            raise ValueError(f"Observation missing required state key: {key}")
        arr = np.asarray(obs[key], dtype=np.float32).reshape(-1)
        if arr.shape[0] < 7:
            raise ValueError(f"Observation {key} must have at least 7 values, got {arr.shape[0]}")
        parts.append(arr[:7])
    return np.concatenate(parts, axis=0).astype(np.float32)


def default_images(obs: dict[str, Any]) -> dict[str, np.ndarray]:
    """Extract camera images using canonical OpenPI/APXinf view names (without `_color`)."""
    return {
        cam: np.asarray(obs[f"{cam}_color"])
        for cam in ("front", "left_wrist", "right_wrist")
        if f"{cam}_color" in obs
    }


def read_observation(env: Any, *, include_camera: bool = True) -> dict[str, Any]:
    return env.get_observation(include_arm=True, include_camera=include_camera)


def predict_with_policy(policy: Any, images: dict[str, np.ndarray], state: np.ndarray) -> np.ndarray:
    return np.asarray(policy.predict(images, state), dtype=np.float32)


class FallbackActionSmoother:
    """Zero-dependency delta-clamped low-pass smoother used only for mock/offline runs."""

    def __init__(
        self,
        *,
        max_joint_delta_rad: float = 0.08,
        max_gripper_delta: float = 0.025,
        gripper_min: float = 0.0,
        gripper_max: float = 0.07,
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
            target = np.asarray(action[side], dtype=np.float32).reshape(-1).copy()
            current_raw = obs.get(f"{side}_joint_pos")
            prev_raw = (previous_action or {}).get(side)
            current = (
                np.asarray(current_raw, dtype=np.float32).reshape(-1)
                if current_raw is not None
                else (
                    np.asarray(prev_raw, dtype=np.float32).reshape(-1)
                    if prev_raw is not None
                    else target
                )
            )
            # 先对 6 个关节执行 EMA，再相对当前实测关节执行硬步长限幅，确保绝不突破 max_joint_delta_rad；
            # 夹爪不经过 EMA，仅做独立速率与物理行程 [gripper_min, gripper_max] 限幅。
            if prev_raw is not None and 0.0 < self.lowpass_alpha < 1.0:
                prev_arr = np.asarray(prev_raw, dtype=np.float32).reshape(-1)
                target[:6] = (
                    self.lowpass_alpha * target[:6] + (1.0 - self.lowpass_alpha) * prev_arr[:6]
                ).astype(np.float32)
            joint_delta = np.clip(
                target[:6] - current[:6],
                -self.max_joint_delta_rad,
                self.max_joint_delta_rad,
            )
            target[:6] = (current[:6] + joint_delta).astype(np.float32)
            clipped_grip = float(np.clip(target[6], self.gripper_min, self.gripper_max))
            grip_delta = float(
                np.clip(clipped_grip - current[6], -self.max_gripper_delta, self.max_gripper_delta)
            )
            target[6] = float(np.clip(current[6] + grip_delta, self.gripper_min, self.gripper_max))
            out[side] = target
        return out
