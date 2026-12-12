#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Single-process Laptop Supervisor Web Console + optional managed peer_receiver runner."""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlsplit

EXAMPLE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXAMPLE_ROOT.parents[1]
SCRIPTS_DIR = EXAMPLE_ROOT / "scripts"
STATIC_DIR = Path(__file__).resolve().parent / "static"
API_PATH = REPO_ROOT / "pylib" / "robonix-api"
NAV_PKG = EXAMPLE_ROOT / "skills" / "embodied_nav"
PEER_PKG = EXAMPLE_ROOT / "skills" / "peer_receiver"
PEER_PROTO_GEN = PEER_PKG / "rbnx-build" / "codegen" / "proto_gen"

for candidate in (SCRIPTS_DIR, API_PATH, NAV_PKG, PEER_PROTO_GEN):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from embodied_nav.peer_handoff import call_mcp_capability
from robonix_api import ATLAS, Transport
from workflow_events import CompletionFeed, build_completion_event, deliver_completion_handoff
from supervisor import (
    ARM_CANCEL_CONTRACT,
    ARM_CONTRACT,
    ARM_STATUS_CONTRACT,
    EXECUTOR_CONTROL_CONTRACT,
    EXECUTOR_EXECUTE_CONTRACT,
    EXECUTOR_LIST_CONTRACT,
    NAV_CANCEL_CONTRACT,
    NAV_CONTRACT,
    NAV_STATUS_CONTRACT,
    PEER_CONTRACT,
    TERMINAL_STATES,
    _executor_grpc_call,
)


def _detect_tailscale_ip() -> str:
    try:
        out = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=2).strip()
        for line in out.splitlines():
            if line.strip():
                return line.strip()
    except Exception:  # noqa: BLE001
        pass
    return "127.0.0.1"


