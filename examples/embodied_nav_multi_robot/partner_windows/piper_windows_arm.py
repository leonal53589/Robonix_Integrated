#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Station B PiPER arm controller for Windows & Linux/WSL2 using AgileX piper_sdk.

Uses C_PiperInterface_V2(..., can_auto_init=False) + CreateCanBus(..., judge_flag=False)
so it avoids Linux-only /sys/class/net checks when running natively on Windows.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

MAX_DELTA_DEG = 35.0
MAX_SPEED_PCT = 30
MAX_HOLD_S = 10.0
JOINT_LIMITS_DEG: dict[int, tuple[float, float]] = {
    1: (-150.0, 150.0),
    2: (0.0, 180.0),
    3: (-170.0, 0.0),
    4: (-100.0, 100.0),
    5: (-70.0, 70.0),
    6: (-120.0, 120.0),
}
TEACH_CTRL_MODE = 0x02


def _deg_to_mdeg(deg: float) -> int:
    return int(round(deg * 1000.0))


def _clamp_joint(joint_idx: int, deg: float) -> float:
    lo, hi = JOINT_LIMITS_DEG[joint_idx]
    return max(lo, min(hi, deg))


def _validate_args(joint_index: int, delta_deg: float, speed_pct: int, hold_s: float) -> None:
    if joint_index not in JOINT_LIMITS_DEG:
        raise ValueError(f"joint_index must be 1..6, got {joint_index}")
    if abs(delta_deg) > MAX_DELTA_DEG or abs(delta_deg) < 0.5:
        raise ValueError(f"abs(delta_deg) must be in [0.5, {MAX_DELTA_DEG}], got {delta_deg}")
    if not (1 <= speed_pct <= MAX_SPEED_PCT):
        raise ValueError(f"speed_pct must be in [1, {MAX_SPEED_PCT}], got {speed_pct}")
    if not (0.0 <= hold_s <= MAX_HOLD_S):
        raise ValueError(f"hold_s must be in [0.0, {MAX_HOLD_S}], got {hold_s}")


def open_piper(channel: str, bustype: str, bitrate: int = 1000000):
    """Connect to a PiPER arm without Linux-only sysfs JudgeCanInfo checks."""
    from piper_sdk import C_PiperInterface_V2

    piper = C_PiperInterface_V2(
        can_name=channel,
        judge_flag=False,
        can_auto_init=False,
        start_sdk_joint_limit=True,
    )
    piper.CreateCanBus(
        can_name=channel,
        bustype=bustype,
        expected_bitrate=bitrate,
        judge_flag=False,
    )
    piper.ConnectPort()
    return piper


def read_state(piper) -> tuple[int, int, list[float]]:
    """Return (ctrl_mode, arm_status, [j1..j6 deg])."""
    status_msg = piper.GetArmStatus()
    ctrl_mode = int(getattr(status_msg.arm_status, "ctrl_mode", 0))
    arm_status = int(getattr(status_msg.arm_status, "arm_status", 0))
    js = piper.GetArmJointMsgs().joint_state
    joints = [
        round(float(getattr(js, f"joint_{idx}", 0)) / 1000.0, 3)
        for idx in range(1, 7)
    ]
    return ctrl_mode, arm_status, joints


def probe_arm(*, channel: str, bustype: str, bitrate: int = 1000000) -> dict[str, Any]:
    """Read-only probe of current arm state and 6 joint angles."""
    piper = open_piper(channel, bustype, bitrate)
    try:
        time.sleep(0.6)
        ctrl_mode, arm_status, joints = read_state(piper)
        return {
            "ok": True,
            "channel": channel,
            "bustype": bustype,
            "ctrl_mode": hex(ctrl_mode),
            "arm_status": hex(arm_status),
            "joints_deg": joints,
        }
    finally:
        try:
            piper.DisconnectPort()
        except Exception:  # noqa: BLE001
            pass


