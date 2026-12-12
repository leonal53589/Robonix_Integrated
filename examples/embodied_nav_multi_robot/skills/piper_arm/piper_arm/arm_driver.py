# SPDX-License-Identifier: MulanPSL-2.0
"""Safe incremental joint-lift drivers (mock and live AgileX piper_sdk)."""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Callable

from .can_discovery import DEFAULT_CHASSIS_SERIAL, MILLIDEG_SCALE, resolve_can_interface

MAX_DELTA_DEG = 35.0
MAX_SPEED_PCT = 30
MAX_HOLD_S = 10.0


@dataclass(frozen=True)
class LiftRequest:
    """Validated, safety-clamped lift parameters."""

    can_interface: str
    joint_index: int
    lift_delta_deg: float
    speed_pct: int
    hold_s: float
    mock_mode: bool


def validate_lift_params(
    *,
    can_interface: str,
    joint_index: int,
    lift_delta_deg: float,
    speed_pct: int,
    hold_s: float,
    mock_mode: bool,
    default_can_interface: str = "",
    default_joint_index: int = 2,
    default_lift_delta_deg: float = 12.0,
    default_speed_pct: int = 15,
    default_hold_s: float = 1.0,
) -> LiftRequest:
    """Resolve defaults and enforce strict joint/speed safety bounds."""
    resolved_can = can_interface.strip() or default_can_interface.strip()
    if not resolved_can:
        resolved_can = "can1" if mock_mode else ""
    if not resolved_can:
        raise ValueError(
            "live lift requires explicit can_interface (e.g. 'can1' or 'serial:<usb_serial>') "
            "or configured default_can_interface"
        )

    eff_joint = int(joint_index) if int(joint_index) > 0 else int(default_joint_index)
    if not 1 <= eff_joint <= 6:
        raise ValueError(f"joint_index must be in 1..6, got {eff_joint}")

    eff_delta = float(lift_delta_deg) if float(lift_delta_deg) != 0.0 else float(default_lift_delta_deg)
    if not math.isfinite(eff_delta) or abs(eff_delta) > MAX_DELTA_DEG:
        raise ValueError(
            f"lift_delta_deg must be finite and within [-{MAX_DELTA_DEG}, {MAX_DELTA_DEG}], got {eff_delta}"
        )

    eff_speed = int(speed_pct) if int(speed_pct) > 0 else int(default_speed_pct)
    eff_speed = max(1, min(MAX_SPEED_PCT, eff_speed))

    eff_hold = float(hold_s) if float(hold_s) >= 0.0 else float(default_hold_s)
    eff_hold = max(0.0, min(MAX_HOLD_S, eff_hold))

    return LiftRequest(
        can_interface=resolved_can,
        joint_index=eff_joint,
        lift_delta_deg=eff_delta,
        speed_pct=eff_speed,
        hold_s=eff_hold,
        mock_mode=bool(mock_mode),
    )


def _clamp_steps(duration_s: float, hz: float) -> int:
    return max(5, int(round(duration_s * hz)))


async def run_mock_lift(
    req: LiftRequest,
    *,
    cancel_event: asyncio.Event,
    on_progress: Callable[[str, list[float], list[float], str], None],
    duration_s: float = 1.2,
) -> tuple[str, str]:
    """Simulate reading current joints and smoothly lifting one follower joint."""
    start_joints = [0.0, 15.0, -20.0, 0.0, 10.0, 0.0]
    target_joints = list(start_joints)
    target_joints[req.joint_index - 1] = round(start_joints[req.joint_index - 1] + req.lift_delta_deg, 3)
    can_label = req.can_interface if req.can_interface.startswith("mock://") else f"mock://{req.can_interface}"
    on_progress(can_label, list(start_joints), target_joints, f"Mock connected {can_label}; starting gentle lift")

    steps = _clamp_steps(duration_s, 10.0)
    current = list(start_joints)
    for step in range(1, steps + 1):
        if cancel_event.is_set():
            on_progress(can_label, current, target_joints, "Mock lift canceled; holding current posture")
            return "CANCELED", f"Mock lift canceled at joint_{req.joint_index}={current[req.joint_index - 1]:.2f} deg"
        ratio = step / steps
        current = list(start_joints)
        current[req.joint_index - 1] = round(
            start_joints[req.joint_index - 1] + req.lift_delta_deg * ratio, 3
        )
        on_progress(
            can_label,
            current,
            target_joints,
            f"Mock lifting J{req.joint_index} -> {target_joints[req.joint_index - 1]:.1f} deg ({step}/{steps})",
        )
        await asyncio.sleep(duration_s / steps)

    hold_deadline = time.monotonic() + req.hold_s
    while time.monotonic() < hold_deadline:
        if cancel_event.is_set():
            on_progress(can_label, current, target_joints, "Mock hold canceled")
            return "CANCELED", "Mock lift canceled during post-lift hold"
        await asyncio.sleep(min(0.1, max(0.01, hold_deadline - time.monotonic())))

    return (
        "SUCCEEDED",
        f"Mock follower arm on {can_label} lifted J{req.joint_index} by {req.lift_delta_deg:+.1f} deg "
        f"(now {current[req.joint_index - 1]:.2f} deg)",
    )


