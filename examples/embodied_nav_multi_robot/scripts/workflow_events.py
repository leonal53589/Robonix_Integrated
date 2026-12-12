# SPDX-License-Identifier: MulanPSL-2.0
"""Shared Robot A completion event schema, feed (SSE/JSONL), and outbound handoff."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import httpx

DEFAULT_EVENT_TYPE = "robot_a_task_completed"
DEFAULT_SOURCE_ROBOT_ID = "robot_a_thor"
DEFAULT_PARTNER_CONTRACT = "robonix/skill/peer_receiver/notify_arrival"


def _parse_json_list(raw: Any) -> list[float]:
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [float(x) for x in parsed]
        except (ValueError, TypeError):
            pass
    return []


def build_completion_event(
    *,
    task_id: str,
    instruction: str,
    nav_status: dict[str, Any] | None = None,
    arm_status: dict[str, Any] | None = None,
    status: str = "",
    mock_mode: bool = True,
    source_robot_id: str = DEFAULT_SOURCE_ROBOT_ID,
    event_type: str = DEFAULT_EVENT_TYPE,
    message: str = "",
) -> dict[str, Any]:
    """Build a normalized terminal workflow completion payload for Station B subscribers."""
    nav = nav_status or {}
    arm = arm_status or {}
    nav_state = str(nav.get("state") or "")
    arm_state = str(arm.get("state") or "")
    resolved_status = status or arm_state or nav_state or "UNKNOWN"
    ok = resolved_status == "SUCCEEDED"

    nav_summary = {
        "run_id": str(nav.get("run_id") or ""),
        "state": nav_state,
        "stop_reason": str(nav.get("stop_reason") or ""),
        "travel_m": float(nav.get("travel_m") or 0.0),
        "elapsed_s": float(nav.get("elapsed_s") or 0.0),
        "pose": {
            "x": float(nav.get("pose_x") or 0.0),
            "y": float(nav.get("pose_y") or 0.0),
            "yaw": float(nav.get("pose_yaw") or 0.0),
        },
    }
    arm_summary = {
        "run_id": str(arm.get("run_id") or ""),
        "state": arm_state,
        "can_interface": str(arm.get("can_interface") or ""),
        "joint_index": int(arm.get("joint_index") or 0),
        "lift_delta_deg": float(arm.get("lift_delta_deg") or 0.0),
        "current_joints_deg": _parse_json_list(arm.get("current_joints_deg_json")),
        "target_joints_deg": _parse_json_list(arm.get("target_joints_deg_json")),
        "elapsed_s": float(arm.get("elapsed_s") or 0.0),
    }

    if not message:
        if ok:
            message = (
                f"Robot A completed nav (travel={nav_summary['travel_m']:.2f}m) and "
                f"arm ({arm_summary['can_interface']} J{arm_summary['joint_index']} "
                f"{arm_summary['lift_delta_deg']:+.1f}deg); Station B may begin."
            )
        else:
            message = f"Robot A workflow ended with status={resolved_status}."

    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": event_type,
        "task_id": str(task_id or nav.get("task_id") or arm.get("task_id") or "unknown"),
        "source_robot_id": source_robot_id,
        "status": resolved_status,
        "ok": ok,
        "mock_mode": bool(mock_mode),
        "completed_at_ms": int(time.time() * 1000),
        "instruction": instruction,
        "nav": nav_summary,
        "arm": arm_summary,
        "message": message,
    }


class CompletionFeed:
    """Thread-safe ring buffer + JSONL store backing GET /api/completions and SSE streams."""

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
        """Assign monotonic sequence number, persist to JSONL, and wake SSE subscribers."""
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

    def list_after(self, after_seq: int = 0, limit: int = 50) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            matched = [ev for ev in self._events if int(ev.get("seq") or 0) > after_seq]
            if limit > 0:
                matched = matched[-limit:]
            return self._next_seq - 1, matched

    def wait_after(self, after_seq: int, timeout_s: float = 15.0) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                matched = [ev for ev in self._events if int(ev.get("seq") or 0) > after_seq]
                if matched:
                    return matched
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(timeout=remaining)


def post_completion_json(url: str, event: dict[str, Any], timeout_s: float = 5.0) -> dict[str, Any]:
    """POST completion JSON directly without HTTP proxy interference."""
    with httpx.Client(trust_env=False, timeout=timeout_s) as client:
        resp = client.post(url, json=event)
        resp.raise_for_status()
        try:
            data = resp.json()
            return data if isinstance(data, dict) else {"status_code": resp.status_code}
        except ValueError:
            return {"status_code": resp.status_code, "text": resp.text}


def call_partner_robonix_mcp(
    *,
    event: dict[str, Any],
    partner_atlas: str = "",
    partner_contract: str = DEFAULT_PARTNER_CONTRACT,
    partner_provider_id: str = "",
    consumer_id: str = "robot_a_handoff",
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Push completion event to a partner Robonix MCP Skill (local or separate Atlas)."""
    from embodied_nav.peer_handoff import call_mcp_capability
    from robonix_api.atlas import _Atlas

    atlas_client = _Atlas(endpoint=partner_atlas) if partner_atlas.strip() else None
    pose = event.get("nav", {}).get("pose", {}) if isinstance(event.get("nav"), dict) else {}
    if partner_contract.endswith("/notify_arrival") or partner_contract.endswith("notify_arrival"):
        arguments: dict[str, Any] = {
            "source_robot_id": str(event.get("source_robot_id") or DEFAULT_SOURCE_ROBOT_ID),
            "task_id": str(event.get("task_id") or ""),
            "instruction": str(event.get("instruction") or event.get("message") or ""),
            "mock_mode": bool(event.get("mock_mode", True)),
            "pose_x": float(pose.get("x") or 0.0),
            "pose_y": float(pose.get("y") or 0.0),
            "pose_yaw": float(pose.get("yaw") or 0.0),
            "payload_json": json.dumps(event, ensure_ascii=False),
        }
    else:
        arguments = {
            "task_id": str(event.get("task_id") or ""),
            "status": str(event.get("status") or ""),
            "payload_json": json.dumps(event, ensure_ascii=False),
        }

    provider_id, endpoint, payload = asyncio.run(
        call_mcp_capability(
            consumer_id=consumer_id,
            contract_id=partner_contract,
            provider_id=partner_provider_id,
            arguments=arguments,
            timeout_s=timeout_s,
            atlas_client=atlas_client,
        )
    )
    return {
        "provider_id": provider_id,
        "endpoint": endpoint,
        "ack": payload,
    }


