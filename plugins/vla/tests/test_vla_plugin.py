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

        deadline = time.monotonic() + 2.0
        while policy.calls == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertGreaterEqual(policy.calls, 1)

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
        capture_py = SKILL_ROOT.parents[1] / "modules/SongLing_Arm/piperx_toolkit/capture.py"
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

    def test_p0_default_images_keys_feed_non_black_frames_to_openpi_remote(self) -> None:
        from vla_skill.adapters.base import default_images, default_state, split_bimanual_action
        from vla_skill.config import ensure_songling_paths

        ensure_songling_paths()
        from piperx_toolkit.deploy.openpi_remote import OpenPIRemotePolicy

        front = np.full((64, 64, 3), (255, 0, 0), dtype=np.uint8)
        left_w = np.full((64, 64, 3), (0, 255, 0), dtype=np.uint8)
        right_w = np.full((64, 64, 3), (0, 0, 255), dtype=np.uint8)
        obs = {
            "left_joint_pos": np.full((7,), 0.1, dtype=np.float32),
            "right_joint_pos": np.full((7,), -0.1, dtype=np.float32),
            "front_color": front,
            "left_wrist_color": left_w,
            "right_wrist_color": right_w,
        }
        imgs = default_images(obs)
        self.assertEqual(set(imgs.keys()), {"front", "left_wrist", "right_wrist"})

        policy = OpenPIRemotePolicy.__new__(OpenPIRemotePolicy)
        policy.prompt = "move plate"
        policy.observation_format = "aloha"
        policy.resize = 64
        policy.require_all_cameras = True
        payload = policy.make_observation(imgs, default_state(obs))
        # ALOHA 布局为 CHW (3, H, W)：确认三路图像均非黑且通道精确对应 RGB
        self.assertGreater(int(payload["images"]["cam_high"][0].mean()), 200)
        self.assertEqual(int(payload["images"]["cam_high"][1].mean()), 0)
        self.assertGreater(int(payload["images"]["cam_left_wrist"][1].mean()), 200)
        self.assertGreater(int(payload["images"]["cam_right_wrist"][2].mean()), 200)

        # 短动作和缺失状态严禁静默补 0
        with self.assertRaises(ValueError):
            split_bimanual_action(np.zeros((10,), dtype=np.float32))
        with self.assertRaises(ValueError):
            default_state({"left_joint_pos": np.zeros((7,), dtype=np.float32)})

    def test_p0_fallback_smoother_clamps_after_ema_and_keeps_gripper_unsmoothed(self) -> None:
        from vla_skill.adapters.base import FallbackActionSmoother

        smoother = FallbackActionSmoother(
            max_joint_delta_rad=0.05,
            max_gripper_delta=0.02,
            gripper_min=0.0,
            gripper_max=0.07,
            lowpass_alpha=0.5,
        )
        obs = {
            "left_joint_pos": np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.01], dtype=np.float32),
            "right_joint_pos": np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.06], dtype=np.float32),
        }
        prev = {
            "left": np.array([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.07], dtype=np.float32),
            "right": np.array([-1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float32),
        }
        action = {
            "left": np.array([0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.025], dtype=np.float32),
            "right": np.array([-0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.09], dtype=np.float32),
        }
        out = smoother.filter(action, obs, prev)
        # EMA 后仍须硬限幅在 current +/- 0.05 内
        self.assertLessEqual(abs(float(out["left"][0] - obs["left_joint_pos"][0])), 0.0501)
        self.assertLessEqual(abs(float(out["right"][0] - obs["right_joint_pos"][0])), 0.0501)
        # 夹爪不经 EMA（不受 prev[6]=0.07 拖曳），且硬截断在物理上限 0.07
        self.assertAlmostEqual(float(out["left"][6]), 0.025, places=5)
        self.assertAlmostEqual(float(out["right"][6]), 0.07, places=5)

    def test_p0_server_contract_and_start_joint_diff_block_enable(self) -> None:
        events: list[str] = []

        class _GuardedEnv(_FakeEnv):
            def check_cameras_healthy(self) -> None:
                events.append("cam_ok")

            def validate_action(self, action, action_mode: str = "absolute_joint") -> None:
                events.append("validate")

            def enable_arms(self) -> None:
                events.append("enable_arms")

            def safe_stop(self) -> None:
                events.append("safe_stop")

        class _MetaPolicy(_SlowPolicy):
            def __init__(self, meta: dict, action_val: float = 0.0) -> None:
                super().__init__()
                self._meta = meta
                self._action_val = action_val

            def get_server_metadata(self) -> dict:
                return dict(self._meta)

            def predict(self, images, state) -> np.ndarray:
                out = np.zeros((14,), dtype=np.float32)
                out[0] = self._action_val
                return out

        cfg = VlaSkillConfig(hz=100.0, allow_execute=True, max_start_joint_diff_rad=0.5)

        # 1. 空 metadata 在 execute=True 下必须拦截
        events.clear()
        mgr1 = VlaRunManager(cfg, env_factory=lambda _c, _e: _GuardedEnv(), policy_factory=lambda _c, _p: _MetaPolicy({}))
        ok, rid, _ = mgr1.start_run("pick", max_steps=2, execute=True)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr1, rid)
        self.assertEqual(state, "FAILED", detail)
        self.assertNotIn("enable_arms", events)

        # 2. 错误 joint_unit 必须拦截
        events.clear()
        bad_meta = {"gripper_unit": "meter", "joint_unit": "degree", "action_dim": 14}
        mgr2 = VlaRunManager(cfg, env_factory=lambda _c, _e: _GuardedEnv(), policy_factory=lambda _c, _p: _MetaPolicy(bad_meta))
        ok, rid, _ = mgr2.start_run("pick", max_steps=2, execute=True)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr2, rid)
        self.assertEqual(state, "FAILED", detail)
        self.assertNotIn("enable_arms", events)

        # 3. 首步关节偏差 0.8 rad > 0.5 rad 必须在 enable_arms 前拦截
        events.clear()
        good_meta = {
            "gripper_unit": "meter",
            "joint_unit": "radian",
            "action_dim": 14,
            "action_mode": "absolute_joint",
            "observation_format": "aloha",
            "action_horizon": 50,
        }
        mgr3 = VlaRunManager(
            cfg,
            env_factory=lambda _c, _e: _GuardedEnv(),
            policy_factory=lambda _c, _p: _MetaPolicy(good_meta, action_val=0.8),
        )
        ok, rid, _ = mgr3.start_run("pick", max_steps=2, execute=True)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr3, rid)
        self.assertEqual(state, "FAILED", detail)
        self.assertIn("偏差过大", detail)
        self.assertNotIn("enable_arms", events)

    def test_p0_smoother_failure_and_safe_stop_before_terminal_state(self) -> None:
        # 1. build_smoother 抛异常必须干净转入 FAILED 并释放锁
        class _BrokenSmootherAdapter(MockVlaAdapter):
            def build_smoother(self, config):
                raise RuntimeError("boom smoother")

        cfg = VlaSkillConfig(hz=100.0, allow_execute=False)
        mgr = VlaRunManager(cfg, adapter=_BrokenSmootherAdapter())
        ok, rid, _ = mgr.start_run("pick", max_steps=2, execute=False)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr, rid)
        self.assertEqual(state, "FAILED", detail)
        self.assertIn("boom smoother", detail)
        self.assertTrue(mgr.is_idle())

        # 2. 终态 SUCCEEDED 发布前必须已完成 safe_stop() 和 env.close()
        order: list[str] = []

        class _OrderEnv(_FakeEnv):
            def enable_arms(self) -> None:
                order.append("enable")

            def safe_stop(self) -> None:
                time.sleep(0.03)
                order.append("safe_stop")

            def close(self) -> None:
                order.append("close")
                super().close()

        env = _OrderEnv()
        cfg_exec = VlaSkillConfig(hz=200.0, allow_execute=True)
        mgr2 = VlaRunManager(cfg_exec, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: _SlowPolicy())
        ok2, rid2, _ = mgr2.start_run("pick", max_steps=2, execute=True)
        self.assertTrue(ok2)
        _, state2, detail2 = _wait_terminal(mgr2, rid2)
        self.assertEqual(state2, "SUCCEEDED", detail2)
        self.assertEqual(order, ["enable", "safe_stop", "close"])
        self.assertTrue(env.closed)

    def test_p0_sdk_strict_guards_and_config_validation(self) -> None:
        from vla_skill.adapters import partner_b_linux_apxinf as pb_mod

        # 1. 非法配置组合与参数越界立即拒收
        with self.assertRaises(ValueError):
            VlaSkillConfig(speed_ratio=0)
        with self.assertRaises(ValueError):
            VlaSkillConfig(speed_ratio=101)
        with self.assertRaises(ValueError):
            VlaSkillConfig(chunk_size=10, exec_chunk_size=20)
        with self.assertRaises(ValueError):
            VlaSkillConfig(adapter="partner_b_linux_apxinf", backend="windows_can")
        with self.assertRaises(ValueError):
            VlaSkillConfig.from_dict({"allow_execute": "maybe"})

        # 2. sdk 模式下 build_smoother 发生 ImportError 严禁静默降级为 FallbackActionSmoother
        sdk_cfg = VlaSkillConfig(
            adapter="partner_b_linux_apxinf",
            policy_mode="openpi",
            backend="sdk",
            camera_backend="realsense",
            allow_execute=True,
        )
        with mock.patch.object(pb_mod, "_load_toolkit", side_effect=ImportError("missing toolkit")):
            with self.assertRaisesRegex(RuntimeError, "禁止静默降级"):
                PartnerBLinuxApxinfAdapter().build_smoother(sdk_cfg)

        # 3. require_all_cameras 随当次 execute 参数切换，而非写死看 allow_execute
        captured: list[bool] = []

        def _cap_ctor(**kwargs):
            captured.append(bool(kwargs.get("require_all_cameras")))
            return _SlowPolicy()

        with mock.patch.object(pb_mod, "OpenPIRemotePolicy", _cap_ctor):
            PartnerBLinuxApxinfAdapter().build_policy(sdk_cfg, "pick", execute=False)
            PartnerBLinuxApxinfAdapter().build_policy(sdk_cfg, "pick", execute=True)
        self.assertEqual(captured, [False, True])

        # 4. sdk execute=True 缺少安全接口（如 check_cameras_healthy / safe_stop）必须拒收
        mgr = VlaRunManager(sdk_cfg, env_factory=lambda _c, _e: _FakeEnv(), policy_factory=lambda _c, _p: _SlowPolicy())
        ok, rid, _ = mgr.start_run("pick", max_steps=1, execute=True)
        self.assertTrue(ok)
        _, state, detail = _wait_terminal(mgr, rid)
        self.assertEqual(state, "FAILED", detail)
        self.assertIn("缺少必需安全控制接口", detail)

        # 5. desktop_config_path 不存在时：sdk 必须 fail-fast，mock 可安全跳过
        missing_desktop = "/tmp/definitely_missing_desktop_config_xyz.json"
        sdk_missing = VlaSkillConfig(
            adapter="partner_b_linux_apxinf",
            policy_mode="openpi",
            backend="sdk",
            camera_backend="realsense",
            desktop_config_path=missing_desktop,
        )
        with self.assertRaises(FileNotFoundError):
            PartnerBLinuxApxinfAdapter().build_env(sdk_missing, execute=False)

        mock_missing = VlaSkillConfig(
            adapter="partner_b_linux_apxinf",
            policy_mode="mock",
            backend="mock",
            camera_backend="mock",
            desktop_config_path=missing_desktop,
        )
        env_mock = PartnerBLinuxApxinfAdapter().build_env(mock_missing, execute=False)
        env_mock.close()

    def test_vla_runner_substep_interpolation_executes_exact_substeps(self) -> None:
        recorded: list[np.ndarray] = []

        class _StepRecordEnv(_FakeEnv):
            def step(self, action, action_mode: str = "absolute_joint", return_observation: bool = False) -> None:
                super().step(action, action_mode=action_mode, return_observation=return_observation)
                recorded.append(np.asarray(action["left"], dtype=np.float32).copy())

        class _ConstTargetPolicy(_SlowPolicy):
            def predict(self, images, state) -> np.ndarray:
                out = np.zeros((14,), dtype=np.float32)
                out[0] = 0.05
                out[6] = 0.05
                return out

        env = _StepRecordEnv()
        cfg = VlaSkillConfig(
            hz=30.0,
            interp_substeps=5,
            lowpass_alpha=0.95,
            smooth_actions=False,
            allow_execute=True,
        )
        mgr = VlaRunManager(cfg, env_factory=lambda _c, _e: env, policy_factory=lambda _c, _p: _ConstTargetPolicy())
        ok, rid, detail = mgr.start_run("pick plate", max_steps=2, timeout_s=3.0, execute=True)
        self.assertTrue(ok, detail)
        _, state, term = _wait_terminal(mgr, rid)
        self.assertEqual(state, "SUCCEEDED", term)
        # 2 个主步 × 5 个微步 = 10 次 env.step，第 5 步精确命中 0.05
        self.assertEqual(len(recorded), 10)
        self.assertAlmostEqual(float(recorded[0][0]), 0.01, places=5)
        self.assertAlmostEqual(float(recorded[4][0]), 0.05, places=5)
        self.assertAlmostEqual(float(recorded[4][6]), 0.05, places=5)

    def test_vla_runner_substep_cancel_timeout_guard_step0_and_safe_stop_regressions(self) -> None:
        # 1. B1: 慢 env.step 阻塞期间触发 cancel，必须立即中止剩余 4 微步并返回 CANCELED
        first_entered = threading.Event()
        release_first = threading.Event()
        b1_steps = 0

        class _SlowFirstSubstepEnv(_FakeEnv):
            def step(self, action, action_mode: str = "absolute_joint", return_observation: bool = False) -> None:
                nonlocal b1_steps
                b1_steps += 1
                if b1_steps == 1:
                    first_entered.set()
                    release_first.wait(timeout=2.0)
                    time.sleep(0.11)

        cfg_b1 = VlaSkillConfig(hz=10.0, interp_substeps=5, smooth_actions=False, allow_execute=True)
        mgr_b1 = VlaRunManager(cfg_b1, env_factory=lambda _c, _e: _SlowFirstSubstepEnv(), policy_factory=lambda _c, _p: _SlowPolicy())
        ok, rid, _ = mgr_b1.start_run("pick", max_steps=1, timeout_s=5.0, execute=True)
        self.assertTrue(ok)
        self.assertTrue(first_entered.wait(timeout=2.0))
        c_ok, _ = mgr_b1.cancel(rid, reason="abort during slow substep")
        self.assertTrue(c_ok)
        release_first.set()
        _, state_b1, detail_b1 = _wait_terminal(mgr_b1, rid)
        self.assertEqual(state_b1, "CANCELED", detail_b1)
        self.assertEqual(b1_steps, 1)

        # 2. B2: timeout_s=0.03 在 10 Hz / 5 微步执行期间必须触发 TIMEOUT，绝不跑满 5 步报 SUCCEEDED
        b2_env = _FakeEnv()
        cfg_b2 = VlaSkillConfig(hz=10.0, interp_substeps=5, smooth_actions=False, allow_execute=True)
        mgr_b2 = VlaRunManager(cfg_b2, env_factory=lambda _c, _e: b2_env, policy_factory=lambda _c, _p: _SlowPolicy())
        ok, rid, _ = mgr_b2.start_run("pick", max_steps=1, timeout_s=0.03, execute=True)
        self.assertTrue(ok)
        _, state_b2, detail_b2 = _wait_terminal(mgr_b2, rid)
        self.assertEqual(state_b2, "TIMEOUT", detail_b2)
        self.assertLess(b2_env.step_calls, 5)

        # 3. B4: 第 1 微步后切示教模式，第 2 微步发前 guard 必须拦截
        b4_steps = 0

        class _FlipModeEnv(_FakeEnv):
            def __init__(self) -> None:
                super().__init__()
                self.teaching = False

            def guard_can_accept_motion(self) -> None:
                super().guard_can_accept_motion()
                if self.teaching:
                    raise RuntimeError("arm entered teaching mode")

            def step(self, action, action_mode: str = "absolute_joint", return_observation: bool = False) -> None:
                nonlocal b4_steps
                b4_steps += 1
                self.teaching = True

        cfg_b4 = VlaSkillConfig(hz=30.0, interp_substeps=5, smooth_actions=False, allow_execute=True)
        mgr_b4 = VlaRunManager(cfg_b4, env_factory=lambda _c, _e: _FlipModeEnv(), policy_factory=lambda _c, _p: _SlowPolicy())
        ok, rid, _ = mgr_b4.start_run("pick", max_steps=1, timeout_s=2.0, execute=True)
        self.assertTrue(ok)
        _, state_b4, detail_b4 = _wait_terminal(mgr_b4, rid)
        self.assertEqual(state_b4, "FAILED", detail_b4)
        self.assertIn("teaching", detail_b4)
        self.assertEqual(b4_steps, 1)

        # 4. B7: 预检返回 0.0 通过，使能后正式 step==0 突然跳变 0.8 rad 必须拦截
        class _TwoFacePolicy(_SlowPolicy):
            def predict(self, images, state) -> np.ndarray:
                self.calls += 1
                out = np.zeros((14,), dtype=np.float32)
                if self.calls >= 2:
                    out[0] = 0.8
                return out

        for smooth_flag in (True, False):
            env_b7 = _FakeEnv()
            cfg_b7 = VlaSkillConfig(
                hz=50.0,
                smooth_actions=smooth_flag,
                allow_execute=True,
                max_start_joint_diff_rad=0.5,
            )
            mgr_b7 = VlaRunManager(cfg_b7, env_factory=lambda _c, _e: env_b7, policy_factory=lambda _c, _p: _TwoFacePolicy())
            ok, rid, _ = mgr_b7.start_run("pick", max_steps=1, timeout_s=2.0, execute=True)
            self.assertTrue(ok)
            _, state_b7, detail_b7 = _wait_terminal(mgr_b7, rid)
            self.assertEqual(state_b7, "FAILED", detail_b7)
            self.assertIn("偏差过大", detail_b7)
            self.assertEqual(env_b7.step_calls, 0)

        # 5. B9: safe_stop 返回 False 未确认停稳时绝不报 SUCCEEDED
        class _UnconfirmedStopEnv(_FakeEnv):
            def enable_arms(self) -> None:
                return

            def safe_stop(self) -> bool:
                return False

        cfg_b9 = VlaSkillConfig(hz=100.0, allow_execute=True)
        mgr_b9 = VlaRunManager(cfg_b9, env_factory=lambda _c, _e: _UnconfirmedStopEnv(), policy_factory=lambda _c, _p: _SlowPolicy())
        ok, rid, _ = mgr_b9.start_run("pick", max_steps=1, timeout_s=2.0, execute=True)
        self.assertTrue(ok)
        _, state_b9, detail_b9 = _wait_terminal(mgr_b9, rid)
        self.assertEqual(state_b9, "FAILED", detail_b9)
        self.assertIn("safe_stop unconfirmed", detail_b9)

        # 6. B10: 旧配置仅传 chunk_size=20 兼容默认 exec_chunk_size=15；越界/不支持组合拒收
        compat_cfg = VlaSkillConfig.from_dict({"chunk_size": 20})
        self.assertEqual(compat_cfg.exec_chunk_size, 15)
        self.assertEqual(compat_cfg.prefetch_lead_steps, 6)
        with self.assertRaises(ValueError):
            VlaSkillConfig(interp_substeps=11)
        with self.assertRaises(ValueError):
            VlaSkillConfig(interp_substeps=5, action_mode="absolute_eef")
        with self.assertRaises(ValueError):
            VlaSkillConfig(async_prefetch=True, prefetch_lead_steps=0)
        with self.assertRaises(ValueError):
            VlaSkillConfig(async_prefetch=False, prefetch_lead_steps=0)

        # 7. B1 终审回归: safe_stop() 阻塞期间收到 cancel()，终态必须为 CANCELED 而非 SUCCEEDED
        stop_entered = threading.Event()
        release_stop = threading.Event()

        class _SlowStopEnv(_FakeEnv):
            def enable_arms(self) -> None:
                return

            def safe_stop(self) -> bool:
                stop_entered.set()
                release_stop.wait(timeout=2.0)
                return True

        mgr_stop_cancel = VlaRunManager(
            VlaSkillConfig(hz=200.0, allow_execute=True),
            env_factory=lambda _c, _e: _SlowStopEnv(),
            policy_factory=lambda _c, _p: _SlowPolicy(),
        )
        ok_sc, rid_sc, _ = mgr_stop_cancel.start_run("pick", max_steps=1, timeout_s=3.0, execute=True)
        self.assertTrue(ok_sc)
        self.assertTrue(stop_entered.wait(timeout=2.0))
        c_ok_sc, _ = mgr_stop_cancel.cancel(rid_sc, reason="cancel during safe_stop")
        self.assertTrue(c_ok_sc)
        release_stop.set()
        _, state_sc, detail_sc = _wait_terminal(mgr_stop_cancel, rid_sc)
        self.assertEqual(state_sc, "CANCELED", detail_sc)

    def test_orthogonal_runtime_policy_composition_and_act_wire_contract(self) -> None:
        from vla_skill.adapters import ComposedVlaAdapter
        from vla_skill.config import EXTRA_POLICY_MODES
        from vla_skill.policies import POLICY_REGISTRY, register_policy_factory

        # 1. Cross-platform composition: Linux runtime + ACT policy is now supported cleanly
        cfg_linux_act = VlaSkillConfig(
            adapter="auto",
            runtime="linux",
            policy_mode="act",
            backend="mock",
            camera_backend="mock",
            policy_port=8002,
            observation_format="act",
        )
        adapter_linux_act = select_adapter(cfg_linux_act)
        self.assertIsInstance(adapter_linux_act, ComposedVlaAdapter)
        self.assertEqual(adapter_linux_act.name, "linux+act")

        # 2. Mock runtime + ACT policy sends exact ACT server camera keys (cam_high, ...) & 320x240 CHW
        from vla_skill.config import ensure_songling_paths

        ensure_songling_paths()
        from openpi_client import msgpack_numpy
        from websockets.sync.server import serve

        received = []

        def act_handler(ws):
            ws.send(
                msgpack_numpy.packb(
                    {
                        "model_type": "act",
                        "action_horizon": 50,
                        "action_dim": 14,
                        "joint_unit": "radian",
                        "gripper_unit": "meter",
                        "action_mode": "absolute_joint",
                        "observation_format": "act",
                        "image_size": [240, 320],
                    }
                )
            )
            try:
                for raw in ws:
                    obs = msgpack_numpy.unpackb(raw)
                    received.append(obs)
                    ws.send(msgpack_numpy.packb({"actions": np.zeros((50, 14), dtype=np.float32)}))
            except Exception:
                return

        with serve(act_handler, "127.0.0.1", 0) as server:
            port = server.socket.getsockname()[1]
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            try:
                cfg_mock_act = VlaSkillConfig(
                    adapter="composed",
                    runtime="mock",
                    policy_mode="act",
                    backend="mock",
                    camera_backend="mock",
                    policy_host="127.0.0.1",
                    policy_port=port,
                    observation_format="act",
                    hz=100.0,
                )
                mgr_act = VlaRunManager(cfg_mock_act, adapter=select_adapter(cfg_mock_act))
                ok, rid, detail = mgr_act.start_run("pick", max_steps=2, timeout_s=5.0, execute=False)
                self.assertTrue(ok, detail)
                _, state, detail = _wait_terminal(mgr_act, rid)
                self.assertEqual(state, "SUCCEEDED", detail)
            finally:
                server.shutdown()
                th.join(timeout=2)

        self.assertGreaterEqual(len(received), 1)
        self.assertEqual(
            set(received[0]["images"].keys()),
            {"cam_high", "cam_left_wrist", "cam_right_wrist"},
        )
        for key in ("cam_high", "cam_left_wrist", "cam_right_wrist"):
            self.assertEqual(received[0]["images"][key].shape, (3, 240, 320))

        # 3. Live Windows CAN refuses mock policy
        cfg_win_mock = VlaSkillConfig(
            adapter="partner_a_win_act",
            policy_mode="mock",
            backend="windows_can",
            camera_backend="opencv",
            allow_execute=True,
        )
        win_adapter = PartnerAWinActAdapter(process_factory=lambda *a, **kw: None)
        res = win_adapter.run_live_if_needed(
            cfg_win_mock,
            "pick",
            max_steps=5,
            timeout_s=5.0,
            execute=True,
            cancel_event=threading.Event(),
        )
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "FAILED")

        # 4. Dynamic registration of a new System 1 policy (e.g. 'rua') without touching runtimes
        class _FakeRuaFactory:
            name = "rua"

            def check_ready(self, _cfg):
                return True, "rua stub ready"

            def build_policy(self, _cfg, _prompt, *, execute=False):
                return _SlowPolicy()

        try:
            register_policy_factory("rua", _FakeRuaFactory())
            cfg_rua = VlaSkillConfig.from_dict(
                {"runtime": "mock", "policy_mode": "rua", "backend": "mock", "hz": 100.0}
            )
            adapter_rua = select_adapter(cfg_rua)
            self.assertIsInstance(adapter_rua, ComposedVlaAdapter)
            self.assertEqual(adapter_rua.name, "mock+rua")
            mgr_rua = VlaRunManager(cfg_rua, adapter=adapter_rua)
            ok, rid, detail = mgr_rua.start_run("pick", max_steps=2, timeout_s=5.0, execute=False)
            self.assertTrue(ok, detail)
            _, state, detail = _wait_terminal(mgr_rua, rid)
            self.assertEqual(state, "SUCCEEDED", detail)
        finally:
            POLICY_REGISTRY.pop("rua", None)
            EXTRA_POLICY_MODES.discard("rua")

        # 5. P0/P1 audit regressions:
        #    (a) ACT config defaults observation_format='act' matching serve_act.py
        cfg_act_default = VlaSkillConfig.from_dict({"policy_mode": "act", "runtime": "mock", "backend": "mock"})
        self.assertEqual(cfg_act_default.observation_format, "act")

        #    (b) build_windows_deploy_argv forwards --max-steps, preserves full timeout_s (no premature clamp during homing), and rejects unsupported policies
        cfg_win_steps = VlaSkillConfig(
            adapter="partner_a_win_act",
            policy_mode="act",
            backend="windows_can",
            camera_backend="opencv",
            hz=30.0,
            allow_execute=True,
        )
        argv_steps = build_windows_deploy_argv(
            cfg_win_steps, "pick", execute=True, timeout_s=30.0, max_steps=1
        )
        self.assertIn("--max-steps", argv_steps)
        self.assertEqual(argv_steps[argv_steps.index("--max-steps") + 1], "1")
        dur_val = float(argv_steps[argv_steps.index("--duration") + 1])
        self.assertAlmostEqual(dur_val, 30.0, places=2)

        #    (b2) unconfirmed Windows subprocess termination MUST downgrade to FAILED instead of CANCELED
        class _StubbornProc:
            pid = None
            stdout = None

            def poll(self):
                return None

            def terminate(self):
                return None

            def kill(self):
                return None

            def wait(self, timeout=None):
                return 0

        cancel_ev = threading.Event()
        win_stubborn = PartnerAWinActAdapter(process_factory=lambda *a, **kw: _StubbornProc())
        th_c = threading.Timer(0.05, cancel_ev.set)
        th_c.start()
        try:
            res_st = win_stubborn.run_live_if_needed(
                cfg_win_steps, "pick", max_steps=1, timeout_s=5.0, execute=True, cancel_event=cancel_ev
            )
        finally:
            th_c.cancel()
        self.assertIsNotNone(res_st)
        self.assertEqual(res_st[0], "FAILED")

        try:
            register_policy_factory("rua", _FakeRuaFactory())
            cfg_win_rua = VlaSkillConfig(
                adapter="composed",
                runtime="windows",
                policy_mode="rua",
                backend="windows_can",
                camera_backend="opencv",
                allow_execute=True,
            )
            with self.assertRaises(ValueError):
                build_windows_deploy_argv(cfg_win_rua, "pick", execute=True, timeout_s=10.0)
        finally:
            POLICY_REGISTRY.pop("rua", None)
            EXTRA_POLICY_MODES.discard("rua")

        #    (c) preflight calls policy.reset() so ACT doesn't consume row 1 on step 0
        reset_called = {"count": 0}

        class _ResetTrackingPolicy(_SlowPolicy):
            def get_server_metadata(self):
                return {
                    "gripper_unit": "meter",
                    "joint_unit": "radian",
                    "action_dim": 14,
                    "action_mode": "absolute_joint",
                    "observation_format": "act",
                    "action_horizon": 50,
                }

            def reset(self) -> None:
                reset_called["count"] += 1

        class _ExecEnv(_FakeEnv):
            def enable_arms(self) -> None:
                return

            def check_cameras_healthy(self) -> None:
                return

            def validate_action(self, action, action_mode: str = "absolute_joint") -> None:
                return

            def safe_stop(self) -> bool:
                return True

        mgr_reset = VlaRunManager(
            VlaSkillConfig(hz=200.0, allow_execute=True, observation_format="act"),
            env_factory=lambda _c, _e: _ExecEnv(),
            policy_factory=lambda _c, _p: _ResetTrackingPolicy(),
        )
        ok_r, rid_r, _ = mgr_reset.start_run("pick", max_steps=1, timeout_s=3.0, execute=True)
        self.assertTrue(ok_r)
        _, state_r, detail_r = _wait_terminal(mgr_reset, rid_r)
        self.assertEqual(state_r, "SUCCEEDED", detail_r)
        self.assertEqual(reset_called["count"], 1)


if __name__ == "__main__":
    unittest.main()
