#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Laptop supervisor CLI for monitoring, dispatching, and stopping Thor Robonix skills."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import uuid
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
EXAMPLE_ROOT = SCRIPTS_DIR.parent
REPO_ROOT = EXAMPLE_ROOT.parents[1]
API_PATH = REPO_ROOT / "pylib" / "robonix-api"
NAV_PKG = EXAMPLE_ROOT / "skills" / "embodied_nav"
PEER_PROTO_GEN = EXAMPLE_ROOT / "skills" / "peer_receiver" / "rbnx-build" / "codegen" / "proto_gen"

for candidate in (SCRIPTS_DIR, API_PATH, NAV_PKG, PEER_PROTO_GEN):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from embodied_nav.peer_handoff import call_mcp_capability
from robonix_api import ATLAS, Transport
from workflow_events import build_completion_event, deliver_completion_handoff

NAV_CONTRACT = "robonix/skill/embodied_nav/navigate"
NAV_STATUS_CONTRACT = "robonix/skill/embodied_nav/navigate/status"
NAV_CANCEL_CONTRACT = "robonix/skill/embodied_nav/navigate/cancel"
ARM_CONTRACT = "robonix/skill/piper_arm/lift"
ARM_STATUS_CONTRACT = "robonix/skill/piper_arm/lift/status"
ARM_CANCEL_CONTRACT = "robonix/skill/piper_arm/lift/cancel"
PEER_CONTRACT = "robonix/skill/peer_receiver/notify_arrival"
EXECUTOR_EXECUTE_CONTRACT = "robonix/system/executor/execute"
EXECUTOR_CONTROL_CONTRACT = "robonix/system/executor/control_plan"
EXECUTOR_LIST_CONTRACT = "robonix/system/executor/list_active_plans"
TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"}


def _executor_grpc_call(contract_id: str, consumer_id: str = "supervisor"):
    import grpc

    caps = ATLAS.find_capability(contract_id=contract_id, transport=Transport.GRPC)
    if not caps:
        raise LookupError(f"No gRPC provider for {contract_id!r} in Atlas")
    ch = ATLAS.connect_capability(
        consumer_id=consumer_id,
        provider_id=caps[0].provider_id,
        contract_id=contract_id,
        transport=Transport.GRPC,
    )
    endpoint = ch.endpoint
    atlas_host = os.environ.get("ROBONIX_ATLAS", "127.0.0.1:50051").split(":", 1)[0]
    if endpoint.startswith("127.0.0.1:") and atlas_host not in {"127.0.0.1", "localhost"}:
        endpoint = f"{atlas_host}:{endpoint.split(':', 1)[1]}"
    return ch, grpc.insecure_channel(endpoint, options=[("grpc.enable_http_proxy", 0)])


def _print_providers() -> tuple[list[Any], list[Any]]:
    atlas_ep = os.environ.get("ROBONIX_ATLAS", "127.0.0.1:50051")
    print(f"[supervisor] Atlas endpoint: {atlas_ep}")
    nav_caps = ATLAS.find_capability(contract_id=NAV_CONTRACT, transport=Transport.MCP)
    arm_caps = ATLAS.find_capability(contract_id=ARM_CONTRACT, transport=Transport.MCP)
    peer_caps = ATLAS.find_capability(contract_id=PEER_CONTRACT, transport=Transport.MCP)
    exec_caps = ATLAS.find_capability(contract_id=EXECUTOR_EXECUTE_CONTRACT, transport=Transport.GRPC)

    print(f"[supervisor] embodied_nav providers ({len(nav_caps)}):")
    for c in nav_caps:
        print(f"  - {c.provider_id}: {c.contract_id} ({c.transport.name})")
    print(f"[supervisor] piper_arm providers ({len(arm_caps)}):")
    for c in arm_caps:
        print(f"  - {c.provider_id}: {c.contract_id} ({c.transport.name})")
    print(f"[supervisor] peer_receiver providers ({len(peer_caps)}):")
    for c in peer_caps:
        print(f"  - {c.provider_id}: {c.contract_id} ({c.transport.name})")
    print(f"[supervisor] executor providers ({len(exec_caps)}):")
    for c in exec_caps:
        print(f"  - {c.provider_id}: {c.contract_id} ({c.transport.name})")
    return nav_caps, peer_caps


