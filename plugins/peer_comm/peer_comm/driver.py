#!/usr/bin/env python3
"""Robonix MCP Skill driver for unified peer communication (`robonix/skill/peer_comm`)."""

from __future__ import annotations

import logging
import os
import socket
from dataclasses import asdict
from pathlib import Path

from .events import PeerEventRecorder

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("peer_comm.driver")

NAMESPACE = "robonix/skill/peer_comm"
NOTIFY_CONTRACT = f"{NAMESPACE}/notify"
READY_CONTRACT = f"{NAMESPACE}/station_ready"


def _resolve_receiver_host() -> str:
    return os.environ.get("ROBONIX_ADVERTISE_HOST", "").strip() or socket.gethostname()


def _default_log_path() -> Path:
    pkg_root = Path(__file__).resolve().parents[1]
    env_path = os.environ.get("ROBONIX_PEER_COMM_LOG_PATH", os.environ.get("PEER_RECEIVER_LOG_PATH", "")).strip()
    if env_path:
        return Path(env_path)
    return pkg_root / "rbnx-build" / "data" / "peer_events.jsonl"


def create_skill():
    from peer_comm_mcp import (
        PeerNotify_Request,
        PeerNotify_Response,
        StationReady_Request,
        StationReady_Response,
    )
    from robonix_api import Ok, Skill

    provider_id = os.environ.get("ROBONIX_PROVIDER_ID", "peer_comm").strip() or "peer_comm"
    recorder = PeerEventRecorder(
        receiver_id=provider_id,
        receiver_host=_resolve_receiver_host(),
        log_path=_default_log_path(),
    )
    skill = Skill(id=provider_id, namespace=NAMESPACE)

    @skill.on_init
    def on_init(cfg: dict):
        custom_log = str((cfg or {}).get("log_path", "")).strip()
        if custom_log:
            recorder.feed.log_path = Path(custom_log)
        return Ok()

    @skill.on_activate
    def on_activate():
        return Ok()

    @skill.on_deactivate
    def on_deactivate():
        return Ok()

    @skill.on_shutdown
    def on_shutdown():
        return Ok()

    @skill.mcp(NOTIFY_CONTRACT)
    async def notify(req: PeerNotify_Request) -> PeerNotify_Response:
        """Accept a peer arrival, station completion, or cancel handoff notification."""
        ack = recorder.record(
            source_robot_id=req.source_robot_id,
            target_robot_id=req.target_robot_id,
            task_id=req.task_id,
            event_type=req.event_type,
            status=req.status,
            instruction=req.instruction,
            mock_mode=req.mock_mode,
            pose_x=req.pose_x,
            pose_y=req.pose_y,
            pose_yaw=req.pose_yaw,
            payload_json=req.payload_json,
        )
        return PeerNotify_Response(**asdict(ack))

    @skill.mcp(READY_CONTRACT)
    async def station_ready(req: StationReady_Request) -> StationReady_Response:
        """Query whether a peer station published a matching completion/readiness event."""
        res = recorder.check_ready(
            source_robot_id=req.source_robot_id,
            event_type=req.event_type,
            after_seq=req.after_seq,
            required_status=req.required_status,
        )
        return StationReady_Response(**asdict(res))

    return skill


if __name__ == "__main__":
    create_skill().run()
