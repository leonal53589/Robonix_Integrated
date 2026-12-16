"""ACT WebSocket policy client factory (reusing SongLing_Arm/policies/act/client.py)."""

from __future__ import annotations

from typing import Any

from ..config import VlaSkillConfig, check_tcp_endpoint, ensure_songling_paths


def validate_act_server_metadata(metadata: dict[str, Any]) -> tuple[int, int]:
    """Validate ACT server metadata via canonical `policies.act.client` (with pure-Python fallback)."""
    try:
        ensure_songling_paths()
        from policies.act.client import validate_act_server_metadata as _canonical_validate

        return _canonical_validate(metadata)
    except ImportError:
        if metadata.get("model_type") != "act" or metadata.get("action_horizon") != 50:
            raise ValueError(
                "ACT client requires the ACT server on port 8002 (model_type='act', action_horizon=50)"
            )
        if metadata.get("joint_unit") != "radian" or metadata.get("gripper_unit") != "meter":
            raise ValueError("ACT server uses incompatible physical units")
        image_size = metadata.get("image_size") or (240, 320)
        return int(image_size[0]), int(image_size[1])


class ActPolicyFactory:
    """Policy factory for ACT WebSocket servers (runtime-agnostic: Linux, Windows, or Mock)."""

    name = "act"

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        return check_tcp_endpoint(config.policy_host, config.policy_port, timeout_s=3.0)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        ensure_songling_paths()
        from policies.act.client import ActRemotePolicy

        return ActRemotePolicy(
            host=config.policy_host,
            port=config.policy_port,
            prompt=prompt,
            exec_chunk_size=config.exec_chunk_size,
            infer_timeout_s=min(float(config.infer_timeout_s), float(config.default_timeout_s)),
        )
