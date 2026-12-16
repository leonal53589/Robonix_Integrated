"""Run the real SongLing mock-device client against a loopback OpenPI stub."""
import subprocess
import sys
import threading
import unittest

import numpy as np
from websockets.sync.server import serve

import manage
import run

_CANONICAL_CLIENT = manage.ROOT / "modules/SongLing_Arm/policies/openpi/packages/openpi-client/src"
CLIENT = _CANONICAL_CLIENT if _CANONICAL_CLIENT.is_dir() else (manage.ROOT / "modules/SongLing_Arm/vla/packages/openpi-client/src")
sys.path.insert(0, str(CLIENT))
from openpi_client import msgpack_numpy


class VLA(unittest.TestCase):
    def test_mock_policy(self):
        received = []

        def reply(socket):
            socket.send(msgpack_numpy.packb({"gripper_unit": "meter", "joint_unit": "radian", "action_dim": 14, "observation_format": "aloha", "action_horizon": 50}))
            try:
                while True:
                    received.append(msgpack_numpy.unpackb(socket.recv()))
                    socket.send(msgpack_numpy.packb({"actions": np.zeros((50, 14), dtype=np.float32)}))
            except Exception:
                return

        result = manage.plan(manage.discover(), ["vla"])
        with serve(reply, "127.0.0.1", 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                args, cwd, env = run.command(result, "vla", "pick")
                args.extend(["--host", "127.0.0.1", "--port", str(server.socket.getsockname()[1])])
                proc = subprocess.run(args, cwd=cwd, env=env,
                                      capture_output=True, text=True, timeout=15)
            finally:
                server.shutdown()
                thread.join(timeout=2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY-RUN", proc.stdout)
        # deploy_openpi_bimanual 先做 1 次起飞前干跑预检，再进入主循环跑 --max-steps 1
        self.assertGreaterEqual(len(received), 2)
        self.assertEqual(received[0]["prompt"], "pick")
        self.assertEqual(received[0]["state"].shape, (14,))
        for view in ["cam_high", "cam_left_wrist", "cam_right_wrist"]:
            self.assertEqual(received[0]["images"][view].shape, (3, 224, 224))

    def test_native_policy(self):
        import json
        from types import SimpleNamespace
        sys.path.insert(0, str(manage.APP / "scripts"))
        from skill_jobs import Jobs

        def reply(socket):
            socket.send(msgpack_numpy.packb({}))
            request = msgpack_numpy.unpackb(socket.recv())
            actions = np.ones((50, 14), dtype=np.float32)
            if request["prompt"] == "bad":
                actions[0, 0] = np.nan
            socket.send(msgpack_numpy.packb({"actions": actions}))

        with serve(reply, "127.0.0.1", 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            jobs = Jobs("vla")
            jobs.config["port"] = server.socket.getsockname()[1]
            jobs.initialize()
            try:
                for text, state in [("pick", "SUCCEEDED"), ("bad", "FAILED")]:
                    req = SimpleNamespace(task_id=text, mock_mode=False, prompt=text, steps=2, timeout_s=10)
                    key = jobs.start(req)["run_id"]
                    jobs.worker.join(12)
                    result = jobs.status(key)
                    self.assertEqual(result["state"], state, result)
                    if text == "pick":
                        self.assertEqual(json.loads(result["result_json"])["actions"], [[1.] * 14] * 2)
            finally:
                jobs.stop()
                server.shutdown()
                thread.join(timeout=2)
