from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from peer_comm import PeerEventRecorder, forward_cancel_event


class TestPeerComm(unittest.TestCase):
    def test_bidirectional_record_and_station_ready_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "peer_events.jsonl"
            rec = PeerEventRecorder("peer_comm", "100.107.12.25", log_path=log_file)

            before = rec.check_ready(source_robot_id="station_a", event_type="candy_ready", after_seq=0)
            self.assertFalse(before.ready)

            ack1 = rec.record(
                source_robot_id="station_a",
                target_robot_id="mobile_thor",
                task_id="candy-001",
                event_type="candy_ready",
                status="SUCCEEDED",
                instruction="candy plate ready at station A",
                mock_mode=True,
                pose_x=0.35,
                pose_y=-1.20,
                pose_yaw=0.0,
                payload_json=json.dumps({"station": "A"}),
            )
            self.assertTrue(ack1.acknowledged)
            self.assertEqual(ack1.seq, 1)

            after = rec.check_ready(source_robot_id="station_a", event_type="candy_ready", after_seq=0)
            self.assertTrue(after.ready)
            self.assertEqual(after.task_id, "candy-001")
            self.assertEqual(after.status, "SUCCEEDED")
            self.assertIn("candy-001", after.event_json)

            later = rec.check_ready(source_robot_id="station_a", event_type="candy_ready", after_seq=1)
            self.assertFalse(later.ready)

    def test_cancel_forwarding_event(self) -> None:
        report = forward_cancel_event(
            source_robot_id="mobile_thor",
            target_robot_id="station_b",
            task_id="candy-002",
            reason="navigation aborted",
        )
        ev = report["event"]
        self.assertEqual(ev["event_type"], "task_cancel")
        self.assertEqual(ev["status"], "CANCELED")
        self.assertFalse(ev["ok"])


if __name__ == "__main__":
    unittest.main()
