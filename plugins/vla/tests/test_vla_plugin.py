from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from vla_skill import VlaRunManager, VlaSkillConfig
from vla_skill.adapters import (
    MockVlaAdapter,
    PartnerAWinActAdapter,
    PartnerBLinuxApxinfAdapter,
    select_adapter,
)
from vla_skill.adapters.partner_a_win_act import (
    build_windows_deploy_argv,
    validate_act_server_metadata,
)


class _FakeEnv:
    def __init__(self) -> None:
        self.connected = False
        self.closed = False
        self.guard_called = False
        self.step_calls = 0

    def connect(self) -> None:
        self.connected = True

    def guard_can_accept_motion(self) -> None:
        self.guard_called = True

    def get_observation(self, include_arm: bool = True, include_camera: bool = True) -> dict[str, np.ndarray]:
        obs: dict[str, np.ndarray] = {
            "left_joint_pos": np.zeros((7,), dtype=np.float32),
            "right_joint_pos": np.zeros((7,), dtype=np.float32),
        }
        if include_camera:
            img = np.zeros((32, 32, 3), dtype=np.uint8)
            obs["front_color"] = img
            obs["left_wrist_color"] = img
            obs["right_wrist_color"] = img
        return obs

    def step(self, action, action_mode: str = "absolute_joint", return_observation: bool = False) -> None:
        self.step_calls += 1

    def close(self) -> None:
        self.closed = True


class _SlowPolicy:
    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.closed = False
        self.calls = 0

    def needs_images(self) -> bool:
        return True

    def predict(self, images: dict[str, np.ndarray], state: np.ndarray) -> np.ndarray:
        self.calls += 1
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return np.zeros((14,), dtype=np.float32)

    def close(self) -> None:
        self.closed = True


def _wait_terminal(mgr: VlaRunManager, run_id: str, timeout_s: float = 5.0) -> tuple[bool, str, str]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        known, state, detail = mgr.get_status(run_id)
        if state in ("SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"):
            return known, state, detail
        time.sleep(0.02)
    return mgr.get_status(run_id)


