#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Robonix async Skill wrapping Thor LightNav embodied navigation with cancel & status polling."""

import asyncio
import logging
import os
from dataclasses import asdict
from typing import Any

from .run_manager import NavigationRunManager
from .thor_console import DEFAULT_CONSOLE_URL, ThorConsoleClient

log = logging.getLogger("embodied_nav")

NAV_CONTRACT_ID = "robonix/skill/embodied_nav/navigate"
NAV_STATUS_CONTRACT_ID = "robonix/skill/embodied_nav/navigate/status"
NAV_CANCEL_CONTRACT_ID = "robonix/skill/embodied_nav/navigate/cancel"
NAV_NAMESPACE = "robonix/skill/embodied_nav"


def _halt_manager_sync(manager: NavigationRunManager) -> None:
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(manager.emergency_stop_active())
    except RuntimeError:
        asyncio.run(manager.emergency_stop_active())


def create_skill():
    """Build and wire the async Thor embodied navigation Robonix Skill."""
    from embodied_nav_mcp import (
        CancelNavigate_Request,
        CancelNavigate_Response,
        GetNavigateStatus_Request,
        GetNavigateStatus_Response,
        NavigateInstruction_Request,
        NavigateInstruction_Response,
    )
    from robonix_api import Ok, Skill

    provider_id = os.environ.get("ROBONIX_PROVIDER_ID", "embodied_nav").strip() or "embodied_nav"
    console = ThorConsoleClient(
        console_url=os.environ.get("LIGHTNAV_CONSOLE_URL", DEFAULT_CONSOLE_URL),
        token_path=os.environ.get("LIGHTNAV_TOKEN_PATH", "").strip() or None,
    )
    manager = NavigationRunManager(
        provider_id=provider_id,
        console=console,
        default_peer_contract_id=os.environ.get("PEER_CONTRACT_ID", ""),
        default_peer_provider_id=os.environ.get("PEER_PROVIDER_ID", ""),
        default_timeout_s=float(os.environ.get("LIGHTNAV_TIMEOUT_S", "180.0")),
        mock_duration_s=float(os.environ.get("MOCK_DURATION_S", "1.5")),
    )

    skill = Skill(id=provider_id, namespace=NAV_NAMESPACE)

    @skill.on_init
    def on_init(cfg: dict[str, Any]):
        console_url = str(cfg.get("console_url", "")).strip() or manager.console.console_url
        token_path = str(cfg.get("token_path", "")).strip() or None
        manager.console = ThorConsoleClient(console_url=console_url, token_path=token_path)
        if "peer_contract_id" in cfg:
            manager.default_peer_contract_id = str(cfg["peer_contract_id"]).strip()
        if "peer_provider_id" in cfg:
            manager.default_peer_provider_id = str(cfg["peer_provider_id"]).strip()
        if "timeout_s" in cfg:
            manager.default_timeout_s = float(cfg["timeout_s"])
        if "mock_duration_s" in cfg:
            manager.mock_duration_s = float(cfg["mock_duration_s"])
        return Ok()

    @skill.on_activate
    def on_activate():
        return Ok()

    @skill.on_deactivate
    def on_deactivate():
        _halt_manager_sync(manager)
        return Ok()

    @skill.on_shutdown
    def on_shutdown():
        _halt_manager_sync(manager)
        return Ok()

    @skill.mcp(NAV_CONTRACT_ID)
    async def navigate(req: NavigateInstruction_Request) -> NavigateInstruction_Response:
        """Start an asynchronous Thor LightNav navigation run and return a run_id."""
        res = await manager.start_run(
            task_id=req.task_id,
            instruction=req.instruction,
            mock_mode=req.mock_mode,
            peer_contract_id=req.peer_contract_id,
            peer_provider_id=req.peer_provider_id,
            timeout_s=req.timeout_s,
        )
        return NavigateInstruction_Response(**asdict(res))

    @skill.mcp(NAV_STATUS_CONTRACT_ID)
    async def status(req: GetNavigateStatus_Request) -> GetNavigateStatus_Response:
        """Query live progress and terminal result for a navigation run."""
        res = await manager.get_status_live(req.run_id)
        return GetNavigateStatus_Response(**asdict(res))

    @skill.mcp(NAV_CANCEL_CONTRACT_ID)
    async def cancel(req: CancelNavigate_Request) -> CancelNavigate_Response:
        """Cancel a running navigation task and immediately trigger Thor /api/stop."""
        res = await manager.cancel_run(req.run_id)
        return CancelNavigate_Response(**asdict(res))

    return skill


if __name__ == "__main__":
    create_skill().run()
