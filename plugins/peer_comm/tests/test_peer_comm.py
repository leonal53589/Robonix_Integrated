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

    def test_create_skill_mcp_annotations_resolve_with_get_type_hints(self) -> None:
        import types
        import typing
        from unittest import mock

        class _PeerNotifyReq:
            pass

        class _PeerNotifyResp:
            def __init__(self, **kw) -> None:
                self.kw = kw

        class _StationReadyReq:
            pass

        class _StationReadyResp:
            def __init__(self, **kw) -> None:
                self.kw = kw

        fake_mcp = types.ModuleType("peer_comm_mcp")
        fake_mcp.PeerNotify_Request = _PeerNotifyReq
        fake_mcp.PeerNotify_Response = _PeerNotifyResp
        fake_mcp.StationReady_Request = _StationReadyReq
        fake_mcp.StationReady_Response = _StationReadyResp

        registered: dict[str, dict] = {}

        class _FakeSkill:
            def __init__(self, *, id: str, namespace: str) -> None:
                self.id = id
                self.namespace = namespace

            def on_init(self, fn):
                return fn

            def on_activate(self, fn):
                return fn

            def on_deactivate(self, fn):
                return fn

            def on_shutdown(self, fn):
                return fn

            def mcp(self, contract: str):
                def _decorator(fn):
                    # Robonix SDK 在注册阶段会执行 typing.get_type_hints(fn)
                    registered[contract] = typing.get_type_hints(fn)
                    return fn

                return _decorator

        fake_api = types.ModuleType("robonix_api")
        fake_api.Ok = lambda: ("ok",)
        fake_api.Skill = _FakeSkill

        with mock.patch.dict(sys.modules, {"peer_comm_mcp": fake_mcp, "robonix_api": fake_api}):
            from peer_comm.driver import NOTIFY_CONTRACT, READY_CONTRACT, create_skill

            create_skill()

        self.assertIs(registered[NOTIFY_CONTRACT]["req"], _PeerNotifyReq)
        self.assertIs(registered[NOTIFY_CONTRACT]["return"], _PeerNotifyResp)
        self.assertIs(registered[READY_CONTRACT]["req"], _StationReadyReq)
        self.assertIs(registered[READY_CONTRACT]["return"], _StationReadyResp)


if __name__ == "__main__":
    unittest.main()