def deliver_completion_handoff(
    event: dict[str, Any],
    *,
    publish_url: str = "",
    webhook_url: str = "",
    partner_atlas: str = "",
    partner_contract: str = "",
    partner_provider_id: str = "",
) -> dict[str, Any]:
    """Deliver a terminal workflow event to the Web feed, HTTP webhook, and/or partner Robonix."""
    report: dict[str, Any] = {"event_id": event.get("event_id"), "status": event.get("status")}

    if publish_url.strip():
        try:
            report["publish"] = post_completion_json(publish_url.strip(), event, timeout_s=3.0)
        except Exception as exc:  # noqa: BLE001
            report["publish_error"] = str(exc)

    if webhook_url.strip():
        try:
            report["webhook"] = post_completion_json(webhook_url.strip(), event, timeout_s=8.0)
        except Exception as exc:  # noqa: BLE001
            report["webhook_error"] = str(exc)

    if partner_atlas.strip() or partner_contract.strip():
        contract = partner_contract.strip() or DEFAULT_PARTNER_CONTRACT
        try:
            report["partner_mcp"] = call_partner_robonix_mcp(
                event=event,
                partner_atlas=partner_atlas,
                partner_contract=contract,
                partner_provider_id=partner_provider_id,
            )
        except Exception as exc:  # noqa: BLE001
            report["partner_mcp_error"] = str(exc)

    return report
