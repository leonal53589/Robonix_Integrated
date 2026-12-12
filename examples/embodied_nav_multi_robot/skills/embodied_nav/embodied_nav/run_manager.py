# SPDX-License-Identifier: MulanPSL-2.0
"""Asynchronous navigation run manager supporting live progress polling and cancellation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .peer_handoff import notify_peer_arrival
from .thor_console import (
    ACTIVE_PHASES,
    TERMINAL_PHASES,
    ThorConsoleClient,
    extract_telemetry_metrics,
    step_distance_m,
    summarize_status,
)

log = logging.getLogger("embodied_nav.run_manager")

TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"}


@dataclass
class RunRecord:
    """Mutable state for one navigation invocation."""

    run_id: str
    task_id: str
    instruction: str
    mock_mode: bool
    peer_contract_id: str
    peer_provider_id: str
    timeout_s: float
    started_monotonic: float
    state: str = "RUNNING"
    stop_reason: str = ""
    travel_m: float = 0.0
    pose_x: float = 0.0
    pose_y: float = 0.0
    pose_yaw: float = 0.0
    speed_mps: float = 0.0
    front_obstacle_x_m: float = -1.0
    elapsed_s: float = 0.0
    peer_notified: bool = False
    peer_endpoint: str = ""
    peer_ack_json: str = ""
    thor_status_summary: dict[str, Any] = field(default_factory=dict)
    detail: str = ""
    cancel_requested: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    _last_odom_xy: tuple[float, float] | None = None


@dataclass
class StartRunResult:
    """Response payload for robonix/skill/embodied_nav/navigate."""

    accepted: bool
    run_id: str
    task_id: str
    state: str
    detail: str


@dataclass
class StatusRunResult:
    """Response payload for robonix/skill/embodied_nav/navigate/status."""

    known: bool
    run_id: str
    task_id: str
    state: str
    stop_reason: str
    travel_m: float
    pose_x: float
    pose_y: float
    pose_yaw: float
    speed_mps: float
    front_obstacle_x_m: float
    elapsed_s: float
    peer_notified: bool
    peer_endpoint: str
    peer_ack_json: str
    thor_status_json: str
    detail: str


@dataclass
class CancelRunResult:
    """Response payload for robonix/skill/embodied_nav/navigate/cancel."""

    accepted: bool
    run_id: str
    state: str
    detail: str


class NavigationRunManager:
    """Coordinates async LightNav executions, status snapshots, cancellation, and peer handoff."""

    def __init__(
        self,
        *,
        provider_id: str,
        console: ThorConsoleClient,
        default_peer_contract_id: str = "",
        default_peer_provider_id: str = "",
        default_timeout_s: float = 180.0,
        mock_duration_s: float = 1.5,
        max_history: int = 32,
        notifier: Callable[..., Awaitable[tuple[str, str, dict[str, Any]]]] = notify_peer_arrival,
    ) -> None:
        self.provider_id = provider_id
        self.console = console
        self.default_peer_contract_id = default_peer_contract_id
        self.default_peer_provider_id = default_peer_provider_id
        self.default_timeout_s = default_timeout_s
        self.mock_duration_s = mock_duration_s
        self.max_history = max_history
        self.notifier = notifier

        self._lock = asyncio.Lock()
        self._runs: dict[str, RunRecord] = {}
        self._run_order: list[str] = []
        self._active_run_id: str | None = None
        self._latest_run_id: str = ""

    def _resolve_peer_contract(self, requested: str) -> str:
        val = requested.strip()
        if val.lower() in {"none", "off", "false", "disabled"}:
            return ""
        return val or self.default_peer_contract_id

    def _register_run(self, run: RunRecord) -> None:
        self._runs[run.run_id] = run
        self._run_order.append(run.run_id)
        self._active_run_id = run.run_id
        self._latest_run_id = run.run_id
        while len(self._run_order) > self.max_history:
            oldest = self._run_order.pop(0)
            if oldest != self._active_run_id and oldest != self._latest_run_id:
                self._runs.pop(oldest, None)

    def _clear_active(self, run_id: str) -> None:
        if self._active_run_id == run_id:
            self._active_run_id = None

    async def start_run(
        self,
        *,
        task_id: str,
        instruction: str,
        mock_mode: bool,
        peer_contract_id: str = "",
        peer_provider_id: str = "",
        timeout_s: float = 0.0,
    ) -> StartRunResult:
        """Validate readiness, start LightNav (or mock run), and return run_id immediately."""
        eff_task_id = task_id.strip() or f"nav-{uuid.uuid4().hex[:10]}"
        eff_timeout = timeout_s if timeout_s > 0 else self.default_timeout_s
        clean_instruction = instruction.strip()
        if not clean_instruction:
            return StartRunResult(
                accepted=False,
                run_id="",
                task_id=eff_task_id,
                state="FAILED",
                detail="instruction must not be empty",
            )

        async with self._lock:
            if self._active_run_id is not None:
                active = self._runs.get(self._active_run_id)
                if active is not None and active.state not in TERMINAL_STATES:
                    return StartRunResult(
                        accepted=False,
                        run_id=active.run_id,
                        task_id=eff_task_id,
                        state="FAILED",
                        detail=f"another navigation run is already active: {active.run_id}",
                    )

            eff_peer_contract = self._resolve_peer_contract(peer_contract_id)
            eff_peer_provider = peer_provider_id.strip() or self.default_peer_provider_id
            run_id = f"run-{uuid.uuid4().hex[:10]}"

            if mock_mode:
                run = await self._init_mock_run(
                    run_id=run_id,
                    task_id=eff_task_id,
                    instruction=clean_instruction,
                    peer_contract_id=eff_peer_contract,
                    peer_provider_id=eff_peer_provider,
                    timeout_s=eff_timeout,
                )
                self._register_run(run)
                run.task = asyncio.create_task(self._monitor_mock_run(run))
                return StartRunResult(
                    accepted=True,
                    run_id=run.run_id,
                    task_id=run.task_id,
                    state=run.state,
                    detail=run.detail,
                )

            try:
                accepted_resp = await self.console.dispatch_live_instruction(clean_instruction)
            except Exception as exc:  # noqa: BLE001
                return StartRunResult(
                    accepted=False,
                    run_id="",
                    task_id=eff_task_id,
                    state="FAILED",
                    detail=str(exc),
                )

            initial_status = accepted_resp.get("status") or {}
            metrics = extract_telemetry_metrics(initial_status, live=True)
            run = RunRecord(
                run_id=run_id,
                task_id=eff_task_id,
                instruction=clean_instruction,
                mock_mode=False,
                peer_contract_id=eff_peer_contract,
                peer_provider_id=eff_peer_provider,
                timeout_s=eff_timeout,
                started_monotonic=time.monotonic(),
                state="RUNNING",
                pose_x=metrics.pose_x,
                pose_y=metrics.pose_y,
                pose_yaw=metrics.pose_yaw,
                speed_mps=metrics.speed_mps,
                front_obstacle_x_m=metrics.front_obstacle_x_m,
                thor_status_summary=summarize_status(initial_status),
                detail=f"Live LightNav instruction dispatched (task={initial_status.get('task')})",
                _last_odom_xy=(metrics.pose_x, metrics.pose_y),
            )
            self._register_run(run)
            run.task = asyncio.create_task(self._monitor_live_run(run))
            return StartRunResult(
                accepted=True,
                run_id=run.run_id,
                task_id=run.task_id,
                state=run.state,
                detail=run.detail,
            )

    async def _init_mock_run(
        self,
        *,
        run_id: str,
        task_id: str,
        instruction: str,
        peer_contract_id: str,
        peer_provider_id: str,
        timeout_s: float,
    ) -> RunRecord:
        pose_x, pose_y, pose_yaw = 0.0, 0.0, 0.0
        front_obs = -1.0
        summary: dict[str, Any]
        try:
            raw = await self.console.get_status()
            summary = summarize_status(raw)
            metrics = extract_telemetry_metrics(raw, live=False)
            pose_x, pose_y, pose_yaw = metrics.pose_x, metrics.pose_y, metrics.pose_yaw
            front_obs = metrics.front_obstacle_x_m
            detail = (
                f"Mock navigation started cleanly (Thor phase={raw.get('phase')}, "
                f"no hardware motion)"
            )
        except Exception as exc:  # noqa: BLE001
            summary = {"console_reachable": False, "error": str(exc)}
            detail = f"Mock navigation started without Thor console ({exc})"

        return RunRecord(
            run_id=run_id,
            task_id=task_id,
            instruction=instruction,
            mock_mode=True,
            peer_contract_id=peer_contract_id,
            peer_provider_id=peer_provider_id,
            timeout_s=timeout_s,
            started_monotonic=time.monotonic(),
            state="RUNNING",
            pose_x=pose_x,
            pose_y=pose_y,
            pose_yaw=pose_yaw,
            front_obstacle_x_m=front_obs,
            thor_status_summary=summary,
            detail=detail,
            _last_odom_xy=(pose_x, pose_y),
        )

    async def _monitor_mock_run(self, run: RunRecord) -> None:
        try:
            steps = 4
            step_dt = max(0.01, self.mock_duration_s / steps)
            for idx in range(steps):
                if run.cancel_requested:
                    self._finish_canceled(run, "Mock navigation canceled by caller")
                    return
                try:
                    await asyncio.wait_for(run.cancel_event.wait(), timeout=step_dt)
                except asyncio.TimeoutError:
                    pass
                if run.cancel_requested:
                    self._finish_canceled(run, "Mock navigation canceled by caller")
                    return
                run.elapsed_s = time.monotonic() - run.started_monotonic
                run.travel_m = round(0.25 * (idx + 1), 3)
                run.speed_mps = 0.25
                run.detail = f"Mock navigation running step {idx + 1}/{steps}"

            run.speed_mps = 0.0
            run.stop_reason = "mock_arrived"
            run.elapsed_s = time.monotonic() - run.started_monotonic
            await self._maybe_notify_peer(run, "MOCK_ARRIVED", "Mock navigation completed cleanly")
        finally:
            self._clear_active(run.run_id)

    async def _monitor_live_run(self, run: RunRecord) -> None:
        try:
            deadline = run.started_monotonic + run.timeout_s
            while time.monotonic() < deadline:
                if run.cancel_requested:
                    await self._await_live_cancel_settlement(run)
                    return

                try:
                    await asyncio.wait_for(
                        run.cancel_event.wait(), timeout=self.console.poll_interval_s
                    )
                    if run.cancel_requested:
                        await self._await_live_cancel_settlement(run)
                        return
                except asyncio.TimeoutError:
                    pass

                try:
                    status_data = await self.console.get_status()
                except Exception as exc:  # noqa: BLE001
                    run.elapsed_s = time.monotonic() - run.started_monotonic
                    run.detail = f"Transient error polling Thor status: {exc}"
                    continue

                run.elapsed_s = time.monotonic() - run.started_monotonic
                run.thor_status_summary = summarize_status(status_data)
                cur_phase = str(status_data.get("phase") or "")
                is_live = cur_phase in ACTIVE_PHASES
                metrics = extract_telemetry_metrics(status_data, live=is_live)

                run.pose_x = metrics.pose_x
                run.pose_y = metrics.pose_y
                run.pose_yaw = metrics.pose_yaw
                run.speed_mps = metrics.speed_mps
                run.front_obstacle_x_m = metrics.front_obstacle_x_m

                if is_live:
                    if run._last_odom_xy is not None:
                        run.travel_m += step_distance_m(
                            run._last_odom_xy[0],
                            run._last_odom_xy[1],
                            metrics.pose_x,
                            metrics.pose_y,
                        )
                    run._last_odom_xy = (metrics.pose_x, metrics.pose_y)
                    run.detail = (
                        f"Thor phase={cur_phase}, travel={run.travel_m:.2f}m, "
                        f"speed={run.speed_mps:.2f}m/s"
                    )
                    continue

                if cur_phase in TERMINAL_PHASES:
                    result = status_data.get("result") or {}
                    if metrics.travel_m > 0:
                        run.travel_m = metrics.travel_m
                    run.speed_mps = 0.0
                    run.stop_reason = str(
                        result.get("stop_reason") or status_data.get("error") or cur_phase
                    )
                    if run.cancel_requested or run.stop_reason == "external_cancel":
                        self._finish_canceled(
                            run,
                            f"Thor LightNav stopped (phase={cur_phase}, stop_reason={run.stop_reason})",
                        )
                        return
                    if cur_phase == "READY":
                        await self._maybe_notify_peer(
                            run,
                            "ARRIVED",
                            f"Thor LightNav finished with stop_reason={run.stop_reason}, "
                            f"travel_m={run.travel_m:.3f}",
                        )
                        return
                    run.state = "FAILED"
                    run.detail = (
                        f"Thor LightNav ended unsuccessfully (phase={cur_phase}, "
                        f"stop_reason={run.stop_reason})"
                    )
                    return

            # Deadline exceeded: proactively stop Thor chassis and mark TIMEOUT.
            try:
                await self.console.send_stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("[%s] failed to send stop on timeout: %s", run.run_id, exc)
            run.speed_mps = 0.0
            run.elapsed_s = time.monotonic() - run.started_monotonic
            run.stop_reason = "timeout"
            run.state = "TIMEOUT"
            run.detail = f"Timed out after {run.timeout_s:.1f}s; sent /api/stop to Thor"
        finally:
            self._clear_active(run.run_id)

    async def _await_live_cancel_settlement(self, run: RunRecord) -> None:
        """Poll briefly after /api/stop so final pose and summary reflect chassis standstill."""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                status_data = await self.console.get_status()
                run.thor_status_summary = summarize_status(status_data)
                cur_phase = str(status_data.get("phase") or "")
                metrics = extract_telemetry_metrics(
                    status_data, live=(cur_phase in ACTIVE_PHASES)
                )
                run.pose_x = metrics.pose_x
                run.pose_y = metrics.pose_y
                run.pose_yaw = metrics.pose_yaw
                run.front_obstacle_x_m = metrics.front_obstacle_x_m
                if cur_phase in TERMINAL_PHASES:
                    if metrics.travel_m > 0:
                        run.travel_m = metrics.travel_m
                    break
            except Exception:  # noqa: BLE001
                break
            await asyncio.sleep(0.25)
        run.speed_mps = 0.0
        self._finish_canceled(
            run, f"Navigation canceled via /api/stop at travel={run.travel_m:.2f}m"
        )

    def _finish_canceled(self, run: RunRecord, detail: str) -> None:
        run.elapsed_s = time.monotonic() - run.started_monotonic
        run.speed_mps = 0.0
        run.stop_reason = run.stop_reason or "external_cancel"
        run.state = "CANCELED"
        run.detail = detail

    async def _maybe_notify_peer(
        self, run: RunRecord, source_status: str, base_detail: str
    ) -> None:
        if not run.peer_contract_id:
            run.state = "SUCCEEDED"
            run.detail = base_detail
            return

        handoff_payload = {
            "run_id": run.run_id,
            "source_status": source_status,
            "stop_reason": run.stop_reason,
            "travel_m": run.travel_m,
            "thor_status": run.thor_status_summary,
        }
        try:
            resolved_provider, endpoint, ack = await self.notifier(
                consumer_id=self.provider_id,
                contract_id=run.peer_contract_id,
                provider_id=run.peer_provider_id,
                source_robot_id=self.provider_id,
                task_id=run.task_id,
                instruction=run.instruction,
                mock_mode=run.mock_mode,
                pose_x=run.pose_x,
                pose_y=run.pose_y,
                pose_yaw=run.pose_yaw,
                payload=handoff_payload,
            )
            acknowledged = bool(ack.get("acknowledged", False))
            run.peer_endpoint = endpoint
            run.peer_notified = acknowledged
            run.peer_ack_json = json.dumps(ack, ensure_ascii=False)
            if acknowledged:
                run.state = "SUCCEEDED"
                run.detail = (
                    f"{base_detail}; peer '{resolved_provider}' at {endpoint} acknowledged=True"
                )
            else:
                run.state = "FAILED"
                run.detail = (
                    f"{base_detail}; peer '{resolved_provider}' returned acknowledged=False"
                )
        except Exception as exc:  # noqa: BLE001
            run.state = "FAILED"
            run.peer_notified = False
            run.detail = f"{base_detail}; peer handoff failed: {exc}"

    def get_status(self, run_id: str = "") -> StatusRunResult:
        """Return a snapshot of the requested (or latest) run."""
        target_id = run_id.strip() or self._active_run_id or self._latest_run_id
        run = self._runs.get(target_id)
        if run is None:
            return StatusRunResult(
                known=False,
                run_id=target_id,
                task_id="",
                state="FAILED",
                stop_reason="",
                travel_m=0.0,
                pose_x=0.0,
                pose_y=0.0,
                pose_yaw=0.0,
                speed_mps=0.0,
                front_obstacle_x_m=-1.0,
                elapsed_s=0.0,
                peer_notified=False,
                peer_endpoint="",
                peer_ack_json="",
                thor_status_json="{}",
                detail=f"unknown navigation run_id: {target_id!r}",
            )

        elapsed = (
            run.elapsed_s
            if run.state in TERMINAL_STATES
            else time.monotonic() - run.started_monotonic
        )
        return StatusRunResult(
            known=True,
            run_id=run.run_id,
            task_id=run.task_id,
            state=run.state,
            stop_reason=run.stop_reason,
            travel_m=run.travel_m,
            pose_x=run.pose_x,
            pose_y=run.pose_y,
            pose_yaw=run.pose_yaw,
            speed_mps=run.speed_mps,
            front_obstacle_x_m=run.front_obstacle_x_m,
            elapsed_s=elapsed,
            peer_notified=run.peer_notified,
            peer_endpoint=run.peer_endpoint,
            peer_ack_json=run.peer_ack_json,
            thor_status_json=json.dumps(run.thor_status_summary, ensure_ascii=False),
            detail=run.detail,
        )

    async def get_status_live(self, run_id: str = "") -> StatusRunResult:
        """Return run status, refreshing idle Thor console telemetry when no run is active."""
        snap = self.get_status(run_id)
        if run_id.strip() or self._active_run_id is not None:
            return snap
        try:
            raw = await self.console.get_status()
            summary = summarize_status(raw)
            metrics = extract_telemetry_metrics(raw, live=False)
            if not snap.known:
                return StatusRunResult(
                    known=False,
                    run_id="",
                    task_id="",
                    state="IDLE",
                    stop_reason=str((raw.get("result") or {}).get("stop_reason") or ""),
                    travel_m=metrics.travel_m,
                    pose_x=metrics.pose_x,
                    pose_y=metrics.pose_y,
                    pose_yaw=metrics.pose_yaw,
                    speed_mps=metrics.speed_mps,
                    front_obstacle_x_m=metrics.front_obstacle_x_m,
                    elapsed_s=0.0,
                    peer_notified=False,
                    peer_endpoint="",
                    peer_ack_json="",
                    thor_status_json=json.dumps(summary, ensure_ascii=False),
                    detail=f"Idle; Thor console phase={raw.get('phase')}",
                )
            snap.thor_status_json = json.dumps(summary, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            if not snap.known:
                snap.state = "IDLE"
                snap.detail = f"Idle; Thor console offline ({exc})"
                snap.thor_status_json = json.dumps(
                    {"console_reachable": False, "error": str(exc)}, ensure_ascii=False
                )
        return snap

    async def cancel_run(self, run_id: str = "") -> CancelRunResult:
        """Cancel an active navigation run and immediately stop Thor hardware when live."""
        target_id = run_id.strip() or self._active_run_id or self._latest_run_id
        run = self._runs.get(target_id)
        if run is None:
            return CancelRunResult(
                accepted=False,
                run_id=target_id,
                state="FAILED",
                detail=f"unknown navigation run_id: {target_id!r}",
            )

        if run.state in TERMINAL_STATES:
            return CancelRunResult(
                accepted=(run.state == "CANCELED"),
                run_id=run.run_id,
                state=run.state,
                detail=f"run already in terminal state {run.state}: {run.detail}",
            )

        run.cancel_requested = True
        run.stop_reason = "external_cancel"
        stop_note = ""
        if not run.mock_mode:
            try:
                await self.console.send_stop()
                stop_note = " (Thor /api/stop accepted)"
            except Exception as exc:  # noqa: BLE001
                stop_note = f" (warning: Thor /api/stop raised {exc})"

        run.cancel_event.set()
        if run.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=2.5)
            except asyncio.TimeoutError:
                pass

        return CancelRunResult(
            accepted=True,
            run_id=run.run_id,
            state=run.state,
            detail=(run.detail or "cancel requested") + stop_note,
        )

    async def emergency_stop_active(self) -> None:
        """Best-effort halt invoked during Skill deactivation or shutdown."""
        if self._active_run_id:
            try:
                await self.cancel_run(self._active_run_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("emergency_stop_active failed: %s", exc)
