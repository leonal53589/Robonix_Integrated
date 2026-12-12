#!/usr/bin/env python3
# SPDX-License-Identifier: MulanPSL-2.0
"""Robonix async Skill wrapping AgileX PiPER follower-arm incremental lift with cancel & polling."""

import asyncio
import logging
import os
from dataclasses import asdict
from typing import Any

from .can_discovery import DEFAULT_CHASSIS_SERIAL
from .run_manager import ArmLiftRunManager

log = logging.getLogger("piper_arm")

ARM_LIFT_CONTRACT_ID = "robonix/skill/piper_arm/lift"
ARM_STATUS_CONTRACT_ID = "robonix/skill/piper_arm/lift/status"
ARM_CANCEL_CONTRACT_ID = "robonix/skill/piper_arm/lift/cancel"
ARM_NAMESPACE = "robonix/skill/piper_arm"


def _halt_manager_sync(manager: ArmLiftRunManager) -> None:
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(manager.emergency_stop_active())
    except RuntimeError:
        asyncio.run(manager.emergency_stop_active())


def create_skill():
    """Build and wire the async AgileX PiPER follower-arm Robonix Skill."""
    from piper_arm_mcp import (
        ArmLift_Request,
        ArmLift_Response,
        CancelArmLift_Request,
        CancelArmLift_Response,
        GetArmLiftStatus_Request,
        GetArmLiftStatus_Response,
    )
    from robonix_api import Ok, Skill

    provider_id = os.environ.get("ROBONIX_PROVIDER_ID", "piper_arm").strip() or "piper_arm"
    manager = ArmLiftRunManager(
        provider_id=provider_id,
        default_can_interface=os.environ.get("PIPER_CAN_INTERFACE", "").strip(),
        chassis_serial=os.environ.get("CHASSIS_CAN_SERIAL", DEFAULT_CHASSIS_SERIAL).strip(),
        default_joint_index=int(os.environ.get("PIPER_LIFT_JOINT", "2")),
        default_lift_delta_deg=float(os.environ.get("PIPER_LIFT_DELTA_DEG", "12.0")),
        default_speed_pct=int(os.environ.get("PIPER_SPEED_PCT", "15")),
        default_hold_s=float(os.environ.get("PIPER_HOLD_S", "1.0")),
        default_timeout_s=float(os.environ.get("PIPER_TIMEOUT_S", "30.0")),
        mock_duration_s=float(os.environ.get("PIPER_MOCK_DURATION_S", "1.2")),
    )

    skill = Skill(id=provider_id, namespace=ARM_NAMESPACE)

    @skill.on_init
    def on_init(cfg: dict[str, Any]):
        if "can_interface" in cfg:
            manager.default_can_interface = str(cfg["can_interface"]).strip()
        if "chassis_serial" in cfg:
            manager.chassis_serial = str(cfg["chassis_serial"]).strip()
        if "joint_index" in cfg:
            manager.default_joint_index = int(cfg["joint_index"])
        if "lift_delta_deg" in cfg:
            manager.default_lift_delta_deg = float(cfg["lift_delta_deg"])
        if "speed_pct" in cfg:
            manager.default_speed_pct = int(cfg["speed_pct"])
        if "hold_s" in cfg:
            manager.default_hold_s = float(cfg["hold_s"])
        if "timeout_s" in cfg:
            manager.default_timeout_s = float(cfg["timeout_s"])
        if "mock_duration_s" in cfg:
            manager.mock_duration_s = float(cfg["mock_duration_s"])
        return Ok()

    @skill.on_activate
    def on_activate():
        return Ok()

    @skill.on_deactivate
    def on_deactivate():
        _halt_manager_sync(manager)
        return Ok()

    @skill.on_shutdown
    def on_shutdown():
        _halt_manager_sync(manager)
        return Ok()

    @skill.mcp(ARM_LIFT_CONTRACT_ID)
    async def lift(req: ArmLift_Request) -> ArmLift_Response:
        """Start an asynchronous PiPER follower-arm incremental lift motion."""
        res = await manager.start_run(
            task_id=req.task_id,
            can_interface=req.can_interface,
            joint_index=req.joint_index,
            lift_delta_deg=req.lift_delta_deg,
            speed_pct=req.speed_pct,
            hold_s=req.hold_s,
            mock_mode=req.mock_mode,
            timeout_s=req.timeout_s,
        )
        return ArmLift_Response(**asdict(res))

    @skill.mcp(ARM_STATUS_CONTRACT_ID)
    async def status(req: GetArmLiftStatus_Request) -> GetArmLiftStatus_Response:
        """Query live joint angles and status for a PiPER arm lift run."""
        res = manager.get_status(req.run_id)
        return GetArmLiftStatus_Response(**asdict(res))

    @skill.mcp(ARM_CANCEL_CONTRACT_ID)
    async def cancel(req: CancelArmLift_Request) -> CancelArmLift_Response:
        """Cancel an active PiPER arm lift run and hold posture."""
        res = await manager.cancel_run(req.run_id)
        return CancelArmLift_Response(**asdict(res))

    return skill


if __name__ == "__main__":
    create_skill().run()
