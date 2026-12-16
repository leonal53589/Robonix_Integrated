"""OpenPI / APXinf (π0.5) WebSocket policy client factory."""

from __future__ import annotations

from typing import Any

from ..config import VlaSkillConfig, check_tcp_endpoint, ensure_songling_paths


class OpenPiPolicyFactory:
    """Policy factory for OpenPI/π0.5 servers (supports both JAX and APXinf inference engines)."""

    name = "openpi"

    def __init__(self, *, remote_cls: Any | None = None) -> None:
        self._remote_cls = remote_cls

    def check_ready(self, config: VlaSkillConfig) -> tuple[bool, str]:
        return check_tcp_endpoint(config.policy_host, config.policy_port, timeout_s=3.0)

    def build_policy(self, config: VlaSkillConfig, prompt: str, *, execute: bool = False) -> Any:
        remote_cls = self._remote_cls
        if remote_cls is None:
            ensure_songling_paths()
            from piperx_toolkit.deploy.openpi_remote import OpenPIRemotePolicy

            remote_cls = OpenPIRemotePolicy
        return remote_cls(
            host=config.policy_host,
            port=config.policy_port,
            prompt=prompt,
            observation_format=config.observation_format,
            resize=config.image_resize,
            action_dim=config.action_dim,
            chunk_size=config.chunk_size,
            exec_chunk_size=config.exec_chunk_size,
            async_prefetch=config.async_prefetch,
            prefetch_lead_steps=config.prefetch_lead_steps,
            blend_steps=config.chunk_blend_steps,
            infer_timeout_s=min(float(config.infer_timeout_s), float(config.default_timeout_s)),
            control_hz=config.hz,
            require_all_cameras=bool(execute and config.backend == "sdk"),
        )