async def cmd_status(args: argparse.Namespace) -> int:
    nav_caps, _ = _print_providers()
    if nav_caps:
        _, endpoint, st = await call_mcp_capability(
            consumer_id=args.consumer_id,
            contract_id=NAV_STATUS_CONTRACT,
            provider_id=args.nav_provider_id,
            arguments={"run_id": args.run_id},
            timeout_s=25.0,
        )
        print(f"[supervisor] latest navigate/status @ {endpoint}:")
        print(json.dumps(st, ensure_ascii=False, indent=2))
    arm_caps = ATLAS.find_capability(contract_id=ARM_STATUS_CONTRACT, transport=Transport.MCP)
    if arm_caps:
        _, endpoint, ast = await call_mcp_capability(
            consumer_id=args.consumer_id,
            contract_id=ARM_STATUS_CONTRACT,
            provider_id="",
            arguments={"run_id": ""},
            timeout_s=25.0,
        )
        print(f"[supervisor] latest piper_arm/lift/status @ {endpoint}:")
        print(json.dumps(ast, ensure_ascii=False, indent=2))
    return cmd_rtdl_list(args, quiet_missing=True)


async def cmd_cancel(args: argparse.Namespace) -> int:
    target = getattr(args, "target", "all")
    ok = True
    if target in ("all", "nav"):
        provider, endpoint, res = await call_mcp_capability(
            consumer_id=args.consumer_id,
            contract_id=NAV_CANCEL_CONTRACT,
            provider_id=args.nav_provider_id,
            arguments={"run_id": args.run_id},
            timeout_s=10.0,
        )
        print(f"[supervisor] navigate/cancel -> '{provider}' ({endpoint}):")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        ok = ok and bool(res.get("accepted"))
    if target in ("all", "arm") and ATLAS.find_capability(contract_id=ARM_CANCEL_CONTRACT, transport=Transport.MCP):
        provider, endpoint, res = await call_mcp_capability(
            consumer_id=args.consumer_id,
            contract_id=ARM_CANCEL_CONTRACT,
            provider_id="",
            arguments={"run_id": ""},
            timeout_s=10.0,
        )
        print(f"[supervisor] piper_arm/lift/cancel -> '{provider}' ({endpoint}):")
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if ok else 1


