from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import manage
sys.path.insert(0, str(manage.APP / "scripts"))
from skill_jobs import Jobs


class TestJobs(unittest.TestCase):
    def setUp(self):
        self.jobs = Jobs("classic_nav")
        self.addCleanup(self.jobs.stop)
        self.req = SimpleNamespace(task_id="test", mock_mode=True, timeout_s=2., x=1., y=0., yaw=0.)

    def test_lifecycle(self):
        self.assertFalse(self.jobs.start(self.req)["accepted"])
        self.jobs.initialize()
        key = self.jobs.start(self.req)["run_id"]
        self.assertTrue(key)
        self.assertFalse(self.jobs.start(self.req)["accepted"])
        self.assertFalse(self.jobs.cancel("wrong")["accepted"])
        self.assertTrue(self.jobs.cancel(key)["accepted"])
        self.jobs.worker.join(2)
        self.assertEqual(self.jobs.status(key)["state"], "CANCELED")
        self.req.timeout_s = .01
        key = self.jobs.start(self.req)["run_id"]
        self.jobs.worker.join(2)
        self.assertEqual(self.jobs.status(key)["state"], "TIMEOUT")
        self.jobs.stop()
        self.assertFalse(self.jobs.start(self.req)["accepted"])

    def test_nav_requires_both_gates(self):
        self.jobs.initialize()
        self.req.mock_mode = False
        self.jobs.config["allow_nav2"] = True
        self.assertFalse(self.jobs.start(self.req)["accepted"])
        self.jobs.activate()
        self.assertIn("ranger-odin-navigation", self.jobs.command(self.req))
        self.jobs.config.clear()
        self.assertFalse(self.jobs.start(self.req)["accepted"])
        self.req.mock_mode = True
        self.req.x = float("nan")
        self.assertFalse(self.jobs.start(self.req)["accepted"])

    def test_invalid_vla(self):
        jobs = Jobs("vla")
        jobs.initialize()
        self.req.prompt = "pick"
        self.req.steps = 51
        self.assertFalse(jobs.start(self.req)["accepted"])