class TestUnifiedVlaPlugin(unittest.TestCase):
    def test_config_handles_empty_placeholders_and_adapters(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in (
                "ROBONIX_VLA_ADAPTER",
                "PIPER_VLA_ADAPTER",
                "ROBONIX_VLA_POLICY_MODE",
                "PIPER_VLA_POLICY_MODE",
                "ROBONIX_VLA_ALLOW_EXECUTE",
                "PIPER_VLA_ALLOW_EXECUTE",
            ):
                os.environ.pop(key, None)
            cfg = VlaSkillConfig.from_dict(
                {
                    "adapter": "",
                    "policy_mode": "",
                    "policy_host": "",
                    "policy_port": "",
                    "allow_execute": "",
                    "gripper_unit": "meter",
                }
            )
        self.assertEqual(cfg.policy_mode, "mock")
        self.assertEqual(cfg.policy_host, "127.0.0.1")
        self.assertEqual(cfg.policy_port, 8000)
        self.assertFalse(cfg.allow_execute)
        self.assertAlmostEqual(cfg.max_gripper_delta, 0.025)
        self.assertIsInstance(select_adapter(cfg), MockVlaAdapter)

        win_cfg = VlaSkillConfig.from_dict({"adapter": "act", "policy_mode": "act"})
        self.assertEqual(win_cfg.policy_port, 8002)
        self.assertIsInstance(select_adapter(win_cfg), PartnerAWinActAdapter)

        linux_cfg = VlaSkillConfig.from_dict({"adapter": "partner_b_linux_apxinf", "policy_mode": "openpi"})
        self.assertIsInstance(select_adapter(linux_cfg), PartnerBLinuxApxinfAdapter)

    def test_builtin_mock_adapter_runs_without_hardware_or_piperx(self) -> None:
        cfg = VlaSkillConfig(adapter="mock", policy_mode="mock", backend="mock", hz=100.0, allow_execute=True)
        mgr = VlaRunManager(cfg)
        ok, run_id, detail = mgr.start_run("pick candy plate", max_steps=4, timeout_s=3.0, execute=True)
        self.assertTrue(ok, detail)
        known, state, terminal_detail = _wait_terminal(mgr, run_id)
        self.assertTrue(known)
        self.assertEqual(state, "SUCCEEDED", terminal_detail)
        self.assertIn("adapter=mock", terminal_detail)

    def test_run_dry_run_succeeds_without_stepping_hardware(self) -> None:
        env = _FakeEnv()
        policy = _SlowPolicy()
        cfg = VlaSkillConfig(policy_mode="mock", backend="mock", hz=100.0, allow_execute=False)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: policy)

        ok, run_id, _ = mgr.start_run("pick up the black tape", max_steps=5, timeout_s=5.0, execute=False)
        self.assertTrue(ok)
        self.assertTrue(run_id.startswith("vla-"))

        known, state, detail = _wait_terminal(mgr, run_id)
        self.assertTrue(known)
        self.assertEqual(state, "SUCCEEDED", detail)
        self.assertTrue(env.connected)
        self.assertTrue(env.closed)
        self.assertEqual(env.step_calls, 0)
        self.assertEqual(policy.calls, 5)
        self.assertTrue(policy.closed)

    def test_execute_blocked_when_allow_execute_is_false(self) -> None:
        cfg = VlaSkillConfig(allow_execute=False)
        mgr = VlaRunManager(cfg)
        ok, run_id, detail = mgr.start_run("pick tape", max_steps=3, execute=True)
        self.assertFalse(ok)
        self.assertEqual(run_id, "")
        self.assertIn("allow_execute", detail)

    def test_execute_runs_guard_and_steps_when_permitted(self) -> None:
        env = _FakeEnv()
        policy = _SlowPolicy()
        cfg = VlaSkillConfig(hz=100.0, allow_execute=True)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: policy)
        ok, run_id, _ = mgr.start_run("pick tape", max_steps=4, execute=True)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "SUCCEEDED", detail)
        self.assertTrue(env.guard_called)
        self.assertEqual(env.step_calls, 4)

    def test_concurrent_run_rejected_and_cancel_stops_cleanly(self) -> None:
        env = _FakeEnv()
        policy = _SlowPolicy(delay_s=0.02)
        cfg = VlaSkillConfig(hz=20.0, allow_execute=False)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: policy)
        ok1, run_id, _ = mgr.start_run("long task", max_steps=200, timeout_s=10.0)
        self.assertTrue(ok1)

        ok2, run_id2, detail2 = mgr.start_run("second task", max_steps=5)
        self.assertFalse(ok2)
        self.assertEqual(run_id2, "")
        self.assertIn(run_id, detail2)

        accepted, _ = mgr.cancel(run_id, reason="unit test")
        self.assertTrue(accepted)
        _, state, detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "CANCELED", detail)
        self.assertTrue(env.closed)
        self.assertTrue(policy.closed)

    def test_timeout_transitions_to_timeout_state(self) -> None:
        env = _FakeEnv()
        policy = _SlowPolicy(delay_s=0.03)
        cfg = VlaSkillConfig(hz=50.0, allow_execute=False)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: policy)
        ok, run_id, _ = mgr.start_run("slow task", max_steps=100, timeout_s=0.05)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "TIMEOUT", detail)
        self.assertTrue(env.closed)

    def test_explicit_execute_false_overrides_default_execute_true(self) -> None:
        env = _FakeEnv()
        policy = _SlowPolicy(delay_s=0.0)
        cfg = VlaSkillConfig(hz=200.0, allow_execute=True, default_execute=True)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: policy)
        ok, run_id, detail = mgr.start_run("dry run only", max_steps=3, timeout_s=2.0, execute=False)
        self.assertTrue(ok, detail)
        _, state, detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "SUCCEEDED", detail)
        self.assertEqual(env.step_calls, 0)
        self.assertFalse(env.guard_called)
        self.assertTrue(env.closed)

    def test_new_run_blocked_until_previous_env_close_finishes(self) -> None:
        closing_started = threading.Event()
        allow_close_finish = threading.Event()

        class _SlowCloseEnv(_FakeEnv):
            def close(self) -> None:
                closing_started.set()
                allow_close_finish.wait(timeout=2.0)
                super().close()

        envs = iter([_SlowCloseEnv(), _FakeEnv()])
        cfg = VlaSkillConfig(hz=200.0, allow_execute=False)
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: next(envs), policy_factory=lambda _c, _p: _SlowPolicy())
        ok1, _, _ = mgr.start_run("first", max_steps=1, timeout_s=2.0)
        self.assertTrue(ok1)
        self.assertTrue(closing_started.wait(timeout=2.0))
        ok2, _, detail2 = mgr.start_run("second", max_steps=1, timeout_s=2.0)
        self.assertFalse(ok2, f"Expected rejection while closing, got: {detail2}")

        allow_close_finish.set()
        mgr.wait_idle(timeout_s=2.0)
        ok3, run3, detail3 = mgr.start_run("third", max_steps=1, timeout_s=2.0)
        self.assertTrue(ok3, detail3)
        _, state3, _ = _wait_terminal(mgr, run3)
        self.assertEqual(state3, "SUCCEEDED")

    def test_cancel_during_policy_connect_never_enables_arms(self) -> None:
        policy_connecting = threading.Event()
        allow_policy_return = threading.Event()
        events: list[str] = []

        class _TrackEnableEnv(_FakeEnv):
            def enable_arms(self) -> None:
                events.append("enable_arms")

            def safe_stop(self) -> None:
                events.append("safe_stop")

        env = _TrackEnableEnv()

        def _slow_policy_factory(_cfg, _prompt):
            policy_connecting.set()
            allow_policy_return.wait(timeout=2.0)
            return _SlowPolicy()

        cfg = VlaSkillConfig(hz=100.0, allow_execute=True, backend="mock", camera_backend="mock")
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=_slow_policy_factory)
        ok, run_id, detail = mgr.start_run("cancel before enable", max_steps=3, timeout_s=3.0, execute=True)
        self.assertTrue(ok, detail)
        self.assertTrue(policy_connecting.wait(timeout=2.0))
        c_ok, _ = mgr.cancel(run_id, reason="operator abort")
        self.assertTrue(c_ok)
        allow_policy_return.set()

        _, state, detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "CANCELED", detail)
        self.assertNotIn("enable_arms", events)
        self.assertEqual(env.step_calls, 0)
        self.assertTrue(env.closed)

    def test_partner_a_act_metadata_and_linux_guard(self) -> None:
        h, w = validate_act_server_metadata(
            {
                "model_type": "act",
                "action_horizon": 50,
                "joint_unit": "radian",
                "gripper_unit": "meter",
                "image_size": [240, 320],
            }
        )
        self.assertEqual((h, w), (240, 320))
        with self.assertRaises(ValueError):
            validate_act_server_metadata({"model_type": "openpi", "action_horizon": 50})

        win_adapter = PartnerAWinActAdapter()
        cfg = VlaSkillConfig(
            adapter="partner_a_win_act",
            policy_mode="mock",
            backend="windows_can",
            allow_execute=True,
            win_can_channels=["0", "1"],
        )
        if sys.platform != "win32":
            ready, msg = win_adapter.check_ready(cfg)
            self.assertFalse(ready)
            self.assertIn("Windows", msg)

    def test_openpi_policy_builder_matches_remote_signature(self) -> None:
        from vla_skill.adapters import partner_b_linux_apxinf as pb_mod
        from vla_skill.config import ensure_songling_paths

        ensure_songling_paths()
        try:
            from piperx_toolkit.deploy.openpi_remote import OpenPIRemotePolicy
        except ImportError as exc:
            self.skipTest(f"openpi_remote optional dependency missing: {exc}")

        import inspect

        sig = inspect.signature(OpenPIRemotePolicy.__init__)
        captured: dict = {}

        def _fake_ctor(**kwargs):
            sig.bind(None, **kwargs)
            captured.update(kwargs)
            return _SlowPolicy()

        with mock.patch.object(pb_mod, "OpenPIRemotePolicy", _fake_ctor):
            cfg = VlaSkillConfig(
                adapter="partner_b_linux_apxinf",
                policy_mode="openpi",
                policy_host="127.0.0.1",
                policy_port=8000,
                image_resize=224,
                chunk_size=50,
                exec_chunk_size=15,
                async_prefetch=True,
                prefetch_lead_steps=6,
                chunk_blend_steps=4,
            )
            PartnerBLinuxApxinfAdapter().build_policy(cfg, "pick tape")
        self.assertEqual(captured["resize"], 224)
        self.assertEqual(captured["blend_steps"], 4)

    def test_placeholder_resolution_in_vla_config(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"PIPER_VLA_ALLOW_EXECUTE": "true", "PIPER_VLA_PORT": "8012"},
            clear=False,
        ):
            cfg = VlaSkillConfig.from_dict(
                {
                    "adapter": "partner_b_linux_apxinf",
                    "policy_mode": "${PIPER_VLA_POLICY_MODE:-openpi}",
                    "policy_port": "${PIPER_VLA_PORT:-8000}",
                    "allow_execute": "${PIPER_VLA_ALLOW_EXECUTE:-false}",
                    "desktop_config_path": "${PIPER_VLA_DESKTOP_CONFIG:-}",
                }
            )
        self.assertEqual(cfg.policy_mode, "openpi")
        self.assertEqual(cfg.policy_port, 8012)
        self.assertTrue(cfg.allow_execute)
        self.assertEqual(cfg.desktop_config_path, "")

    def test_partner_a_windows_live_subprocess_lifecycle_and_capture_compat(self) -> None:
        import ast
        from io import StringIO

        # 1. Verify SongLing_Arm CaptureSession preserves `can_worker_target` for Partner A
        capture_py = SKILL_ROOT.parents[1] / "modules/SongLing_Arm/data-collecting/piperx_toolkit/capture.py"
        tree = ast.parse(capture_py.read_text(encoding="utf-8"))
        cap_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CaptureSession")
        init_fn = next(m for m in cap_cls.body if isinstance(m, ast.FunctionDef) and m.name == "__init__")
        kw_names = [a.arg for a in init_fn.args.kwonlyargs]
        self.assertIn("can_worker_target", kw_names)
        self.assertIn("require_targets", kw_names)

        # 2. Verify Windows argv matches live_inference_windows CLI
        cfg = VlaSkillConfig(
            adapter="partner_a_win_act",
            policy_mode="act",
            policy_host="100.1.2.3",
            policy_port=8002,
            backend="windows_can",
            camera_backend="opencv",
            hz=30.0,
            allow_execute=True,
        )
        argv = build_windows_deploy_argv(cfg, "pick candy", execute=True, timeout_s=12.0)
        self.assertTrue(argv[2].endswith("deploy_act.py"))
        self.assertIn("--execute", argv)
        self.assertIn("--headless", argv)
        self.assertIn("--duration", argv)
        self.assertIn("--inference-hz", argv)
        self.assertIn("100.1.2.3", argv)
        self.assertIn("8002", argv)

        # 3. Verify live delegation + clean cancellation via injected subprocess factory
        launched: list[list[str]] = []

        class _FakeProc:
            def __init__(self, argv_in, **_kw) -> None:
                launched.append(argv_in)
                self.returncode: int | None = None
                self.terminated = False
                self.stdout = StringIO("started\n")

            def poll(self):
                return self.returncode

            def terminate(self) -> None:
                self.terminated = True
                self.returncode = -15

            def wait(self, timeout: float | None = None) -> int:
                return int(self.returncode or 0)

            def kill(self) -> None:
                self.returncode = -9

        adapter = PartnerAWinActAdapter(process_factory=_FakeProc)
        mgr = VlaRunManager(cfg, adapter=adapter)
        ok, run_id, detail = mgr.start_run("pick candy", max_steps=10, timeout_s=10.0, execute=True)
        self.assertTrue(ok, detail)
        deadline = time.monotonic() + 2.0
        while not launched and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(launched)
        c_ok, _ = mgr.cancel(run_id, reason="stop windows act")
        self.assertTrue(c_ok)
        _, state, t_detail = _wait_terminal(mgr, run_id)
        self.assertEqual(state, "CANCELED", t_detail)

        # 4. Clean rc=0 completes with SUCCEEDED
        class _OkProc(_FakeProc):
            def poll(self):
                self.returncode = 0
                return 0

        mgr_ok = VlaRunManager(cfg, adapter=PartnerAWinActAdapter(process_factory=_OkProc))
        ok2, run2, _ = mgr_ok.start_run("pick candy", timeout_s=5.0, execute=True)
        self.assertTrue(ok2)
        _, state2, detail2 = _wait_terminal(mgr_ok, run2)
        self.assertEqual(state2, "SUCCEEDED", detail2)


if __name__ == "__main__":
    unittest.main()