async def run_supervised(
    *,
    consumer_id: str = "supervisor",
    nav_provider_id: str = "",
    peer_contract_id: str = PEER_CONTRACT,
    peer_provider_id: str = "",
    instruction: str,
    task_id: str,
    live: bool,
    timeout_s: float,
    poll_s: float = 1.0,
    cancel_after_s: float = 0.0,
    out_status: dict[str, Any] | None = None,
) -> int:
    nav_caps, peer_caps = _print_providers()
    if not nav_caps:
        print("[supervisor] ERROR: embodied_nav is not registered in Atlas", file=sys.stderr)
        return 1
    if peer_contract_id and not peer_caps:
        print("[supervisor] ERROR: peer_receiver is not registered in Atlas", file=sys.stderr)
        return 1

    print("[supervisor] dispatching async embodied_nav/navigate ...")
    nav_provider, nav_ep, start_resp = await call_mcp_capability(
        consumer_id=consumer_id,
        contract_id=NAV_CONTRACT,
        provider_id=nav_provider_id,
        arguments={
            "task_id": task_id,
            "instruction": instruction,
            "mock_mode": not live,
            "peer_contract_id": peer_contract_id,
            "peer_provider_id": peer_provider_id,
            "timeout_s": float(timeout_s),
        },
        timeout_s=15.0,
    )
    print(f"[supervisor] start response from '{nav_provider}' ({nav_ep}):")
    print(json.dumps(start_resp, ensure_ascii=False, indent=2))
    if not start_resp.get("accepted"):
        return 1

    run_id = str(start_resp.get("run_id") or "")
    interrupted = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_sigint() -> None:
        print("\n[supervisor] SIGINT received -> sending navigate/cancel to Thor ...", file=sys.stderr)
        interrupted.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_sigint)
        except NotImplementedError:
            pass

    cancel_sent = False
    elapsed_est = 0.0
    final_status: dict[str, Any] = {}

    while True:
        if interrupted.is_set() and not cancel_sent:
            cancel_sent = True
            _, _, cancel_res = await call_mcp_capability(
                consumer_id=consumer_id,
                contract_id=NAV_CANCEL_CONTRACT,
                provider_id=nav_provider_id,
                arguments={"run_id": run_id},
                timeout_s=10.0,
            )
            print("[supervisor] cancel result:", json.dumps(cancel_res, ensure_ascii=False))

        if cancel_after_s > 0 and elapsed_est >= cancel_after_s and not cancel_sent:
            cancel_sent = True
            print(f"[supervisor] --cancel-after-s {cancel_after_s}s reached -> sending navigate/cancel ...")
            _, _, cancel_res = await call_mcp_capability(
                consumer_id=consumer_id,
                contract_id=NAV_CANCEL_CONTRACT,
                provider_id=nav_provider_id,
                arguments={"run_id": run_id},
                timeout_s=10.0,
            )
            print("[supervisor] cancel result:", json.dumps(cancel_res, ensure_ascii=False))

        _, _, st = await call_mcp_capability(
            consumer_id=consumer_id,
            contract_id=NAV_STATUS_CONTRACT,
            provider_id=nav_provider_id,
            arguments={"run_id": run_id},
            timeout_s=25.0,
        )
        final_status = st
        state = str(st.get("state") or "")
        print(
            f"[progress] run={run_id} state={state} t={st.get('elapsed_s', 0.0):.1f}s "
            f"pose=({st.get('pose_x', 0.0):.3f}, {st.get('pose_y', 0.0):.3f}, "
            f"yaw={st.get('pose_yaw', 0.0):.3f}) travel={st.get('travel_m', 0.0):.2f}m "
            f"v={st.get('speed_mps', 0.0):.2f}m/s obs={st.get('front_obstacle_x_m', -1.0):.2f}m | "
            f"{st.get('detail', '')}"
        )

        if state in TERMINAL_STATES:
            break
        await asyncio.sleep(poll_s)
        elapsed_est += poll_s

    print("[supervisor] final status payload:")
    print(json.dumps(final_status, ensure_ascii=False, indent=2))
    if out_status is not None:
        out_status.update(final_status)

    state = str(final_status.get("state") or "")
    if cancel_after_s > 0:
        return 0 if state == "CANCELED" else 1
    if state != "SUCCEEDED":
        return 1
    if peer_contract_id and not final_status.get("peer_notified"):
        print("[supervisor] FAILED: peer_notified is false", file=sys.stderr)
        return 1
    return 0


async def run_arm_lift(
    *,
    consumer_id: str = "supervisor",
    can_interface: str = "",
    joint_index: int = 2,
    lift_delta_deg: float = 12.0,
    speed_pct: int = 15,
    hold_s: float = 1.0,
    task_id: str = "arm-lift-001",
    live: bool = False,
    timeout_s: float = 30.0,
    poll_s: float = 0.4,
    out_status: dict[str, Any] | None = None,
) -> int:
    arm_caps = ATLAS.find_capability(contract_id=ARM_CONTRACT, transport=Transport.MCP)
    if not arm_caps:
        print("[supervisor] ERROR: piper_arm is not registered in Atlas", file=sys.stderr)
        return 1
    print("[supervisor] dispatching Task 2: piper_arm/lift ...")
    arm_provider, arm_ep, start_resp = await call_mcp_capability(
        consumer_id=consumer_id,
        contract_id=ARM_CONTRACT,
        provider_id="",
        arguments={
            "task_id": task_id,
            "can_interface": can_interface,
            "joint_index": int(joint_index),
            "lift_delta_deg": float(lift_delta_deg),
            "speed_pct": int(speed_pct),
            "hold_s": float(hold_s),
            "mock_mode": not live,
            "timeout_s": float(timeout_s),
        },
        timeout_s=15.0,
    )
    print(f"[supervisor] arm start response from '{arm_provider}' ({arm_ep}):")
    print(json.dumps(start_resp, ensure_ascii=False, indent=2))
    if not start_resp.get("accepted"):
        return 1

    run_id = str(start_resp.get("run_id") or "")
    interrupted = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_sigint() -> None:
        print("\n[supervisor] SIGINT received -> cancelling piper_arm/lift ...", file=sys.stderr)
        interrupted.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_sigint)
        except NotImplementedError:
            pass

    cancel_sent = False
    final_status: dict[str, Any] = {}
    while True:
        if interrupted.is_set() and not cancel_sent:
            cancel_sent = True
            _, _, cancel_res = await call_mcp_capability(
                consumer_id=consumer_id,
                contract_id=ARM_CANCEL_CONTRACT,
                provider_id="",
                arguments={"run_id": run_id},
                timeout_s=10.0,
            )
            print("[supervisor] arm cancel result:", json.dumps(cancel_res, ensure_ascii=False))

        _, _, st = await call_mcp_capability(
            consumer_id=consumer_id,
            contract_id=ARM_STATUS_CONTRACT,
            provider_id="",
            arguments={"run_id": run_id},
            timeout_s=25.0,
        )
        final_status = st
        state = str(st.get("state") or "")
        print(
            f"[arm-progress] run={run_id} state={state} can={st.get('can_interface', '')} "
            f"joints={st.get('current_joints_deg_json', '[]')} t={st.get('elapsed_s', 0.0):.1f}s | "
            f"{st.get('detail', '')}"
        )
        if state in TERMINAL_STATES:
            break
        await asyncio.sleep(poll_s)

    print("[supervisor] arm final status:")
    print(json.dumps(final_status, ensure_ascii=False, indent=2))
    if out_status is not None:
        out_status.update(final_status)
    return 0 if str(final_status.get("state") or "") == "SUCCEEDED" else 1


