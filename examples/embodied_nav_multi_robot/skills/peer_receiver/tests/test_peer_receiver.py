"""Unit tests for peer arrival handoff receiver skill."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
if str(PKG_DIR) not in sys.path:
    sys.path.insert(0, str(PKG_DIR))

from peer_receiver.main import ArrivalRecorder


class TestPeerReceiver(unittest.TestCase):
    def test_record_persists_event_and_returns_ack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "arrivals.jsonl"
            recorder = ArrivalRecorder("peer_receiver", "100.93.126.50", log_path=log_file)
            ack = recorder.record(
                source_robot_id="embodied_nav",
                task_id="task-abc",
                instruction="approach desk",
                mock_mode=True,
                pose_x=1.25,
                pose_y=-0.5,
                pose_yaw=0.2,
                payload_json=json.dumps({"stop_reason": "mock_arrived"}),
            )

            self.assertTrue(ack.acknowledged)
            self.assertEqual(ack.receiver_id, "peer_receiver")
            self.assertEqual(ack.receiver_host, "100.93.126.50")
            self.assertTrue(ack.ack_id.startswith("ack-"))
            self.assertEqual(len(recorder.events), 1)
            lines = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            saved = json.loads(lines[0])
            self.assertEqual(saved["task_id"], "task-abc")
            self.assertEqual(saved["payload"]["stop_reason"], "mock_arrived")

    def test_rejects_empty_sender(self) -> None:
        recorder = ArrivalRecorder("peer_receiver", "100.93.126.50")
        with self.assertRaises(ValueError):
            recorder.record(
                source_robot_id="",
                task_id="task-1",
                instruction="test",
                mock_mode=True,
                pose_x=0.0,
                pose_y=0.0,
                pose_yaw=0.0,
                payload_json="",
            )


if __name__ == "__main__":
    unittest.main()
