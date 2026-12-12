#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Peer receiver Skill -- handles cross-machine arrival handoff events via MCP."""

import json
import logging
import os
import socket
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("peer_receiver")

CONTRACT_ID = "robonix/skill/peer_receiver/notify_arrival"
NAMESPACE = "robonix/skill/peer_receiver"


@dataclass
class ArrivalAck:
    """Internal representation of an arrival handoff acknowledgement."""

    acknowledged: bool
    receiver_id: str
    receiver_host: str
    ack_id: str
    received_at_ms: int
    message: str


class ArrivalRecorder:
    """In-memory and optional JSONL recorder for cross-machine arrival notifications."""

    def __init__(
        self,
        receiver_id: str,
        receiver_host: str,
        log_path: Path | None = None,
    ) -> None:
        self.receiver_id = receiver_id
        self.receiver_host = receiver_host
        self.log_path = log_path
        self.events: list[dict[str, Any]] = []

    def record(
        self,
        *,
        source_robot_id: str,
        task_id: str,
        instruction: str,
        mock_mode: bool,
        pose_x: float,
        pose_y: float,
        pose_yaw: float,
        payload_json: str,
    ) -> ArrivalAck:
        """Validate, persist, and acknowledge one peer arrival notification."""
        if not source_robot_id.strip():
            raise ValueError("source_robot_id must not be empty")
        if not task_id.strip():
            raise ValueError("task_id must not be empty")

        now_ms = int(time.time() * 1000)
        ack_id = f"ack-{uuid.uuid4().hex[:12]}"
        parsed_payload: Any = {}
        if payload_json.strip():
            try:
                parsed_payload = json.loads(payload_json)
            except json.JSONDecodeError:
                parsed_payload = {"raw": payload_json}

        event = {
            "ack_id": ack_id,
            "received_at_ms": now_ms,
            "receiver_id": self.receiver_id,
            "receiver_host": self.receiver_host,
            "source_robot_id": source_robot_id,
            "task_id": task_id,
            "instruction": instruction,
            "mock_mode": bool(mock_mode),
            "pose": {"x": float(pose_x), "y": float(pose_y), "yaw": float(pose_yaw)},
            "payload": parsed_payload,
        }
        self.events.append(event)

        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError as exc:
                log.warning("failed to persist arrival event to %s: %s", self.log_path, exc)

        mode_label = "mock" if mock_mode else "live"
        message = (
            f"Acknowledged {mode_label} arrival of '{source_robot_id}' for task '{task_id}' "
            f"at ({pose_x:.3f}, {pose_y:.3f}, yaw={pose_yaw:.3f})"
        )
        log.info("[%s] %s", ack_id, message)
        return ArrivalAck(
            acknowledged=True,
            receiver_id=self.receiver_id,
            receiver_host=self.receiver_host,
            ack_id=ack_id,
            received_at_ms=now_ms,
            message=message,
        )


def _resolve_receiver_host() -> str:
    return (
        os.environ.get("ROBONIX_ADVERTISE_HOST", "").strip()
        or socket.gethostname()
    )


def _default_log_path() -> Path:
    pkg_root = Path(__file__).resolve().parents[1]
    env_path = os.environ.get("PEER_RECEIVER_LOG_PATH", "").strip()
    if env_path:
        return Path(env_path)
    return pkg_root / "rbnx-build" / "data" / "arrivals.jsonl"


def create_skill():
    """Build and wire the Robonix Skill provider for peer arrival notifications."""
    from peer_receiver_mcp import ArrivalNotification_Request, ArrivalNotification_Response
    from robonix_api import Ok, Skill

    provider_id = os.environ.get("ROBONIX_PROVIDER_ID", "peer_receiver").strip() or "peer_receiver"
    recorder = ArrivalRecorder(
        receiver_id=provider_id,
        receiver_host=_resolve_receiver_host(),
        log_path=_default_log_path(),
    )
    skill = Skill(id=provider_id, namespace=NAMESPACE)

    @skill.on_init
    def on_init(cfg: dict):
        custom_log = str(cfg.get("log_path", "")).strip()
        if custom_log:
            recorder.log_path = Path(custom_log)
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

    @skill.mcp(CONTRACT_ID)
    async def notify_arrival(req: ArrivalNotification_Request) -> ArrivalNotification_Response:
        """Accept an arrival handoff payload from a navigating robot and return ACK."""
        ack = recorder.record(
            source_robot_id=req.source_robot_id,
            task_id=req.task_id,
            instruction=req.instruction,
            mock_mode=req.mock_mode,
            pose_x=req.pose_x,
            pose_y=req.pose_y,
            pose_yaw=req.pose_yaw,
            payload_json=req.payload_json,
        )
        return ArrivalNotification_Response(**asdict(ack))

    return skill


if __name__ == "__main__":
    create_skill().run()