def _emit_workflow_handoff(
    args: argparse.Namespace,
    *,
    nav_status: dict[str, Any],
    arm_status: dict[str, Any],
    status: str,
) -> None:
    event = build_completion_event(
        task_id=args.task_id,
        instruction=args.instruction,
        nav_status=nav_status,
        arm_status=arm_status,
        status=status,
        mock_mode=not args.live,
    )
    report = deliver_completion_handoff(
        event,
        publish_url=getattr(args, "publish_url", ""),
        webhook_url=getattr(args, "webhook_url", ""),
        partner_atlas=getattr(args, "partner_atlas", ""),
        partner_contract=getattr(args, "partner_contract", ""),
        partner_provider_id=getattr(args, "partner_provider_id", ""),
    )
    print("[supervisor] workflow completion event & handoff:")
    print(json.dumps({"event": event, "delivery": report}, ensure_ascii=False, indent=2))


async def run_nav_and_lift(args: argparse.Namespace) -> int:
    print("[supervisor] === Stage 1/2: Embodied Navigation (embodied_nav) ===")
    nav_final: dict[str, Any] = {}
    nav_rc = await run_supervised(
        consumer_id=args.consumer_id,
        nav_provider_id=args.nav_provider_id,
        peer_contract_id=args.peer_contract,
        peer_provider_id=args.peer_provider_id,
        instruction=args.instruction,
        task_id=args.task_id,
        live=args.live,
        timeout_s=args.timeout_s,
        poll_s=args.poll_s,
        cancel_after_s=0.0,
        out_status=nav_final,
    )
    if nav_rc != 0:
        print("[supervisor] Stage 1 navigation did not succeed; aborting Stage 2 arm lift.", file=sys.stderr)
        _emit_workflow_handoff(
            args,
            nav_status=nav_final,
            arm_status={},
            status=str(nav_final.get("state") or "FAILED"),
        )
        return nav_rc

    print("[supervisor] === Stage 2/2: PiPER Follower Arm Lift (piper_arm) ===")
    arm_final: dict[str, Any] = {}
    arm_rc = await run_arm_lift(
        consumer_id=args.consumer_id,
        can_interface=args.arm_can,
        joint_index=args.arm_joint,
        lift_delta_deg=args.arm_delta_deg,
        speed_pct=args.arm_speed_pct,
        hold_s=args.arm_hold_s,
        task_id=f"{args.task_id}-arm",
        live=args.arm_live if args.arm_live else args.live,
        timeout_s=args.arm_timeout_s,
        poll_s=0.4,
        out_status=arm_final,
    )
    _emit_workflow_handoff(
        args,
        nav_status=nav_final,
        arm_status=arm_final,
        status="SUCCEEDED" if arm_rc == 0 else str(arm_final.get("state") or "FAILED"),
    )
    return arm_rc


