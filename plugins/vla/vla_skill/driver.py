#!/usr/bin/env python3
"""Robonix MCP Skill driver for unified dual-arm VLA (`robonix/skill/vla`)."""

from __future__ import annotations

import logging
import os
import sys

from robonix_api import Err, Ok, Skill

from .adapters import PolicyBackendAdapter, select_adapter
from .config import VlaSkillConfig
from .runner import VlaRunManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("vla_skill.driver")

skill = Skill(
    id=os.getenv("ROBONIX_PROVIDER_ID", "vla").strip() or "vla",
    namespace="robonix/skill/vla",
)

from vla_mcp import (  # noqa: E402
    CancelVla_Request,
    CancelVla_Response,
    GetVlaStatus_Request,
    GetVlaStatus_Response,
    RunVla_Request,
    RunVla_Response,
)

_config: VlaSkillConfig | None = None
_adapter: PolicyBackendAdapter | None = None
_manager: VlaRunManager | None = None


@skill.on_init
def on_init(cfg: dict) -> Ok | Err:
    global _config, _adapter
    try:
        _config = VlaSkillConfig.from_dict(cfg)
        _adapter = select_adapter(_config)
    except Exception as exc:  # noqa: BLE001
        return Err(f"invalid vla config: {exc}")
    log.info(
        "[vla] initialized: adapter=%s policy_mode=%s (%s:%d) backend=%s camera=%s allow_execute=%s",
        _adapter.name,
        _config.policy_mode,
        _config.policy_host,
        _config.policy_port,
        _config.backend,
        _config.camera_backend,
        _config.allow_execute,
    )
    return Ok()


@skill.on_activate
def on_activate() -> Ok | Err:
    global _manager
    if _config is None or _adapter is None:
        return Err("vla skill not initialized")
    if _manager is not None and not _manager.is_idle():
        return Err("previous VLA worker is still shutting down; refusing concurrent activation")
    ok, msg = _adapter.check_ready(_config)
    if not ok:
        return Err(msg)
    log.info("[vla] %s", msg)
    _manager = VlaRunManager(_config, adapter=_adapter)
    log.info("[vla] activated (adapter=%s)", _adapter.name)
    return Ok()


def _shutdown_wait_timeout_s() -> float:
    infer_timeout = float(_config.infer_timeout_s) if _config is not None else 5.0
    return max(5.0, infer_timeout + 3.0)


@skill.on_deactivate
def on_deactivate() -> Ok | Err:
    global _manager
    if _manager is not None:
        wait_s = _shutdown_wait_timeout_s()
        _manager.cancel(reason="skill deactivated")
        if not _manager.wait_idle(timeout_s=wait_s):
            log.error("[vla] worker did not exit within %.1fs on deactivate; keeping manager locked", wait_s)
            return Err("vla worker still stopping; refusing to drop hardware lock")
        _manager = None
    log.info("[vla] deactivated")
    return Ok()


@skill.on_shutdown
def on_shutdown() -> Ok | Err:
    global _manager
    if _manager is not None:
        wait_s = _shutdown_wait_timeout_s()
        _manager.cancel(reason="skill shutdown")
        if not _manager.wait_idle(timeout_s=wait_s):
            log.error("[vla] worker did not exit within %.1fs on shutdown; keeping manager locked", wait_s)
            return Err("vla worker still stopping during shutdown")
        _manager = None
    log.info("[vla] shutdown complete")
    return Ok()


@skill.mcp("robonix/skill/vla/run")
def run_vla(req: RunVla_Request) -> RunVla_Response:
    """Run the configured dual-arm VLA policy asynchronously."""
    if _manager is None:
        return RunVla_Response(accepted=False, run_id="", detail="vla skill is not active")
    accepted, run_id, detail = _manager.start_run(
        prompt=req.prompt,
        max_steps=int(req.max_steps),
        timeout_s=float(req.timeout_s),
        execute=bool(req.execute),
    )
    return RunVla_Response(accepted=accepted, run_id=run_id, detail=detail)


@skill.mcp("robonix/skill/vla/run/status")
def get_vla_status(req: GetVlaStatus_Request) -> GetVlaStatus_Response:
    """Query status for an asynchronous VLA run."""
    if _manager is None:
        return GetVlaStatus_Response(known=False, state="FAILED", detail="vla skill is not active")
    known, state, detail = _manager.get_status(req.run_id)
    return GetVlaStatus_Response(known=known, state=state, detail=detail)


@skill.mcp("robonix/skill/vla/run/cancel")
def cancel_vla(req: CancelVla_Request) -> CancelVla_Response:
    """Cancel an active VLA run and stop arm actuation safely."""
    if _manager is None:
        return CancelVla_Response(accepted=False, detail="vla skill is not active")
    accepted, detail = _manager.cancel(req.run_id, reason="executor cancel")
    return CancelVla_Response(accepted=accepted, detail=detail)


if __name__ == "__main__":
    skill.run()