class SupervisorWebState:
    """Thread-safe coordinator backing the Laptop Supervisor HTTP dashboard."""

    def __init__(
        self,
        *,
        atlas_endpoint: str,
        advertise_host: str,
        arrivals_path: Path,
        spawn_peer: bool,
        completions_path: Path | None = None,
        default_webhook_url: str = "",
        default_partner_atlas: str = "",
        default_partner_contract: str = "",
    ) -> None:
        self.atlas_endpoint = atlas_endpoint
        self.advertise_host = advertise_host
        self.arrivals_path = arrivals_path
        self.spawn_peer = spawn_peer
        self.default_webhook_url = default_webhook_url.strip()
        self.default_partner_atlas = default_partner_atlas.strip()
        self.default_partner_contract = default_partner_contract.strip()
        if completions_path is None:
            completions_path = arrivals_path.with_name("completions.jsonl")
        self.completion_feed = CompletionFeed(log_path=completions_path)
        self._peer_proc: subprocess.Popen[str] | None = None
        self._peer_logs: deque[str] = deque(maxlen=80)
        self._rtdl_lock = threading.Lock()
        self._rtdl_state: dict[str, Any] = {
            "active": False,
            "plan_id": "",
            "events": [],
            "last_error": "",
        }

    def publish_completion(
        self,
        event: dict[str, Any],
        *,
        webhook_url: str = "",
        partner_atlas: str = "",
        partner_contract: str = "",
        partner_provider_id: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Persist completion event into the SSE feed and dispatch outbound partner hooks."""
        stored = self.completion_feed.publish(event)
        delivery = deliver_completion_handoff(
            stored,
            webhook_url=webhook_url.strip() or self.default_webhook_url,
            partner_atlas=partner_atlas.strip() or self.default_partner_atlas,
            partner_contract=partner_contract.strip() or self.default_partner_contract,
            partner_provider_id=partner_provider_id.strip(),
        )
        with self._rtdl_lock:
            self._rtdl_state["events"].append(
                f"published completion seq={stored['seq']} status={stored.get('status')} task={stored.get('task_id')}"
            )
        return stored, delivery

    def start_peer_if_needed(self) -> None:
        """Spawn Laptop peer_receiver Skill as a managed child process unless disabled."""
        if not self.spawn_peer:
            return
        env = dict(os.environ)
        env["ROBONIX_ATLAS"] = self.atlas_endpoint
        env["ROBONIX_PROVIDER_BIND_HOST"] = "0.0.0.0"
        env["ROBONIX_ADVERTISE_HOST"] = self.advertise_host
        env["PEER_RECEIVER_LOG_PATH"] = str(self.arrivals_path)
        cmd = ["bash", str(PEER_PKG / "scripts" / "start.sh")]
        self._peer_proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._drain_peer_logs, daemon=True).start()

    def _drain_peer_logs(self) -> None:
        proc = self._peer_proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            clean = line.rstrip()
            if clean:
                self._peer_logs.append(clean)

    def stop_peer(self) -> None:
        proc = self._peer_proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    def read_arrivals(self, limit: int = 15) -> list[dict[str, Any]]:
        if not self.arrivals_path.exists():
            return []
        try:
            lines = self.arrivals_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        events: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        events.reverse()
        return events

    def get_overview(self) -> dict[str, Any]:
        atlas_ok = True
        atlas_error = ""
        providers_out: list[dict[str, Any]] = []
        try:
            providers = ATLAS.query()
            for p in providers:
                providers_out.append(
                    {
                        "id": p.id,
                        "kind": p.kind.name,
                        "namespace": p.namespace,
                        "state": p.state.name,
                        "state_detail": p.state_detail,
                        "capabilities": [
                            {
                                "contract_id": c.contract_id,
                                "transport": c.transport.name,
                            }
                            for c in p.capabilities
                        ],
                    }
                )
        except Exception as exc:  # noqa: BLE001
            atlas_ok = False
            atlas_error = str(exc)

        nav_status: dict[str, Any] = {}
        nav_error = ""
        has_nav = any(
            c["contract_id"] == NAV_STATUS_CONTRACT
            for p in providers_out
            for c in p["capabilities"]
        )
        if atlas_ok and has_nav:
            try:
                _, endpoint, nav_status = asyncio.run(
                    call_mcp_capability(
                        consumer_id="web_supervisor",
                        contract_id=NAV_STATUS_CONTRACT,
                        arguments={"run_id": ""},
                        timeout_s=5.0,
                    )
                )
                nav_status["_endpoint"] = endpoint
            except Exception as exc:  # noqa: BLE001
                nav_error = str(exc)

        thor_console: dict[str, Any] = {}
        raw_thor = nav_status.get("thor_status_json")
        if isinstance(raw_thor, str) and raw_thor.strip():
            try:
                thor_console = json.loads(raw_thor)
            except json.JSONDecodeError:
                thor_console = {}

        arm_status: dict[str, Any] = {}
        arm_error = ""
        has_arm = any(
            c["contract_id"] == ARM_STATUS_CONTRACT
            for p in providers_out
            for c in p["capabilities"]
        )
        if atlas_ok and has_arm:
            try:
                _, arm_ep, arm_status = asyncio.run(
                    call_mcp_capability(
                        consumer_id="web_supervisor",
                        contract_id=ARM_STATUS_CONTRACT,
                        arguments={"run_id": ""},
                        timeout_s=5.0,
                    )
                )
                arm_status["_endpoint"] = arm_ep
            except Exception as exc:  # noqa: BLE001
                arm_error = str(exc)

        active_plans: dict[str, Any] = {"count": 0, "plans": []}
        executor_error = ""
        has_executor = any(
            c["contract_id"] == EXECUTOR_LIST_CONTRACT
            for p in providers_out
            for c in p["capabilities"]
        )
        if atlas_ok and has_executor:
            try:
                import executor_pb2
                import robonix_contracts_pb2_grpc as cgrpc

                ch, gch = _executor_grpc_call(EXECUTOR_LIST_CONTRACT, "web_supervisor")
                with ch, gch:
                    stub = cgrpc.RobonixSystemExecutorListActivePlansStub(gch)
                    resp = stub.ListActivePlans(
                        executor_pb2.ListActivePlans_Request(), timeout=3.0
                    )
                    active_plans = json.loads(resp.plans_json or '{"count":0,"plans":[]}')
            except Exception as exc:  # noqa: BLE001
                executor_error = str(exc)

        with self._rtdl_lock:
            rtdl_snapshot = {
                "active": self._rtdl_state["active"],
                "plan_id": self._rtdl_state["plan_id"],
                "events": list(self._rtdl_state["events"][-12:]),
                "last_error": self._rtdl_state["last_error"],
            }

        peer_alive = (
            self._peer_proc is not None and self._peer_proc.poll() is None
            if self.spawn_peer
            else None
        )
        latest_seq, latest_completions = self.completion_feed.list_after(after_seq=0, limit=15)
        return {
            "timestamp_ms": int(time.time() * 1000),
            "atlas_endpoint": self.atlas_endpoint,
            "advertise_host": self.advertise_host,
            "atlas_ok": atlas_ok,
            "atlas_error": atlas_error,
            "providers": providers_out,
            "nav_status": nav_status,
            "nav_error": nav_error,
            "arm_status": arm_status,
            "arm_error": arm_error,
            "thor_console": thor_console,
            "executor_plans": active_plans,
            "executor_error": executor_error,
            "rtdl": rtdl_snapshot,
            "arrivals": self.read_arrivals(),
            "completions": list(reversed(latest_completions)),
            "completions_latest_seq": latest_seq,
            "peer_managed": self.spawn_peer,
            "peer_process_alive": peer_alive,
            "peer_logs": list(self._peer_logs)[-20:],
        }

    def dispatch_navigate(self, body: dict[str, Any]) -> dict[str, Any]:
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("instruction must not be empty")
        task_id = str(body.get("task_id") or "").strip() or f"web-{uuid.uuid4().hex[:8]}"
        mock_mode = bool(body.get("mock_mode", True))
        dispatch_mode = str(body.get("dispatch_mode") or "mcp").strip().lower()
        peer_enabled = bool(body.get("peer_enabled", True))
        timeout_s = float(body.get("timeout_s") or 180.0)
        with_arm_lift = bool(body.get("with_arm_lift", False))
        arm_args = {
            "task_id": f"{task_id}-arm",
            "can_interface": str(body.get("arm_can") or "").strip(),
            "joint_index": int(body.get("arm_joint") or 2),
            "lift_delta_deg": float(body.get("arm_delta_deg") or 12.0),
            "speed_pct": int(body.get("arm_speed_pct") or 15),
            "hold_s": float(body.get("arm_hold_s") if body.get("arm_hold_s") is not None else 1.0),
            "mock_mode": bool(body.get("arm_mock_mode", mock_mode)),
            "timeout_s": float(body.get("arm_timeout_s") or 30.0),
        }
        peer_contract = PEER_CONTRACT if peer_enabled else "none"
        webhook_url = str(body.get("webhook_url") or "").strip()
        partner_atlas = str(body.get("partner_atlas") or "").strip()
        partner_contract = str(body.get("partner_contract") or "").strip()

        if dispatch_mode == "rtdl":
            return self._dispatch_rtdl(
                task_id=task_id,
                instruction=instruction,
                mock_mode=mock_mode,
                peer_contract=peer_contract,
                timeout_s=timeout_s,
                with_arm_lift=with_arm_lift,
                arm_args=arm_args,
                webhook_url=webhook_url,
                partner_atlas=partner_atlas,
                partner_contract=partner_contract,
            )

        provider, endpoint, resp = asyncio.run(
            call_mcp_capability(
                consumer_id="web_supervisor",
                contract_id=NAV_CONTRACT,
                arguments={
                    "task_id": task_id,
                    "instruction": instruction,
                    "mock_mode": mock_mode,
                    "peer_contract_id": peer_contract,
                    "peer_provider_id": "",
                    "timeout_s": timeout_s,
                },
                timeout_s=15.0,
            )
        )
        if with_arm_lift and resp.get("accepted"):
            nav_run_id = str(resp.get("run_id") or "")
            self._spawn_mcp_arm_handoff(
                task_id=task_id,
                instruction=instruction,
                mock_mode=mock_mode,
                nav_run_id=nav_run_id,
                arm_args=arm_args,
                webhook_url=webhook_url,
                partner_atlas=partner_atlas,
                partner_contract=partner_contract,
            )
        return {
            "mode": "mcp",
            "provider_id": provider,
            "endpoint": endpoint,
            "with_arm_lift": with_arm_lift,
            "result": resp,
        }

    def _spawn_mcp_arm_handoff(
        self,
        *,
        task_id: str,
        instruction: str,
        mock_mode: bool,
        nav_run_id: str,
        arm_args: dict[str, Any],
        webhook_url: str = "",
        partner_atlas: str = "",
        partner_contract: str = "",
    ) -> None:
        with self._rtdl_lock:
            self._rtdl_state["events"].append(
                f"armed Task 2 piper_arm/lift after nav_run={nav_run_id}"
            )

        def _wait_and_lift() -> None:
            deadline = time.monotonic() + float(arm_args.get("timeout_s", 30.0)) + 200.0
            try:
                nav_final: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    _, _, st = asyncio.run(
                        call_mcp_capability(
                            consumer_id="web_supervisor",
                            contract_id=NAV_STATUS_CONTRACT,
                            arguments={"run_id": nav_run_id},
                            timeout_s=8.0,
                        )
                    )
                    state = str(st.get("state") or "")
                    if state == "SUCCEEDED":
                        nav_final = st
                        break
                    if state in TERMINAL_STATES:
                        with self._rtdl_lock:
                            self._rtdl_state["events"].append(
                                f"nav ended with {state}; skipped piper_arm/lift"
                            )
                        self.publish_completion(
                            build_completion_event(
                                task_id=task_id,
                                instruction=instruction,
                                nav_status=st,
                                arm_status={},
                                status=state,
                                mock_mode=mock_mode,
                            ),
                            webhook_url=webhook_url,
                            partner_atlas=partner_atlas,
                            partner_contract=partner_contract,
                        )
                        return
                    time.sleep(0.6)
                else:
                    return

                _, _, arm_res = asyncio.run(
                    call_mcp_capability(
                        consumer_id="web_supervisor",
                        contract_id=ARM_CONTRACT,
                        arguments=arm_args,
                        timeout_s=12.0,
                    )
                )
                arm_run_id = str(arm_res.get("run_id") or "")
                with self._rtdl_lock:
                    self._rtdl_state["events"].append(
                        f"nav SUCCEEDED -> triggered piper_arm/lift: accepted={arm_res.get('accepted')} run_id={arm_run_id}"
                    )
                if not arm_res.get("accepted"):
                    self.publish_completion(
                        build_completion_event(
                            task_id=task_id,
                            instruction=instruction,
                            nav_status=nav_final,
                            arm_status=arm_res,
                            status="FAILED",
                            mock_mode=mock_mode,
                        ),
                        webhook_url=webhook_url,
                        partner_atlas=partner_atlas,
                        partner_contract=partner_contract,
                    )
                    return

                arm_final: dict[str, Any] = arm_res
                arm_deadline = time.monotonic() + float(arm_args.get("timeout_s", 30.0)) + 15.0
                while time.monotonic() < arm_deadline:
                    _, _, ast = asyncio.run(
                        call_mcp_capability(
                            consumer_id="web_supervisor",
                            contract_id=ARM_STATUS_CONTRACT,
                            arguments={"run_id": arm_run_id},
                            timeout_s=8.0,
                        )
                    )
                    arm_final = ast
                    if str(ast.get("state") or "") in TERMINAL_STATES:
                        break
                    time.sleep(0.4)

                self.publish_completion(
                    build_completion_event(
                        task_id=task_id,
                        instruction=instruction,
                        nav_status=nav_final,
                        arm_status=arm_final,
                        status=str(arm_final.get("state") or "FAILED"),
                        mock_mode=mock_mode,
                    ),
                    webhook_url=webhook_url,
                    partner_atlas=partner_atlas,
                    partner_contract=partner_contract,
                )
            except Exception as exc:  # noqa: BLE001
                with self._rtdl_lock:
                    self._rtdl_state["events"].append(f"arm handoff error: {exc}")

        threading.Thread(target=_wait_and_lift, daemon=True).start()

    def dispatch_arm_lift(self, body: dict[str, Any]) -> dict[str, Any]:
        task_id = str(body.get("task_id") or "").strip() or f"web-arm-{uuid.uuid4().hex[:8]}"
        args = {
            "task_id": task_id,
            "can_interface": str(body.get("can_interface") or "").strip(),
            "joint_index": int(body.get("joint_index") or 2),
            "lift_delta_deg": float(body.get("lift_delta_deg") or 12.0),
            "speed_pct": int(body.get("speed_pct") or 15),
            "hold_s": float(body.get("hold_s") if body.get("hold_s") is not None else 1.0),
            "mock_mode": bool(body.get("mock_mode", True)),
            "timeout_s": float(body.get("timeout_s") or 30.0),
        }
        provider, endpoint, resp = asyncio.run(
            call_mcp_capability(
                consumer_id="web_supervisor",
                contract_id=ARM_CONTRACT,
                arguments=args,
                timeout_s=12.0,
            )
        )
        return {"provider_id": provider, "endpoint": endpoint, "result": resp}

    def _dispatch_rtdl(
        self,
        *,
        task_id: str,
        instruction: str,
        mock_mode: bool,
        peer_contract: str,
        timeout_s: float,
        with_arm_lift: bool = False,
        arm_args: dict[str, Any] | None = None,
        webhook_url: str = "",
        partner_atlas: str = "",
        partner_contract: str = "",
    ) -> dict[str, Any]:
        import executor_pb2
        import pilot_pb2
        import robonix_contracts_pb2_grpc as cgrpc

        with self._rtdl_lock:
            if self._rtdl_state["active"]:
                raise RuntimeError(
                    f"RTDL plan {self._rtdl_state['plan_id']} is still active"
                )
            plan_id = f"plan-{uuid.uuid4().hex[:8]}"
            self._rtdl_state = {
                "active": True,
                "plan_id": plan_id,
                "events": [f"submitted plan_id={plan_id} task_id={task_id}"],
                "last_error": "",
            }

        nav_args = {
            "task_id": task_id,
            "instruction": instruction,
            "mock_mode": mock_mode,
            "peer_contract_id": peer_contract,
            "peer_provider_id": "",
            "timeout_s": timeout_s,
        }
        nodes = [
            pilot_pb2.RtdlNode(
                node_kind=0,
                children=[1, 2] if with_arm_lift else [1],
                op_id="seq_0",
                description="Web-supervised embodied_nav + optional piper_arm plan",
            ),
            pilot_pb2.RtdlNode(
                node_kind=2,
                op_id="op_nav_1",
                description=instruction,
                call=pilot_pb2.CapabilityCall(
                    call_id=f"call-{uuid.uuid4().hex[:8]}",
                    provider_id="embodied_nav",
                    contract_id=NAV_CONTRACT,
                    args_json=json.dumps(nav_args, ensure_ascii=False),
                ),
            ),
        ]
        if with_arm_lift and arm_args is not None:
            nodes.append(
                pilot_pb2.RtdlNode(
                    node_kind=2,
                    op_id="op_arm_lift_2",
                    description="Lift PiPER follower arm after navigation arrival",
                    call=pilot_pb2.CapabilityCall(
                        call_id=f"call-{uuid.uuid4().hex[:8]}",
                        provider_id="piper_arm",
                        contract_id=ARM_CONTRACT,
                        args_json=json.dumps(arm_args, ensure_ascii=False),
                    ),
                )
            )
        plan = pilot_pb2.Plan(
            plan_id=plan_id,
            session_id="web_supervisor",
            round=1,
            root_index=0,
            nodes=nodes,
        )

        def _worker() -> None:
            try:
                ch, gch = _executor_grpc_call(EXECUTOR_EXECUTE_CONTRACT, "web_supervisor")
                with ch, gch:
                    stub = cgrpc.RobonixSystemExecutorExecuteStub(gch)
                    for ev in stub.Execute(executor_pb2.Plan() if False else plan):
                        msg = ""
                        if ev.HasField("plan_started"):
                            msg = f"plan_started: {ev.plan_started.plan_id}"
                        elif ev.HasField("node_state"):
                            ns = ev.node_state
                            err = ns.leaf_result.error if ns.HasField("leaf_result") else ""
                            msg = f"node {ns.op_id} state={ns.state} {ns.operator_detail} {err}".strip()
                        elif ev.HasField("plan_complete"):
                            pc = ev.plan_complete
                            msg = f"plan_complete: any_failed={pc.any_failed}"
                            if with_arm_lift or webhook_url or partner_atlas:
                                nav_st: dict[str, Any] = {}
                                arm_st: dict[str, Any] = {}
                                try:
                                    _, _, nav_st = asyncio.run(
                                        call_mcp_capability(
                                            consumer_id="web_supervisor",
                                            contract_id=NAV_STATUS_CONTRACT,
                                            arguments={"run_id": ""},
                                            timeout_s=5.0,
                                        )
                                    )
                                    if with_arm_lift:
                                        _, _, arm_st = asyncio.run(
                                            call_mcp_capability(
                                                consumer_id="web_supervisor",
                                                contract_id=ARM_STATUS_CONTRACT,
                                                arguments={"run_id": ""},
                                                timeout_s=5.0,
                                            )
                                        )
                                except Exception:  # noqa: BLE001
                                    pass
                                self.publish_completion(
                                    build_completion_event(
                                        task_id=task_id,
                                        instruction=instruction,
                                        nav_status=nav_st,
                                        arm_status=arm_st,
                                        status="SUCCEEDED" if not pc.any_failed else "FAILED",
                                        mock_mode=mock_mode,
                                    ),
                                    webhook_url=webhook_url,
                                    partner_atlas=partner_atlas,
                                    partner_contract=partner_contract,
                                )
                        if msg:
                            with self._rtdl_lock:
                                self._rtdl_state["events"].append(msg)
            except Exception as exc:  # noqa: BLE001
                with self._rtdl_lock:
                    self._rtdl_state["last_error"] = str(exc)
                    self._rtdl_state["events"].append(f"error: {exc}")
            finally:
                with self._rtdl_lock:
                    self._rtdl_state["active"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"mode": "rtdl", "plan_id": plan_id, "task_id": task_id, "accepted": True}

    def dispatch_cancel(self, body: dict[str, Any]) -> dict[str, Any]:
        run_id = str(body.get("run_id") or "").strip()
        plan_id = str(body.get("plan_id") or "").strip()
        out: dict[str, Any] = {}

        try:
            _, _, cancel_res = asyncio.run(
                call_mcp_capability(
                    consumer_id="web_supervisor",
                    contract_id=NAV_CANCEL_CONTRACT,
                    arguments={"run_id": run_id},
                    timeout_s=8.0,
                )
            )
            out["skill_cancel"] = cancel_res
        except Exception as exc:  # noqa: BLE001
            out["skill_cancel_error"] = str(exc)

        try:
            if ATLAS.find_capability(contract_id=ARM_CANCEL_CONTRACT, transport=Transport.MCP):
                _, _, arm_cancel_res = asyncio.run(
                    call_mcp_capability(
                        consumer_id="web_supervisor",
                        contract_id=ARM_CANCEL_CONTRACT,
                        arguments={"run_id": ""},
                        timeout_s=6.0,
                    )
                )
                out["arm_cancel"] = arm_cancel_res
        except Exception as exc:  # noqa: BLE001
            out["arm_cancel_error"] = str(exc)

        try:
            import executor_pb2
            import robonix_contracts_pb2_grpc as cgrpc

            ch, gch = _executor_grpc_call(EXECUTOR_CONTROL_CONTRACT, "web_supervisor")
            with ch, gch:
                stub = cgrpc.RobonixSystemExecutorControlPlanStub(gch)
                action = "cancel" if plan_id else "cancel_all"
                resp = stub.ControlPlan(
                    executor_pb2.ControlPlan_Request(
                        action=action,
                        plan_id=plan_id,
                        wait_ms=5000,
                    ),
                    timeout=8.0,
                )
                out["executor_control"] = {
                    "success": resp.success,
                    "completed": resp.completed,
                    "message": resp.message,
                    "error": resp.error,
                }
        except Exception as exc:  # noqa: BLE001
            out["executor_control_error"] = str(exc)

        return out

    def dispatch_driver(self, body: dict[str, Any]) -> dict[str, Any]:
        import grpc
        import lifecycle_pb2
        import robonix_contracts_pb2_grpc as cgrpc

        provider_id = str(body.get("provider_id") or "embodied_nav").strip()
        action = str(body.get("action") or "").strip().upper()
        cmd_map = {
            "INIT": lifecycle_pb2.Driver_Request.CMD_INIT,
            "ACTIVATE": lifecycle_pb2.Driver_Request.CMD_ACTIVATE,
            "DEACTIVATE": lifecycle_pb2.Driver_Request.CMD_DEACTIVATE,
        }
        if action not in cmd_map:
            raise ValueError(f"unsupported driver action {action!r}")

        ch = ATLAS.connect_capability(
            consumer_id="web_supervisor",
            provider_id=provider_id,
            contract_id="robonix/lifecycle/driver",
            transport=Transport.GRPC,
        )
        with ch:
            endpoint = ch.endpoint
            atlas_host = self.atlas_endpoint.split(":", 1)[0]
            if endpoint.startswith("127.0.0.1:") and atlas_host not in {"127.0.0.1", "localhost"}:
                endpoint = f"{atlas_host}:{endpoint.split(':', 1)[1]}"
            with grpc.insecure_channel(
                endpoint, options=[("grpc.enable_http_proxy", 0)]
            ) as gch:
                stub = cgrpc.RobonixLifecycleDriverStub(gch)
                resp = stub.Driver(
                    lifecycle_pb2.Driver_Request(command=cmd_map[action], config_json="{}"),
                    timeout=5.0,
                )
                return {
                    "ok": resp.ok,
                    "provider_id": provider_id,
                    "action": action,
                    "state": str(resp.state),
                    "error": resp.error,
                }


def make_handler(state: SupervisorWebState):
    """Create HTTP handler class bound to shared SupervisorWebState."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 32768:
                return {}
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON object expected")
            return data

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                html = (STATIC_DIR / "index_zh.html").read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if path == "/api/overview":
                self._send_json(HTTPStatus.OK, state.get_overview())
                return
            if path == "/api/completions":
                after_seq = int((query.get("after_seq") or ["0"])[0] or 0)
                limit = int((query.get("limit") or ["50"])[0] or 50)
                latest_seq, items = state.completion_feed.list_after(after_seq=after_seq, limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {"latest_seq": latest_seq, "completions": items},
                )
                return
            if path == "/api/completions/stream":
                after_seq = int((query.get("after_seq") or ["0"])[0] or 0)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    last_seq = after_seq
                    while True:
                        items = state.completion_feed.wait_after(last_seq, timeout_s=10.0)
                        if not items:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            continue
                        for item in items:
                            seq = int(item.get("seq") or 0)
                            last_seq = max(last_seq, seq)
                            ev_type = str(item.get("event_type") or "robot_a_task_completed")
                            frame = (
                                f"id: {seq}\n"
                                f"event: {ev_type}\n"
                                f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                            ).encode("utf-8")
                            self.wfile.write(frame)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            try:
                body = self._read_json()
                if path == "/api/navigate":
                    self._send_json(HTTPStatus.ACCEPTED, state.dispatch_navigate(body))
                    return
                if path == "/api/arm-lift":
                    self._send_json(HTTPStatus.ACCEPTED, state.dispatch_arm_lift(body))
                    return
                if path == "/api/completions":
                    stored, delivery = state.publish_completion(body)
                    self._send_json(
                        HTTPStatus.CREATED,
                        {"ok": True, "event": stored, "delivery": delivery},
                    )
                    return
                if path == "/api/cancel":
                    self._send_json(HTTPStatus.OK, state.dispatch_cancel(body))
                    return
                if path == "/api/driver":
                    self._send_json(HTTPStatus.OK, state.dispatch_driver(body))
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    return Handler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--atlas", default=os.environ.get("ROBONIX_ATLAS", "100.107.12.25:50051"))
    parser.add_argument("--advertise-host", default=os.environ.get("ROBONIX_ADVERTISE_HOST", ""))
    parser.add_argument(
        "--arrivals-path",
        type=Path,
        default=Path(
            os.environ.get(
                "PEER_RECEIVER_LOG_PATH",
                str(PEER_PKG / "rbnx-build" / "data" / "arrivals.jsonl"),
            )
        ),
    )
    parser.add_argument(
        "--completions-path",
        type=Path,
        default=Path(
            os.environ.get(
                "SUPERVISOR_COMPLETIONS_PATH",
                str(PEER_PKG / "rbnx-build" / "data" / "completions.jsonl"),
            )
        ),
    )
    parser.add_argument("--webhook-url", default=os.environ.get("PARTNER_WEBHOOK_URL", ""))
    parser.add_argument("--partner-atlas", default=os.environ.get("PARTNER_ROBONIX_ATLAS", ""))
    parser.add_argument("--partner-contract", default=os.environ.get("PARTNER_ROBONIX_CONTRACT", ""))
    parser.add_argument("--no-peer", action="store_true", help="Do not auto-spawn local peer_receiver.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.environ["ROBONIX_ATLAS"] = args.atlas
    advertise = args.advertise_host.strip() or _detect_tailscale_ip()

    state = SupervisorWebState(
        atlas_endpoint=args.atlas,
        advertise_host=advertise,
        arrivals_path=args.arrivals_path,
        spawn_peer=not args.no_peer,
        completions_path=args.completions_path,
        default_webhook_url=args.webhook_url,
        default_partner_atlas=args.partner_atlas,
        default_partner_contract=args.partner_contract,
    )
    state.start_peer_if_needed()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    server.daemon_threads = True

    def _shutdown_signal(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown_signal)
    print(
        f"[web-console] http://{args.host}:{args.port} | atlas={args.atlas} | "
        f"peer_advertise={advertise} | peer_managed={not args.no_peer}",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        state.stop_peer()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