def cmd_rtdl_list(_args: argparse.Namespace, *, quiet_missing: bool = False) -> int:
    import executor_pb2
    import robonix_contracts_pb2_grpc as cgrpc

    try:
        ch, gch = _executor_grpc_call(EXECUTOR_LIST_CONTRACT)
    except Exception as exc:  # noqa: BLE001
        if not quiet_missing:
            print(f"[supervisor] executor unavailable: {exc}", file=sys.stderr)
        return 0 if quiet_missing else 1
    with ch, gch:
        stub = cgrpc.RobonixSystemExecutorListActivePlansStub(gch)
        resp = stub.ListActivePlans(executor_pb2.ListActivePlans_Request(), timeout=5.0)
        print("[supervisor] executor active plans:")
        print(resp.plans_json)
    return 0


def cmd_rtdl_cancel(args: argparse.Namespace) -> int:
    import executor_pb2
    import robonix_contracts_pb2_grpc as cgrpc

    action = "cancel_all" if not args.plan_id else "cancel"
    ch, gch = _executor_grpc_call(EXECUTOR_CONTROL_CONTRACT, args.consumer_id)
    with ch, gch:
        stub = cgrpc.RobonixSystemExecutorControlPlanStub(gch)
        resp = stub.ControlPlan(
            executor_pb2.ControlPlan_Request(
                action=action,
                plan_id=args.plan_id,
                wait_ms=args.wait_ms,
            ),
            timeout=10.0,
        )
        print(
            f"[supervisor] ControlPlan({action}, plan_id={args.plan_id!r}): "
            f"success={resp.success} completed={resp.completed} msg={resp.message!r} err={resp.error!r}"
        )
        return 0 if resp.success else 1


def cmd_rtdl_run(args: argparse.Namespace) -> int:
    import executor_pb2
    import pilot_pb2
    import robonix_contracts_pb2_grpc as cgrpc

    plan_id = f"plan-{uuid.uuid4().hex[:8]}"
    nav_args = {
        "task_id": args.task_id,
        "instruction": args.instruction,
        "mock_mode": not args.live,
        "peer_contract_id": args.peer_contract,
        "peer_provider_id": args.peer_provider_id,
        "timeout_s": float(args.timeout_s),
    }
    nodes = [
        pilot_pb2.RtdlNode(
            node_kind=0,
            children=[1, 2] if getattr(args, "with_arm_lift", False) else [1],
            op_id="seq_0",
            description="Run Thor embodied_nav then optional piper_arm lift",
        ),
        pilot_pb2.RtdlNode(
            node_kind=2,
            op_id="op_nav_1",
            description=args.instruction,
            call=pilot_pb2.CapabilityCall(
                call_id=f"call-{uuid.uuid4().hex[:8]}",
                provider_id=args.nav_provider_id or "embodied_nav",
                contract_id=NAV_CONTRACT,
                args_json=json.dumps(nav_args, ensure_ascii=False),
            ),
        ),
    ]
    if getattr(args, "with_arm_lift", False):
        arm_args = {
            "task_id": f"{args.task_id}-arm",
            "can_interface": args.arm_can,
            "joint_index": int(args.arm_joint),
            "lift_delta_deg": float(args.arm_delta_deg),
            "speed_pct": int(args.arm_speed_pct),
            "hold_s": float(args.arm_hold_s),
            "mock_mode": not (args.arm_live if args.arm_live else args.live),
            "timeout_s": float(args.arm_timeout_s),
        }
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
        session_id="supervisor",
        round=1,
        root_index=0,
        nodes=nodes,
    )

    ch, gch = _executor_grpc_call(EXECUTOR_EXECUTE_CONTRACT, args.consumer_id)
    with ch, gch:
        stub = cgrpc.RobonixSystemExecutorExecuteStub(gch)
        print(f"[supervisor] submitting RTDL plan {plan_id} to Thor executor ...")
        stream = stub.Execute(plan)
        try:
            for ev in stream:
                if ev.HasField("plan_started"):
                    print(f"[rtdl] plan_started: {ev.plan_started.plan_id}")
                elif ev.HasField("node_state"):
                    ns = ev.node_state
                    leaf_out = ns.leaf_result.output if ns.HasField("leaf_result") else ""
                    leaf_err = ns.leaf_result.error if ns.HasField("leaf_result") else ""
                    print(
                        f"[rtdl] node_state: op={ns.op_id} kind={ns.node_kind} "
                        f"state={ns.state} detail={ns.operator_detail!r} "
                        f"output={leaf_out[:180]!r} err={leaf_err!r}"
                    )
                elif ev.HasField("plan_complete"):
                    pc = ev.plan_complete
                    print(f"[rtdl] plan_complete: plan={pc.plan_id} any_failed={pc.any_failed}")
                    if getattr(args, "with_arm_lift", False) or getattr(args, "webhook_url", "") or getattr(args, "partner_atlas", ""):
                        nav_st: dict[str, Any] = {}
                        arm_st: dict[str, Any] = {}
                        try:
                            _, _, nav_st = asyncio.run(
                                call_mcp_capability(
                                    consumer_id=args.consumer_id,
                                    contract_id=NAV_STATUS_CONTRACT,
                                    provider_id=args.nav_provider_id,
                                    arguments={"run_id": ""},
                                    timeout_s=8.0,
                                )
                            )
                            if getattr(args, "with_arm_lift", False):
                                _, _, arm_st = asyncio.run(
                                    call_mcp_capability(
                                        consumer_id=args.consumer_id,
                                        contract_id=ARM_STATUS_CONTRACT,
                                        arguments={"run_id": ""},
                                        timeout_s=8.0,
                                    )
                                )
                        except Exception:  # noqa: BLE001
                            pass
                        _emit_workflow_handoff(
                            args,
                            nav_status=nav_st,
                            arm_status=arm_st,
                            status="SUCCEEDED" if not pc.any_failed else "FAILED",
                        )
                    return 0 if not pc.any_failed else 1
        except KeyboardInterrupt:
            print(f"\n[supervisor] cancelling RTDL plan {plan_id} via ControlPlan ...")
            stream.cancel()
            c_args = argparse.Namespace(consumer_id=args.consumer_id, plan_id=plan_id, wait_ms=5000)
            cmd_rtdl_cancel(c_args)
            return 130
    return 0


