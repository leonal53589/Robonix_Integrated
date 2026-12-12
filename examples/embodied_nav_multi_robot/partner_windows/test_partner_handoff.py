"""Tests for Station B Windows arm helper, SSE subscriber, and webhook delivery."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parents[1]
PARTNER_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = EXAMPLE_ROOT / "scripts"

for path in (EXAMPLE_ROOT, PARTNER_DIR, SCRIPTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from piper_windows_arm import run_arm_lift
from web.server import SupervisorWebState, make_handler
from workflow_events import build_completion_event, deliver_completion_handoff


class TestPartnerHandoff(unittest.TestCase):
    def test_windows_arm_mock_lift(self) -> None:
        res = run_arm_lift(bustype="gs_usb", channel="0", joint_index=2, delta_deg=15.0, speed_pct=15, mock=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["mock"])
        self.assertEqual(res["final_joints_deg"][1], 15.0)

    def test_sse_subscriber_triggers_station_b_on_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arrivals = Path(tmp) / "arrivals.jsonl"
            state = SupervisorWebState(
                atlas_endpoint="127.0.0.1:50051",
                advertise_host="127.0.0.1",
                arrivals_path=arrivals,
                spawn_peer=False,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        str(PARTNER_DIR / "subscribe_and_run.py"),
                        "--mode",
                        "sse",
                        "--url",
                        f"http://127.0.0.1:{port}/api/completions/stream",
                        "--mock",
                        "--once",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                time.sleep(0.4)
                ev = build_completion_event(
                    task_id="e2e-handoff-001",
                    instruction="go to bench",
                    nav_status={"run_id": "nav-1", "state": "SUCCEEDED", "travel_m": 2.1},
                    arm_status={"run_id": "arm-1", "state": "SUCCEEDED", "can_interface": "can0", "joint_index": 2, "lift_delta_deg": 20.0},
                    mock_mode=True,
                )
                delivery = deliver_completion_handoff(
                    ev,
                    publish_url=f"http://127.0.0.1:{port}/api/completions",
                )
                self.assertTrue(delivery["publish"]["ok"])
                stdout, _ = proc.communicate(timeout=10.0)
                self.assertEqual(proc.returncode, 0, msg=stdout)
                self.assertIn("e2e-handoff-001", stdout)
                self.assertIn('"mock": true', stdout.lower())
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
