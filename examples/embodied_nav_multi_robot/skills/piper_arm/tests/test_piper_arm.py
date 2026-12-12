"""Unit tests for AgileX PiPER follower-arm Robonix skill (no live CAN hardware required)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
if str(PKG_DIR) not in sys.path:
    sys.path.insert(0, str(PKG_DIR))

from piper_arm.arm_driver import validate_lift_params
from piper_arm.can_discovery import DEFAULT_CHASSIS_SERIAL, list_can_interfaces, resolve_can_interface
from piper_arm.run_manager import ArmLiftRunManager


class TestPiperArmSkill(unittest.TestCase):
    def test_can_discovery_and_chassis_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net = Path(tmp)
            usb_root = net / "sys_devs"
            chassis_serial = "00990000CHASSIS"
            for name, dev_sub, serial, oper, flags in [
                ("can0", "usb1/1-4/1-4.2/1-4.2.1/1-4.2.1:1.0", chassis_serial, "up", "0x80081"),
                ("can1", "usb1/1-4/1-4.2/1-4.2.2/1-4.2.2:1.0", "002000214648571120363032", "up", "0x80081"),
                ("can3", "platform/81102f0000.mttcan", "", "down", "0x80080"),
            ]:
                dev_dir = usb_root / dev_sub
                dev_dir.mkdir(parents=True)
                if serial:
                    (dev_dir.parent / "serial").write_text(serial, encoding="utf-8")
                iface = net / name
                iface.mkdir()
                (iface / "operstate").write_text(oper, encoding="utf-8")
                (iface / "flags").write_text(flags, encoding="utf-8")
                (iface / "device").symlink_to(dev_dir)

            ifaces = list_can_interfaces(net)
            self.assertEqual([x.name for x in ifaces], ["can0", "can1", "can3"])
            self.assertTrue(ifaces[1].is_usb and ifaces[1].is_up)
            self.assertFalse(ifaces[2].is_usb or ifaces[2].is_up)

            resolved = resolve_can_interface(
                "serial:002000214648571120363032",
                sys_net_root=net,
                chassis_serial=chassis_serial,
            )
            self.assertEqual(resolved.name, "can1")

            with self.assertRaises(ValueError):
                resolve_can_interface("can0", sys_net_root=net, chassis_serial=chassis_serial)
            with self.assertRaises(ValueError):
                resolve_can_interface(
                    f"serial:{chassis_serial}",
                    sys_net_root=net,
                    chassis_serial=chassis_serial,
                )

    def test_validate_lift_params_enforces_bounds(self) -> None:
        with self.assertRaises(ValueError):
            validate_lift_params(
                can_interface="",
                joint_index=2,
                lift_delta_deg=10.0,
                speed_pct=15,
                hold_s=1.0,
                mock_mode=False,
            )
        with self.assertRaises(ValueError):
            validate_lift_params(
                can_interface="can1",
                joint_index=2,
                lift_delta_deg=60.0,
                speed_pct=15,
                hold_s=1.0,
                mock_mode=True,
            )
        req = validate_lift_params(
            can_interface="can1",
            joint_index=0,
            lift_delta_deg=0.0,
            speed_pct=99,
            hold_s=0.5,
            mock_mode=True,
        )
        self.assertEqual(req.joint_index, 2)
        self.assertEqual(req.lift_delta_deg, 12.0)
        self.assertEqual(req.speed_pct, 30)

    def test_mock_lift_runs_to_succeeded(self) -> None:
        async def scenario() -> None:
            mgr = ArmLiftRunManager(mock_duration_s=0.15, default_hold_s=0.05)
            started = await mgr.start_run(
                task_id="arm-t1",
                can_interface="can1",
                joint_index=2,
                lift_delta_deg=12.0,
                speed_pct=15,
                hold_s=0.05,
                mock_mode=True,
            )
            self.assertTrue(started.accepted)
            self.assertEqual(started.state, "RUNNING")
            for _ in range(40):
                st = mgr.get_status(started.run_id)
                if st.state in {"SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"}:
                    break
                await asyncio.sleep(0.02)
            st = mgr.get_status(started.run_id)
            self.assertEqual(st.state, "SUCCEEDED")
            cur = json.loads(st.current_joints_deg_json)
            self.assertAlmostEqual(cur[1], 27.0, places=2)

        asyncio.run(scenario())

    def test_midpoint_cancel_halts_lift_cleanly(self) -> None:
        async def scenario() -> None:
            mgr = ArmLiftRunManager(mock_duration_s=1.5, default_hold_s=0.2)
            started = await mgr.start_run(
                task_id="arm-cancel",
                can_interface="can1",
                lift_delta_deg=15.0,
                mock_mode=True,
            )
            await asyncio.sleep(0.08)
            canceled = await mgr.cancel_run(started.run_id)
            self.assertTrue(canceled.accepted)
            self.assertEqual(canceled.state, "CANCELED")
            st = mgr.get_status(started.run_id)
            cur = json.loads(st.current_joints_deg_json)
            self.assertLess(cur[1], 30.0)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