def _add_handoff_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--publish-url",
        default=os.environ.get("SUPERVISOR_PUBLISH_URL", "http://127.0.0.1:8099/api/completions"),
        help="Optional local Web Supervisor completions endpoint (non-fatal if stopped).",
    )
    p.add_argument(
        "--webhook-url",
        default=os.environ.get("PARTNER_WEBHOOK_URL", ""),
        help="Optional Station B Windows HTTP webhook endpoint to POST completion JSON.",
    )
    p.add_argument(
        "--partner-atlas",
        default=os.environ.get("PARTNER_ROBONIX_ATLAS", ""),
        help="Optional separate Robonix Atlas endpoint on partner device (e.g. <win-ip>:50051).",
    )
    p.add_argument(
        "--partner-contract",
        default=os.environ.get("PARTNER_ROBONIX_CONTRACT", ""),
        help="Optional partner Robonix MCP contract ID to notify on workflow completion.",
    )
    p.add_argument(
        "--partner-provider-id",
        default=os.environ.get("PARTNER_ROBONIX_PROVIDER", ""),
        help="Optional partner Robonix provider ID.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-id", default="supervisor")
    parser.add_argument("--nav-provider-id", default="")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Inspect Atlas providers, navigate/status, and Executor plans.")
    p_status.add_argument("--run-id", default="")

    p_run = sub.add_parser("run", help="Start async navigate and stream live progress from Thor.")
    p_run.add_argument("--instruction", default="cross-machine embodied navigation verification")
    p_run.add_argument("--task-id", default="sup-run-001")
    p_run.add_argument("--live", action="store_true")
    p_run.add_argument("--timeout-s", type=float, default=180.0)
    p_run.add_argument("--poll-s", type=float, default=1.0)
    p_run.add_argument("--peer-contract", default=PEER_CONTRACT)
    p_run.add_argument("--peer-provider-id", default="")
    p_run.add_argument("--cancel-after-s", type=float, default=0.0)

    p_cancel = sub.add_parser("cancel", help="Immediately stop active Thor skill(s).")
    p_cancel.add_argument("--run-id", default="")
    p_cancel.add_argument("--target", choices=["all", "nav", "arm"], default="all")

    p_arm = sub.add_parser("arm-lift", help="Run Task 2 (piper_arm/lift) independently.")
    p_arm.add_argument("--task-id", default="sup-arm-001")
    p_arm.add_argument("--can", default="")
    p_arm.add_argument("--joint", type=int, default=2)
    p_arm.add_argument("--delta-deg", type=float, default=12.0)
    p_arm.add_argument("--speed-pct", type=int, default=15)
    p_arm.add_argument("--hold-s", type=float, default=1.0)
    p_arm.add_argument("--timeout-s", type=float, default=30.0)
    p_arm.add_argument("--live", action="store_true")

    p_seq = sub.add_parser("nav-and-lift", help="Run Task 1 (embodied_nav) then Task 2 (piper_arm/lift).")
    p_seq.add_argument("--instruction", default="走到正前方的四组机械臂工作台前，在距离机械臂约一米的空地上停下")
    p_seq.add_argument("--task-id", default="sup-seq-001")
    p_seq.add_argument("--live", action="store_true")
    p_seq.add_argument("--arm-live", action="store_true")
    p_seq.add_argument("--timeout-s", type=float, default=180.0)
    p_seq.add_argument("--poll-s", type=float, default=1.0)
    p_seq.add_argument("--peer-contract", default=PEER_CONTRACT)
    p_seq.add_argument("--peer-provider-id", default="")
    p_seq.add_argument("--arm-can", default="")
    p_seq.add_argument("--arm-joint", type=int, default=2)
    p_seq.add_argument("--arm-delta-deg", type=float, default=12.0)
    p_seq.add_argument("--arm-speed-pct", type=int, default=15)
    p_seq.add_argument("--arm-hold-s", type=float, default=1.0)
    p_seq.add_argument("--arm-timeout-s", type=float, default=30.0)
    _add_handoff_args(p_seq)

    p_rtdl_run = sub.add_parser("rtdl-run", help="Submit an RTDL Plan to Thor robonix-executor.")
    p_rtdl_run.add_argument("--instruction", default="cross-machine embodied navigation verification")
    p_rtdl_run.add_argument("--task-id", default="rtdl-run-001")
    p_rtdl_run.add_argument("--live", action="store_true")
    p_rtdl_run.add_argument("--timeout-s", type=float, default=180.0)
    p_rtdl_run.add_argument("--peer-contract", default=PEER_CONTRACT)
    p_rtdl_run.add_argument("--peer-provider-id", default="")
    p_rtdl_run.add_argument("--with-arm-lift", action="store_true")
    p_rtdl_run.add_argument("--arm-live", action="store_true")
    p_rtdl_run.add_argument("--arm-can", default="")
    p_rtdl_run.add_argument("--arm-joint", type=int, default=2)
    p_rtdl_run.add_argument("--arm-delta-deg", type=float, default=12.0)
    p_rtdl_run.add_argument("--arm-speed-pct", type=int, default=15)
    p_rtdl_run.add_argument("--arm-hold-s", type=float, default=1.0)
    p_rtdl_run.add_argument("--arm-timeout-s", type=float, default=30.0)
    _add_handoff_args(p_rtdl_run)

    p_rtdl_cancel = sub.add_parser("rtdl-cancel", help="Cancel a running Executor RTDL plan.")
    p_rtdl_cancel.add_argument("--plan-id", default="")
    p_rtdl_cancel.add_argument("--wait-ms", type=int, default=5000)

    sub.add_parser("rtdl-list", help="List active plans in Thor robonix-executor.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.cmd == "status":
        return asyncio.run(cmd_status(args))
    if args.cmd == "run":
        return asyncio.run(
            run_supervised(
                consumer_id=args.consumer_id,
                nav_provider_id=args.nav_provider_id,
                peer_contract_id=args.peer_contract,
                peer_provider_id=args.peer_provider_id,
                instruction=args.instruction,
                task_id=args.task_id,
                live=args.live,
                timeout_s=args.timeout_s,
                poll_s=args.poll_s,
                cancel_after_s=args.cancel_after_s,
            )
        )
    if args.cmd == "cancel":
        return asyncio.run(cmd_cancel(args))
    if args.cmd == "arm-lift":
        return asyncio.run(
            run_arm_lift(
                consumer_id=args.consumer_id,
                can_interface=args.can,
                joint_index=args.joint,
                lift_delta_deg=args.delta_deg,
                speed_pct=args.speed_pct,
                hold_s=args.hold_s,
                task_id=args.task_id,
                live=args.live,
                timeout_s=args.timeout_s,
            )
        )
    if args.cmd == "nav-and-lift":
        return asyncio.run(run_nav_and_lift(args))
    if args.cmd == "rtdl-run":
        return cmd_rtdl_run(args)
    if args.cmd == "rtdl-cancel":
        return cmd_rtdl_cancel(args)
    if args.cmd == "rtdl-list":
        return cmd_rtdl_list(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
