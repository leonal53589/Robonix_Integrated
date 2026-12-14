"""Bidirectional multi-robot event schema, JSONL/ring-buffer feed, and cancel propagation."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_EVENT_TYPE = "station_handoff"
DEFAULT_PEER_CONTRACT = "robonix/skill/peer_comm/notify"


@dataclass
class PeerNotifyAck:
    acknowledged: bool
    receiver_id: str
    receiver_host: str
    ack_id: str
    received_at_ms: int
    seq: int
    message: str


@dataclass
class StationReadyState:
    ready: bool
    latest_seq: int
    task_id: str
    status: str
    event_json: str
    detail: str


def build_peer_event(
    *,
    source_robot_id: str,
    target_robot_id: str = "",
    task_id: str,
    event_type: str = DEFAULT_EVENT_TYPE,
    status: str = "SUCCEEDED",
    instruction: str = "",
    mock_mode: bool = True,
    pose: dict[str, float] | None = None,
    payload: dict[str, Any] | None = None,
    message: str = "",
) -> dict[str, Any]:
    """Create a normalized multi-robot coordination payload."""
    clean_pose = pose or {"x": 0.0, "y": 0.0, "yaw": 0.0}
    resolved_status = (status or "SUCCEEDED").upper()
    ok = resolved_status == "SUCCEEDED"
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": event_type or DEFAULT_EVENT_TYPE,
        "source_robot_id": source_robot_id,
        "target_robot_id": target_robot_id,
        "task_id": task_id,
        "status": resolved_status,
        "ok": ok,
        "mock_mode": bool(mock_mode),
        "completed_at_ms": int(time.time() * 1000),
        "instruction": instruction,
        "pose": {
            "x": float(clean_pose.get("x", 0.0)),
            "y": float(clean_pose.get("y", 0.0)),
            "yaw": float(clean_pose.get("yaw", 0.0)),
        },
        "payload": payload or {},
        "message": message or f"{source_robot_id} emitted {event_type} ({resolved_status})",
    }


class PeerEventFeed:
    """Thread-safe in-memory ring buffer + optional JSONL persistence."""

    def __init__(self, log_path: Path | None = None, maxlen: int = 200) -> None:
        self.log_path = log_path
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._next_seq = 1
        self._load_existing()

    def _load_existing(self) -> None:
        if self.log_path is None or not self.log_path.exists():
            return
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        max_seq = 0
        for line in lines[-200:]:
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            seq = int(ev.get("seq") or 0)
            if seq <= 0:
                max_seq += 1
                seq = max_seq
                ev["seq"] = seq
            else:
                max_seq = max(max_seq, seq)
            self._events.append(ev)
        self._next_seq = max_seq + 1

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._next_seq - 1

    def publish(self, event: dict[str, Any]) -> dict[str, Any]:
        stored = dict(event)
        with self._cond:
            seq = self._next_seq
            self._next_seq += 1
            stored["seq"] = seq
            stored.setdefault("event_id", f"evt-{uuid.uuid4().hex[:12]}")
            stored.setdefault("event_type", DEFAULT_EVENT_TYPE)
            stored.setdefault("completed_at_ms", int(time.time() * 1000))
            self._events.append(stored)
            if self.log_path is not None:
                try:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.log_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(stored, ensure_ascii=False) + "\n")
                except OSError:
                    pass
            self._cond.notify_all()
        return stored

    def find_latest_match(
        self,
        *,
        source_robot_id: str = "",
        event_type: str = "",
        after_seq: int = 0,
        required_status: str = "SUCCEEDED",
    ) -> tuple[int, dict[str, Any] | None]:
        with self._lock:
            latest = self._next_seq - 1
            req_status = required_status.strip().upper()
            for ev in reversed(self._events):
                if int(ev.get("seq") or 0) <= after_seq:
                    break
                if source_robot_id and ev.get("source_robot_id") != source_robot_id:
                    continue
                if event_type and ev.get("event_type") != event_type:
                    continue
                if req_status and str(ev.get("status") or "").upper() != req_status:
                    continue
                return latest, dict(ev)
            return latest, None

    def list_after(self, after_seq: int = 0, limit: int = 50) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            matched = [ev for ev in self._events if int(ev.get("seq") or 0) > after_seq]
            if limit > 0:
                matched = matched[-limit:]
            return self._next_seq - 1, matched


class PeerEventRecorder:
    """Validates, stores, and queries peer events for `peer_comm` MCP tools."""

    def __init__(
        self,
        receiver_id: str,
        receiver_host: str,
        log_path: Path | None = None,
    ) -> None:
        self.receiver_id = receiver_id
        self.receiver_host = receiver_host
        self.feed = PeerEventFeed(log_path=log_path)

    def record(
        self,
        *,
        source_robot_id: str,
        target_robot_id: str = "",
        task_id: str,
        event_type: str = DEFAULT_EVENT_TYPE,
        status: str = "SUCCEEDED",
        instruction: str = "",
        mock_mode: bool = True,
        pose_x: float = 0.0,
        pose_y: float = 0.0,
        pose_yaw: float = 0.0,
        payload_json: str = "",
    ) -> PeerNotifyAck:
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

        event = build_peer_event(
            source_robot_id=source_robot_id.strip(),
            target_robot_id=target_robot_id.strip(),
            task_id=task_id.strip(),
            event_type=(event_type or DEFAULT_EVENT_TYPE).strip(),
            status=(status or "SUCCEEDED").strip(),
            instruction=instruction,
            mock_mode=bool(mock_mode),
            pose={"x": float(pose_x), "y": float(pose_y), "yaw": float(pose_yaw)},
            payload=parsed_payload if isinstance(parsed_payload, dict) else {"value": parsed_payload},
        )
        event["ack_id"] = ack_id
        event["received_at_ms"] = now_ms
        event["receiver_id"] = self.receiver_id
        event["receiver_host"] = self.receiver_host
        stored = self.feed.publish(event)
        mode_label = "mock" if mock_mode else "live"
        message = (
            f"Acknowledged {mode_label} {stored['event_type']} from '{source_robot_id}' "
            f"(task='{task_id}', status={stored['status']}, seq={stored['seq']})"
        )
        return PeerNotifyAck(
            acknowledged=True,
            receiver_id=self.receiver_id,
            receiver_host=self.receiver_host,
            ack_id=ack_id,
            received_at_ms=now_ms,
            seq=int(stored["seq"]),
            message=message,
        )

    def check_ready(
        self,
        *,
        source_robot_id: str = "",
        event_type: str = "",
        after_seq: int = 0,
        required_status: str = "SUCCEEDED",
    ) -> StationReadyState:
        latest_seq, matched = self.feed.find_latest_match(
            source_robot_id=source_robot_id.strip(),
            event_type=event_type.strip(),
            after_seq=int(after_seq),
            required_status=required_status,
        )
        if matched is None:
            return StationReadyState(
                ready=False,
                latest_seq=latest_seq,
                task_id="",
                status="WAITING",
                event_json="",
                detail=(
                    f"waiting for source={source_robot_id or '*'} "
                    f"event={event_type or '*'} status={required_status or '*'} after seq {after_seq}"
                ),
            )
        return StationReadyState(
            ready=True,
            latest_seq=latest_seq,
            task_id=str(matched.get("task_id") or ""),
            status=str(matched.get("status") or ""),
            event_json=json.dumps(matched, ensure_ascii=False),
            detail=f"matched seq={matched.get('seq')} task_id={matched.get('task_id')}",
        )


def post_json_no_proxy(url: str, payload: dict[str, Any], timeout_s: float = 5.0) -> dict[str, Any]:
    """HTTP JSON POST bypassing local proxy environment variables."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
            return parsed if isinstance(parsed, dict) else {"status_code": resp.status, "body": parsed}
        except json.JSONDecodeError:
            return {"status_code": resp.status, "text": raw}


def forward_cancel_event(
    *,
    source_robot_id: str,
    target_robot_id: str,
    task_id: str,
    reason: str = "operator cancel",
    webhook_url: str = "",
) -> dict[str, Any]:
    """Build (and optionally POST) a cross-robot cancel propagation notice."""
    event = build_peer_event(
        source_robot_id=source_robot_id,
        target_robot_id=target_robot_id,
        task_id=task_id,
        event_type="task_cancel",
        status="CANCELED",
        instruction=reason,
        mock_mode=False,
        payload={"reason": reason},
        message=f"Cancel forwarded from {source_robot_id} to {target_robot_id}: {reason}",
    )
    report: dict[str, Any] = {"event": event}
    if webhook_url.strip():
        report["webhook"] = post_json_no_proxy(webhook_url.strip(), event, timeout_s=5.0)
    return report