def _read_live_joints_deg(piper: object, timeout_s: float = 1.5) -> list[float]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        msg = piper.GetArmJointMsgs()  # type: ignore[attr-defined]
        js = getattr(msg, "joint_state", None)
        hz = float(getattr(msg, "Hz", 0.0) or 0.0)
        if js is not None and hz > 0.0:
            return [round(float(getattr(js, f"joint_{i}")) / MILLIDEG_SCALE, 3) for i in range(1, 7)]
        time.sleep(0.02)
    raise TimeoutError("timed out waiting for live PiPER joint feedback (GetArmJointMsgs)")


def run_live_lift_blocking(
    req: LiftRequest,
    *,
    cancel_requested: Callable[[], bool],
    on_progress: Callable[[str, list[float], list[float], str], None],
    chassis_serial: str = DEFAULT_CHASSIS_SERIAL,
) -> tuple[str, str]:
    """Execute a slow, relative joint lift on a real AgileX PiPER arm via piper_sdk."""
    info = resolve_can_interface(req.can_interface, chassis_serial=chassis_serial)
    if not info.is_up:
        raise RuntimeError(
            f"CAN interface {info.name!r} is DOWN; bring it up at 1000000 bps before running live lift"
        )

    from piper_sdk import C_PiperInterface_V2

    piper = C_PiperInterface_V2(info.name, start_sdk_joint_limit=True)
    piper.ConnectPort()
    try:
        start_joints = _read_live_joints_deg(piper, timeout_s=1.5)
        st = piper.GetArmStatus()
        ast = getattr(st, "arm_status", None)
        if ast is not None and int(getattr(ast, "ctrl_mode", 0)) == 0x02:
            raise RuntimeError(
                f"Refusing to drive {info.name}: ctrl_mode=0x02 (teach/master mode detected)"
            )
        target_joints = list(start_joints)
        target_joints[req.joint_index - 1] = round(
            start_joints[req.joint_index - 1] + req.lift_delta_deg, 3
        )
        on_progress(
            info.name,
            list(start_joints),
            target_joints,
            f"Read live J{req.joint_index}={start_joints[req.joint_index - 1]:.2f} deg on {info.name}; enabling motors",
        )

        enable_deadline = time.monotonic() + 2.5
        while not piper.EnablePiper():
            if cancel_requested():
                return "CANCELED", f"Canceled while enabling PiPER on {info.name}"
            if time.monotonic() >= enable_deadline:
                raise TimeoutError(f"EnablePiper() timed out on {info.name}")
            time.sleep(0.01)

        piper.MotionCtrl_2(0x01, 0x01, req.speed_pct, 0x00)
        time.sleep(0.05)

        move_duration_s = max(1.2, abs(req.lift_delta_deg) / 10.0)
        rate_hz = 50.0
        steps = _clamp_steps(move_duration_s, rate_hz)
        latest = list(start_joints)

        for step in range(1, steps + 1):
            if cancel_requested():
                hold_cmd = [int(round(v * MILLIDEG_SCALE)) for v in latest]
                piper.JointCtrl(*hold_cmd)
                on_progress(info.name, latest, target_joints, f"Canceled on {info.name}; holding current posture")
                return "CANCELED", f"Live lift canceled on {info.name} at J{req.joint_index}={latest[req.joint_index - 1]:.2f} deg"

            ratio = step / steps
            cmd_deg = list(start_joints)
            cmd_deg[req.joint_index - 1] = start_joints[req.joint_index - 1] + req.lift_delta_deg * ratio
            cmd_mdeg = [int(round(v * MILLIDEG_SCALE)) for v in cmd_deg]
            piper.JointCtrl(*cmd_mdeg)

            try:
                latest = _read_live_joints_deg(piper, timeout_s=0.05)
            except TimeoutError:
                latest = [round(v, 3) for v in cmd_deg]
            if step % 5 == 0 or step == steps:
                on_progress(
                    info.name,
                    latest,
                    target_joints,
                    f"Lifting {info.name} J{req.joint_index}: {latest[req.joint_index - 1]:.2f} -> {target_joints[req.joint_index - 1]:.2f} deg",
                )
            time.sleep(1.0 / rate_hz)

        target_mdeg = [int(round(v * MILLIDEG_SCALE)) for v in target_joints]
        hold_deadline = time.monotonic() + req.hold_s
        while time.monotonic() < hold_deadline:
            if cancel_requested():
                return "CANCELED", f"Live lift canceled during hold on {info.name}"
            piper.JointCtrl(*target_mdeg)
            time.sleep(0.02)

        return (
            "SUCCEEDED",
            f"PiPER arm {info.name} (serial={info.usb_serial or 'n/a'}) lifted J{req.joint_index} "
            f"by {req.lift_delta_deg:+.1f} deg (final {latest[req.joint_index - 1]:.2f} deg)",
        )
    finally:
        try:
            piper.DisconnectPort()
        except Exception:  # noqa: BLE001
            pass
