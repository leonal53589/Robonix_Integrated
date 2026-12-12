"""Unit tests for Thor async embodied navigation skill (no hardware or Atlas required)."""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

PKG_DIR = Path(__file__).resolve().parents[1]
if str(PKG_DIR) not in sys.path:
    sys.path.insert(0, str(PKG_DIR))

from embodied_nav.run_manager import NavigationRunManager
from embodied_nav.thor_console import ThorConsoleClient, extract_pose


class TestEmbodiedNavAsyncSkill(unittest.TestCase):
    def test_extract_pose_prefers_last_pose_unless_live_odom(self) -> None:
        status = {
            "telemetry": {"odom": {"x": 1.0, "y": 2.0, "yaw": 0.3}},
            "result": {"last_pose": [5.72, 1.85, 0.06]},
        }
        self.assertEqual(extract_pose(status, prefer_odom=False), (5.72, 1.85, 0.06))
        self.assertEqual(extract_pose(status, prefer_odom=True), (1.0, 2.0, 0.3))

    def test_mock_run_polls_to_succeeded_with_peer_handoff(self) -> None:
        sample_status = {
            "phase": "OFF",
            "mode": "motion",
            "allow_motion": True,
            "telemetry": {"odom": {"frame": "odom", "x": 5.72, "y": 1.85, "yaw": 0.06, "v": 0.0}},
            "result": {"stop_reason": "model_confirmed_stop", "travel_m": 6.08, "last_pose": [5.72, 1.85, 0.06]},
        }
        console = ThorConsoleClient()
        notifier = AsyncMock(
            return_value=(
                "peer_receiver",
                "http://100.93.126.50:49025/mcp/",
                {"acknowledged": True, "ack_id": "ack-1234", "receiver_id": "peer_receiver"},
            )
        )
        manager = NavigationRunManager(
            provider_id="embodied_nav",
            console=console,
            mock_duration_s=0.04,
            notifier=notifier,
        )

        async def scenario() -> None:
            with patch.object(console, "get_status", AsyncMock(return_value=sample_status)):
                start = await manager.start_run(
                    task_id="task-mock-1",
                    instruction="go to table",
                    mock_mode=True,
                    peer_contract_id="robonix/skill/peer_receiver/notify_arrival",
                )
                self.assertTrue(start.accepted)
                self.assertEqual(start.state, "RUNNING")
                for _ in range(30):
                    st = manager.get_status(start.run_id)
                    if st.state != "RUNNING":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(st.state, "SUCCEEDED")
                self.assertTrue(st.peer_notified)
                self.assertAlmostEqual(st.pose_x, 5.72)
                self.assertEqual(json.loads(st.peer_ack_json)["ack_id"], "ack-1234")
                notifier.assert_awaited_once()

        asyncio.run(scenario())

    def test_mock_run_can_be_canceled_mid_flight(self) -> None:
        console = ThorConsoleClient()
        notifier = AsyncMock()
        manager = NavigationRunManager(
            provider_id="embodied_nav",
            console=console,
            mock_duration_s=2.0,
            notifier=notifier,
        )

        async def scenario() -> None:
            with patch.object(console, "get_status", AsyncMock(side_effect=RuntimeError("offline"))):
                start = await manager.start_run(
                    task_id="task-mock-cancel",
                    instruction="long mock drive",
                    mock_mode=True,
                    peer_contract_id="robonix/skill/peer_receiver/notify_arrival",
                )
                self.assertTrue(start.accepted)
                await asyncio.sleep(0.03)
                cancel = await manager.cancel_run(start.run_id)
                self.assertTrue(cancel.accepted)
                self.assertEqual(cancel.state, "CANCELED")
                st = manager.get_status(start.run_id)
                self.assertEqual(st.state, "CANCELED")
                notifier.assert_not_called()

        asyncio.run(scenario())

    def test_live_navigation_refuses_when_not_ready(self) -> None:
        sample_status = {
            "phase": "OFF",
            "task_readiness": {"ready": False, "reason": "scan required"},
            "telemetry": {"odom": {"x": 0.0, "y": 0.0, "yaw": 0.0}},
        }
        console = ThorConsoleClient()
        manager = NavigationRunManager(provider_id="embodied_nav", console=console)

        async def scenario() -> None:
            with patch.object(console, "get_status", AsyncMock(return_value=sample_status)):
                start = await manager.start_run(
                    task_id="task-not-ready",
                    instruction="go forward",
                    mock_mode=False,
                )
                self.assertFalse(start.accepted)
                self.assertEqual(start.state, "FAILED")
                self.assertIn("not ready", start.detail)

        asyncio.run(scenario())

    def test_live_navigation_tracks_progress_and_finishes(self) -> None:
        console = ThorConsoleClient(poll_interval_s=0.01)
        notifier = AsyncMock(
            return_value=(
                "peer_receiver",
                "http://100.93.126.50:49025/mcp/",
                {"acknowledged": True, "ack_id": "ack-live"},
            )
        )
        statuses = [
            {"phase": "READY", "task_readiness": {"ready": False, "reason": "waiting cloud"}},
            {"phase": "READY", "task_readiness": {"ready": True}, "telemetry": {"odom": {"x": 0.0, "y": 0.0, "yaw": 0.0, "v": 0.0}}},
            {
                "phase": "NAVIGATING",
                "telemetry": {"odom": {"x": 1.2, "y": 0.0, "yaw": 0.0, "v": 0.45}},
            },
            {
                "phase": "READY",
                "task_readiness": {"ready": True},
                "telemetry": {"odom": {"x": 2.4, "y": 0.1, "yaw": 0.02, "v": 0.0}},
                "result": {
                    "stop_reason": "model_confirmed_stop",
                    "travel_m": 2.42,
                    "front_obstacle_x_m": 1.05,
                    "last_pose": [2.4, 0.1, 0.02],
                },
            },
        ]
        manager = NavigationRunManager(
            provider_id="embodied_nav",
            console=console,
            notifier=notifier,
        )

        async def scenario() -> None:
            with (
                patch.object(console, "get_status", AsyncMock(side_effect=statuses)),
                patch.object(
                    console,
                    "send_instruct",
                    AsyncMock(
                        return_value={
                            "accepted": True,
                            "status": {
                                "phase": "NAVIGATING",
                                "task": "/tmp/task_live",
                                "telemetry": {"odom": {"x": 0.0, "y": 0.0, "yaw": 0.0, "v": 0.0}},
                            },
                        }
                    ),
                ) as mock_send,
            ):
                start = await manager.start_run(
                    task_id="task-live-1",
                    instruction="go to desk",
                    mock_mode=False,
                    peer_contract_id="robonix/skill/peer_receiver/notify_arrival",
                    timeout_s=5.0,
                )
                self.assertTrue(start.accepted)
                for _ in range(40):
                    st = manager.get_status(start.run_id)
                    if st.state != "RUNNING":
                        break
                    await asyncio.sleep(0.015)
                self.assertEqual(st.state, "SUCCEEDED")
                self.assertAlmostEqual(st.travel_m, 2.42)
                self.assertAlmostEqual(st.front_obstacle_x_m, 1.05)
                self.assertTrue(st.peer_notified)
                mock_send.assert_awaited_once_with("go to desk")

        asyncio.run(scenario())

    def test_live_cancel_triggers_thor_stop(self) -> None:
        console = ThorConsoleClient(poll_interval_s=0.05)
        manager = NavigationRunManager(provider_id="embodied_nav", console=console)

        ready_status = {
            "phase": "READY",
            "task_readiness": {"ready": True},
            "telemetry": {"odom": {"x": 0.0, "y": 0.0, "yaw": 0.0, "v": 0.0}},
        }
        nav_status = {
            "phase": "NAVIGATING",
            "telemetry": {"odom": {"x": 0.8, "y": 0.0, "yaw": 0.0, "v": 0.3}},
        }
        stopped_status = {
            "phase": "READY",
            "telemetry": {"odom": {"x": 0.9, "y": 0.0, "yaw": 0.0, "v": 0.0}},
            "result": {"stop_reason": "external_cancel", "travel_m": 0.9, "last_pose": [0.9, 0.0, 0.0]},
        }
        stop_called = False

        async def dynamic_status() -> dict:
            if stop_called:
                return stopped_status
            return nav_status

        async def fake_stop() -> dict:
            nonlocal stop_called
            stop_called = True
            return {"accepted": True}

        async def scenario() -> None:
            with (
                patch.object(console, "get_status", AsyncMock(side_effect=[ready_status, nav_status, stopped_status])),
                patch.object(console, "send_instruct", AsyncMock(return_value={"accepted": True, "status": nav_status})),
                patch.object(console, "send_stop", AsyncMock(side_effect=fake_stop)) as mock_stop,
            ):
                start = await manager.start_run(
                    task_id="task-live-cancel",
                    instruction="go forward",
                    mock_mode=False,
                    timeout_s=10.0,
                )
                self.assertTrue(start.accepted)
                await asyncio.sleep(0.02)
                cancel = await manager.cancel_run(start.run_id)
                self.assertTrue(cancel.accepted)
                self.assertEqual(cancel.state, "CANCELED")
                mock_stop.assert_awaited_once()

        asyncio.run(scenario())

    def test_idle_get_status_live_refreshes_thor_console_snapshot(self) -> None:
        console = ThorConsoleClient()
        manager = NavigationRunManager(provider_id="embodied_nav", console=console)
        ready_status = {
            "phase": "READY",
            "allow_motion": True,
            "task_readiness": {"ready": True, "reason": "ok"},
            "telemetry": {"odom": {"x": 1.25, "y": -0.5, "yaw": 0.1, "v": 0.0}},
        }

        async def scenario() -> None:
            with patch.object(console, "get_status", AsyncMock(return_value=ready_status)):
                st = await manager.get_status_live("")
                self.assertFalse(st.known)
                self.assertEqual(st.state, "IDLE")
                self.assertAlmostEqual(st.pose_x, 1.25)
                summary = json.loads(st.thor_status_json)
                self.assertEqual(summary["phase"], "READY")

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
