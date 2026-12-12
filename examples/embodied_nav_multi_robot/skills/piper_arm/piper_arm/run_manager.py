# SPDX-License-Identifier: MulanPSL-2.0
"""Asynchronous lift run manager supporting live joint polling and emergency cancellation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .arm_driver import LiftRequest, run_live_lift_blocking, run_mock_lift, validate_lift_params
from .can_discovery import DEFAULT_CHASSIS_SERIAL

log = logging.getLogger("piper_arm.run_manager")

TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"}


@dataclass
class ArmRunRecord:
    """Mutable state for one PiPER lift invocation."""

    run_id: str
    task_id: str
    request: LiftRequest
    timeout_s: float
    started_monotonic: float
    state: str = "RUNNING"
    can_interface: str = ""
    current_joints_deg: list[float] = field(default_factory=list)
    target_joints_deg: list[float] = field(default_factory=list)
    elapsed_s: float = 0.0
    detail: str = ""
    cancel_requested: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


@dataclass
class StartLiftResult:
    """Response payload for robonix/skill/piper_arm/lift."""

    accepted: bool
    run_id: str
    task_id: str
    state: str
    detail: str


@dataclass
class StatusLiftResult:
    """Response payload for robonix/skill/piper_arm/lift/status."""

    known: bool
    run_id: str
    task_id: str
    state: str
    can_interface: str
    joint_index: int
    lift_delta_deg: float
    current_joints_deg_json: str
    target_joints_deg_json: str
    elapsed_s: float
    detail: str


@dataclass
class CancelLiftResult:
    """Response payload for robonix/skill/piper_arm/lift/cancel."""

    accepted: bool
    run_id: str
    state: str
    detail: str


class ArmLiftRunManager:
    """Coordinates async PiPER lift tasks, joint progress snapshots, and cancellation."""

    def __init__(
        self,
        *,
        provider_id: str = "piper_arm",
        default_can_interface: str = "",
        chassis_serial: str = DEFAULT_CHASSIS_SERIAL,
        default_joint_index: int = 2,
        default_lift_delta_deg: float = 12.0,
        default_speed_pct: int = 15,
        default_hold_s: float = 1.0,
        default_timeout_s: float = 30.0,
        mock_duration_s: float = 1.2,
        max_history: int = 32,
        live_runner: Callable[..., tuple[str, str]] = run_live_lift_blocking,
    ) -> None:
        self.provider_id = provider_id
        self.default_can_interface = default_can_interface
        self.chassis_serial = chassis_serial
        self.default_joint_index = default_joint_index
        self.default_lift_delta_deg = default_lift_delta_deg
        self.default_speed_pct = default_speed_pct
        self.default_hold_s = default_hold_s
        self.default_timeout_s = default_timeout_s
        self.mock_duration_s = mock_duration_s
        self.max_history = max_history
        self._live_runner = live_runner
        self._runs: dict[str, ArmRunRecord] = {}
        self._latest_run_id: str = ""
        self._active_run_id: str = ""

    def _trim_history(self) -> None:
        while len(self._runs) > self.max_history:
            oldest_key = next(iter(self._runs))
            if oldest_key == self._active_run_id:
                break
            self._runs.pop(oldest_key, None)

    def _resolve_run(self, run_id: str) -> ArmRunRecord | None:
        clean = (run_id or "").strip()
        if clean:
            return self._runs.get(clean)
        if self._active_run_id and self._active_run_id in self._runs:
            return self._runs[self._active_run_id]
        if self._latest_run_id and self._latest_run_id in self._runs:
            return self._runs[self._latest_run_id]
        return None

    async def start_run(
        self,
        *,
        task_id: str = "",
        can_interface: str = "",
        joint_index: int = 0,
        lift_delta_deg: float = 0.0,
        speed_pct: int = 0,
        hold_s: float = -1.0,
        mock_mode: bool = False,
        timeout_s: float = 0.0,
    ) -> StartLiftResult:
        eff_task_id = (task_id or "").strip() or f"arm-{uuid.uuid4().hex[:8]}"
        if self._active_run_id and self._active_run_id in self._runs:
            active = self._runs[self._active_run_id]
            if active.state not in TERMINAL_STATES:
                return StartLiftResult(
                    accepted=False,
                    run_id=active.run_id,
                    task_id=eff_task_id,
                    state="FAILED",
                    detail=f"another arm lift run {active.run_id!r} is already {active.state}",
                )

        try:
            lift_req = validate_lift_params(
                can_interface=can_interface,
                joint_index=joint_index,
                lift_delta_deg=lift_delta_deg,
                speed_pct=speed_pct,
                hold_s=hold_s,
                mock_mode=mock_mode,
                default_can_interface=self.default_can_interface,
                default_joint_index=self.default_joint_index,
                default_lift_delta_deg=self.default_lift_delta_deg,
                default_speed_pct=self.default_speed_pct,
                default_hold_s=self.default_hold_s,
            )
        except ValueError as exc:
            return StartLiftResult(
                accepted=False,
                run_id="",
                task_id=eff_task_id,
                state="FAILED",
                detail=str(exc),
            )

        run_id = f"armrun-{uuid.uuid4().hex[:10]}"
        eff_timeout = float(timeout_s) if float(timeout_s) > 0.0 else float(self.default_timeout_s)
        record = ArmRunRecord(
            run_id=run_id,
            task_id=eff_task_id,
            request=lift_req,
            timeout_s=eff_timeout,
            started_monotonic=time.monotonic(),
            can_interface=lift_req.can_interface,
            detail=f"Accepted {'mock' if lift_req.mock_mode else 'live'} lift on {lift_req.can_interface}",
        )
        self._runs[run_id] = record
        self._latest_run_id = run_id
        self._active_run_id = run_id
        self._trim_history()
        record.task = asyncio.create_task(self._execute_run(record), name=f"piper-arm-{run_id}")
        return StartLiftResult(
            accepted=True,
            run_id=run_id,
            task_id=eff_task_id,
            state="RUNNING",
            detail=record.detail,
        )

    async def _execute_run(self, record: ArmRunRecord) -> None:
        def _on_progress(can_name: str, cur: list[float], tgt: list[float], detail: str) -> None:
            record.can_interface = can_name
            record.current_joints_deg = list(cur)
            record.target_joints_deg = list(tgt)
            record.elapsed_s = time.monotonic() - record.started_monotonic
            record.detail = detail

        try:
            if record.request.mock_mode:
                state, detail = await asyncio.wait_for(
                    run_mock_lift(
                        record.request,
                        cancel_event=record.cancel_event,
                        on_progress=_on_progress,
                        duration_s=self.mock_duration_s,
                    ),
                    timeout=record.timeout_s,
                )
            else:
                state, detail = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._live_runner,
                        record.request,
                        cancel_requested=lambda: record.cancel_requested,
                        on_progress=_on_progress,
                        chassis_serial=self.chassis_serial,
                    ),
                    timeout=record.timeout_s,
                )
            record.state = state
            record.detail = detail
        except asyncio.TimeoutError:
            record.cancel_requested = True
            record.cancel_event.set()
            record.state = "TIMEOUT"
            record.detail = f"arm lift timed out after {record.timeout_s:.1f}s"
        except asyncio.CancelledError:
            record.cancel_requested = True
            record.cancel_event.set()
            record.state = "CANCELED"
            record.detail = "arm lift cancelled by task shutdown"
        except Exception as exc:  # noqa: BLE001
            record.state = "FAILED"
            record.detail = f"arm lift failed: {exc}"
        finally:
            record.elapsed_s = time.monotonic() - record.started_monotonic
            if self._active_run_id == record.run_id:
                self._active_run_id = ""

    def get_status(self, run_id: str = "") -> StatusLiftResult:
        record = self._resolve_run(run_id)
        if record is None:
            return StatusLiftResult(
                known=False,
                run_id="",
                task_id="",
                state="IDLE",
                can_interface=self.default_can_interface,
                joint_index=self.default_joint_index,
                lift_delta_deg=self.default_lift_delta_deg,
                current_joints_deg_json="[]",
                target_joints_deg_json="[]",
                elapsed_s=0.0,
                detail="No PiPER arm lift run has been started yet.",
            )
        if record.state not in TERMINAL_STATES:
            record.elapsed_s = time.monotonic() - record.started_monotonic
        return StatusLiftResult(
            known=True,
            run_id=record.run_id,
            task_id=record.task_id,
            state=record.state,
            can_interface=record.can_interface,
            joint_index=record.request.joint_index,
            lift_delta_deg=record.request.lift_delta_deg,
            current_joints_deg_json=json.dumps(record.current_joints_deg),
            target_joints_deg_json=json.dumps(record.target_joints_deg),
            elapsed_s=record.elapsed_s,
            detail=record.detail,
        )

    async def cancel_run(self, run_id: str = "") -> CancelLiftResult:
        record = self._resolve_run(run_id)
        if record is None:
            return CancelLiftResult(
                accepted=False,
                run_id="",
                state="IDLE",
                detail="No PiPER arm lift run found to cancel.",
            )
        if record.state in TERMINAL_STATES:
            return CancelLiftResult(
                accepted=record.state == "CANCELED",
                run_id=record.run_id,
                state=record.state,
                detail=f"Arm lift run {record.run_id!r} already in terminal state {record.state}",
            )
        record.cancel_requested = True
        record.cancel_event.set()
        if record.task is not None and not record.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(record.task), timeout=2.0)
            except asyncio.TimeoutError:
                pass
        return CancelLiftResult(
            accepted=True,
            run_id=record.run_id,
            state=record.state,
            detail=record.detail or "Cancel signal delivered to PiPER arm lift run",
        )

    async def emergency_stop_active(self) -> None:
        if self._active_run_id:
            await self.cancel_run(self._active_run_id)
