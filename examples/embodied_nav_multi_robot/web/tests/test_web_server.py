"""Unit tests for Laptop Multi-Robot Supervisor Web Console backend."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

EXAMPLE_ROOT = Path(__file__).resolve().parents[2]
if str(EXAMPLE_ROOT) not in sys.path:
    sys.path.insert(0, str(EXAMPLE_ROOT))

from web.server import SupervisorWebState, make_handler


class TestSupervisorWebServer(unittest.TestCase):
    def test_overview_navigate_cancel_and_static_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arrivals = Path(tmp) / "arrivals.jsonl"
            arrivals.write_text(
                json.dumps(
                    {
                        "ack_id": "ack-1",
                        "task_id": "t1",
                        "source_robot_id": "embodied_nav",
                        "mock_mode": True,
                        "pose": {"x": 1.0, "y": 2.0, "yaw": 0.3},
                        "instruction": "go",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            state = SupervisorWebState(
                atlas_endpoint="100.107.12.25:50051",
                advertise_host="100.93.126.50",
                arrivals_path=arrivals,
                spawn_peer=False,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            fake_providers = [
                SimpleNamespace(
                    id="embodied_nav",
                    kind=SimpleNamespace(name="SKILL"),
                    namespace="robonix/skill/embodied_nav",
                    state=SimpleNamespace(name="INACTIVE"),
                    state_detail="",
                    capabilities=[
                        SimpleNamespace(
                            contract_id="robonix/skill/embodied_nav/navigate/status",
                            transport=SimpleNamespace(name="MCP"),
                        )
                    ],
                )
            ]

            try:
                base = f"http://127.0.0.1:{port}"
                with (
                    patch("web.server.ATLAS.query", return_value=fake_providers),
                    patch(
                        "web.server.call_mcp_capability",
                        AsyncMock(
                            side_effect=[
                                (
                                    "embodied_nav",
                                    "http://100.107.12.25:40000/mcp/",
                                    {
                                        "state": "IDLE",
                                        "thor_status_json": json.dumps({"phase": "READY", "console_reachable": True}),
                                    },
                                ),
                                (
                                    "embodied_nav",
                                    "http://100.107.12.25:40000/mcp/",
                                    {"accepted": True, "run_id": "run-1", "state": "RUNNING"},
                                ),
                                (
                                    "embodied_nav",
                                    "http://100.107.12.25:40000/mcp/",
                                    {"accepted": True, "run_id": "run-1", "state": "CANCELED"},
                                ),
                            ]
                        ),
                    ),
                ):
                    with httpx.Client(trust_env=False) as client:
                        html_resp = client.get(f"{base}/")
                        self.assertEqual(html_resp.status_code, 200)
                        self.assertIn("Robonix", html_resp.text)

                        ov = client.get(f"{base}/api/overview").json()
                        self.assertTrue(ov["atlas_ok"])
                        self.assertEqual(ov["nav_status"]["state"], "IDLE")
                        self.assertEqual(len(ov["arrivals"]), 1)

                        nav = client.post(
                            f"{base}/api/navigate",
                            json={"instruction": "test nav", "mock_mode": True, "dispatch_mode": "mcp"},
                        )
                        self.assertEqual(nav.status_code, 202)
                        self.assertTrue(nav.json()["result"]["accepted"])

                        cancel = client.post(f"{base}/api/cancel", json={})
                        self.assertEqual(cancel.status_code, 200)
                        self.assertTrue(cancel.json()["skill_cancel"]["accepted"])
            finally:
                server.shutdown()
                server.server_close()

    def test_arm_lift_endpoint_and_chained_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arrivals = Path(tmp) / "arrivals.jsonl"
            state = SupervisorWebState(
                atlas_endpoint="100.107.12.25:50051",
                advertise_host="100.93.126.50",
                arrivals_path=arrivals,
                spawn_peer=False,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                with patch(
                    "web.server.call_mcp_capability",
                    AsyncMock(
                        side_effect=[
                            ("piper_arm", "http://100.107.12.25:41000/mcp/", {"accepted": True, "run_id": "arm-1", "state": "RUNNING"}),
                            ("embodied_nav", "http://100.107.12.25:40000/mcp/", {"accepted": True, "run_id": "nav-1", "state": "RUNNING"}),
                            ("embodied_nav", "http://100.107.12.25:40000/mcp/", {"run_id": "nav-1", "state": "SUCCEEDED", "travel_m": 1.5}),
                            ("piper_arm", "http://100.107.12.25:41000/mcp/", {"accepted": True, "run_id": "arm-2", "state": "RUNNING"}),
                            (
                                "piper_arm",
                                "http://100.107.12.25:41000/mcp/",
                                {
                                    "run_id": "arm-2",
                                    "state": "SUCCEEDED",
                                    "can_interface": "can1",
                                    "joint_index": 2,
                                    "lift_delta_deg": 12.0,
                                    "current_joints_deg_json": "[0,12,0,0,0,0]",
                                },
                            ),
                        ]
                    ),
                ):
                    with httpx.Client(trust_env=False) as client:
                        arm = client.post(
                            f"{base}/api/arm-lift",
                            json={"can_interface": "can1", "lift_delta_deg": 12.0, "mock_mode": True},
                        )
                        self.assertEqual(arm.status_code, 202)
                        self.assertTrue(arm.json()["result"]["accepted"])

                        nav = client.post(
                            f"{base}/api/navigate",
                            json={
                                "instruction": "go to table",
                                "mock_mode": True,
                                "dispatch_mode": "mcp",
                                "with_arm_lift": True,
                                "arm_can": "can1",
                            },
                        )
                        self.assertEqual(nav.status_code, 202)
                        self.assertTrue(nav.json()["with_arm_lift"])
                        import time

                        for _ in range(40):
                            if state.completion_feed.latest_seq >= 1:
                                break
                            time.sleep(0.05)
                        self.assertTrue(any("arm-2" in ev for ev in state._rtdl_state["events"]))
                        comp = client.get(f"{base}/api/completions?after_seq=0").json()
                        self.assertEqual(comp["latest_seq"], 1)
                        self.assertEqual(comp["completions"][0]["status"], "SUCCEEDED")
                        self.assertEqual(comp["completions"][0]["arm"]["can_interface"], "can1")

                        # Verify SSE subscription stream and POST /api/completions CLI handoff ingest
                        posted = client.post(
                            f"{base}/api/completions",
                            json={"event_type": "robot_a_task_completed", "task_id": "cli-001", "status": "SUCCEEDED", "ok": True},
                        )
                        self.assertEqual(posted.status_code, 201)
                        with client.stream("GET", f"{base}/api/completions/stream?after_seq=1") as stream:
                            lines: list[str] = []
                            for line in stream.iter_lines():
                                lines.append(line)
                                if line.startswith("data:"):
                                    break
                        data_line = next(x for x in lines if x.startswith("data:"))
                        payload = json.loads(data_line[5:].strip())
                        self.assertEqual(payload["task_id"], "cli-001")
                        self.assertEqual(payload["seq"], 2)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