def run_arm_lift(
    *,
    channel: str = "0",
    bustype: str = "gs_usb",
    bitrate: int = 1000000,
    joint_index: int = 2,
    delta_deg: float = 15.0,
    speed_pct: int = 15,
    hold_s: float = 1.0,
    mock: bool = False,
) -> dict[str, Any]:
    """Safely move one PiPER joint relative to its current live feedback angle."""
    _validate_args(joint_index, delta_deg, speed_pct, hold_s)
    started = time.monotonic()

    if mock:
        start_joints = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        target_deg = _clamp_joint(joint_index, start_joints[joint_index - 1] + delta_deg)
        time.sleep(0.6)
        end_joints = list(start_joints)
        end_joints[joint_index - 1] = round(target_deg, 3)
        return {
            "ok": True,
            "mock": True,
            "channel": channel,
            "bustype": bustype,
            "joint_index": joint_index,
            "delta_deg": delta_deg,
            "start_joints_deg": start_joints,
            "final_joints_deg": end_joints,
            "elapsed_s": round(time.monotonic() - started, 3),
        }

    piper = open_piper(channel, bustype, bitrate)
    try:
        time.sleep(0.5)
        ctrl_mode, arm_status, start_joints = read_state(piper)
        if ctrl_mode == TEACH_CTRL_MODE:
            raise RuntimeError(
                f"Arm on {channel} ({bustype}) is in Teach/Master mode (ctrl_mode=0x02); refusing motion."
            )

        target_joints = list(start_joints)
        target_joints[joint_index - 1] = _clamp_joint(
            joint_index, start_joints[joint_index - 1] + delta_deg
        )

        # Ensure motors are enabled and enter CAN joint position control mode.
        piper.EnableArm(7)
        time.sleep(0.3)

        steps = max(25, int(round(max(1.2, abs(delta_deg) / 10.0) * 50.0)))
        for step in range(1, steps + 1):
            alpha = step / float(steps)
            interp = [
                start_joints[i] + (target_joints[i] - start_joints[i]) * alpha
                for i in range(6)
            ]
            piper.MotionCtrl_2(0x01, 0x01, speed_pct, 0x00)
            piper.JointCtrl(*(_deg_to_mdeg(v) for v in interp))
            time.sleep(0.02)

        hold_until = time.monotonic() + hold_s
        while time.monotonic() < hold_until:
            piper.MotionCtrl_2(0x01, 0x01, speed_pct, 0x00)
            piper.JointCtrl(*(_deg_to_mdeg(v) for v in target_joints))
            time.sleep(0.05)

        _, _, final_joints = read_state(piper)
        return {
            "ok": True,
            "mock": False,
            "channel": channel,
            "bustype": bustype,
            "ctrl_mode": hex(ctrl_mode),
            "arm_status": hex(arm_status),
            "joint_index": joint_index,
            "delta_deg": delta_deg,
            "start_joints_deg": start_joints,
            "target_joints_deg": [round(v, 3) for v in target_joints],
            "final_joints_deg": final_joints,
            "elapsed_s": round(time.monotonic() - started, 3),
        }
    finally:
        try:
            piper.DisconnectPort()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", default="0", help="CAN channel (e.g. 0 for gs_usb, COM5 for slcan, can0 on Linux/WSL2)")
    parser.add_argument("--bustype", default="gs_usb", help="python-can bustype: gs_usb | slcan | pcan | canalystii | socketcan")
    parser.add_argument("--bitrate", type=int, default=1000000)
    parser.add_argument("--joint", type=int, default=2)
    parser.add_argument("--delta-deg", type=float, default=15.0)
    parser.add_argument("--speed-pct", type=int, default=15)
    parser.add_argument("--hold-s", type=float, default=1.0)
    parser.add_argument("--probe", action="store_true", help="Read current CAN feedback only without moving.")
    parser.add_argument("--mock", action="store_true", help="Dry-run without opening CAN hardware.")
    args = parser.parse_args()

    if args.probe:
        res = probe_arm(channel=args.channel, bustype=args.bustype, bitrate=args.bitrate)
    else:
        res = run_arm_lift(
            channel=args.channel,
            bustype=args.bustype,
            bitrate=args.bitrate,
            joint_index=args.joint,
            delta_deg=args.delta_deg,
            speed_pct=args.speed_pct,
            hold_s=args.hold_s,
            mock=args.mock,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
