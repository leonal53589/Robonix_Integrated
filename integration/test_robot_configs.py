"""Tests for top-level declarative robot configs (`configs/robots/*.yaml`)."""

import os
import tempfile
import unittest
from pathlib import Path

import manage
import run


class TestRobotConfigs(unittest.TestCase):
    def test_station_configs_load_zero_navigation_plugins(self) -> None:
        for role_name, expected_adapter, expected_port in (
            ("station_a_windows", "partner_a_win_act", 8002),
            ("station_b_dual_piper", "partner_b_linux_apxinf", 8000),
        ):
            result = manage.plan_robot_config(role_name)
            self.assertEqual(result["robot_id"], role_name)
            self.assertEqual(set(result["thor"].keys()), {"vla", "peer_comm"})
            self.assertNotIn("classic", result["selected"])
            self.assertNotIn("embodied", result["selected"])
            self.assertNotIn("nav_base", result["selected"])
            self.assertEqual(result["configs"]["vla"]["adapter"], expected_adapter)
            self.assertEqual(result["configs"]["vla"]["policy_port"], expected_port)
            self.assertFalse(result["configs"]["vla"]["allow_execute"])

            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                manage.render(result, out)
                manifest = manage.read(out / "robonix_manifest.yaml")
                self.assertEqual(manifest["name"], role_name)
                names = [entry["name"] for entry in manifest["skill"]]
                self.assertEqual(names, ["peer_comm", "vla"])
                for entry in manifest["skill"]:
                    self.assertTrue((out / entry["path"] / "package_manifest.yaml").is_file())

    def test_mobile_thor_candy_combines_nav_and_vla_safely(self) -> None:
        result = manage.plan_robot_config("mobile_thor_candy")
        self.assertEqual(result["robot_id"], "mobile_thor_candy")
        self.assertIn("nav_base", result["selected"])
        self.assertIn("classic", result["selected"])
        self.assertIn("embodied", result["selected"])
        self.assertIn("vla", result["selected"])
        self.assertIn("peer_comm", result["selected"])
        self.assertEqual(
            list(result["thor"].keys()),
            ["peer_comm", "classic_nav", "embodied_nav", "vla"],
        )
        self.assertFalse(result["configs"]["classic_nav"]["allow_nav2"])
        self.assertFalse(result["configs"]["vla"]["allow_execute"])

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            manage.render(result, out)
            manifest = manage.read(out / "robonix_manifest.yaml")
            for entry in manifest["skill"]:
                self.assertTrue((out / entry["path"] / "package_manifest.yaml").is_file())

    def test_bench_mock_boot_command_via_run_py(self) -> None:
        result = manage.plan_robot_config("bench_mock")
        self.assertEqual(result["configs"]["vla"]["adapter"], "mock")
        old_env = os.environ.get("ROBONIX_ADVERTISE_HOST")
        try:
            os.environ["ROBONIX_ADVERTISE_HOST"] = "127.0.0.1"
            args, _cwd, env = run.command(result, "up")
            self.assertEqual(args[:2], ["rbnx", "boot"])
            self.assertEqual(env["ROBONIX_EXECUTOR_LISTEN"], "127.0.0.1:50061")
            manifest_path = Path(args[3])
            self.assertTrue(manifest_path.is_file())
            manifest = manage.read(manifest_path)
            self.assertEqual(manifest["name"], "bench_mock")
        finally:
            if old_env is None:
                os.environ.pop("ROBONIX_ADVERTISE_HOST", None)
            else:
                os.environ["ROBONIX_ADVERTISE_HOST"] = old_env

    def test_station_b_env_passthrough_and_optional_pilot_render(self) -> None:
        from unittest import mock

        with mock.patch.dict(
            os.environ,
            {
                "PIPER_VLA_ALLOW_EXECUTE": "true",
                "PIPER_VLA_DESKTOP_CONFIG": "/tmp/custom_desktop.json",
                "VLM_BASE_URL": "http://127.0.0.1:9000/v1",
                "VLM_API_KEY": "sk-test-must-not-leak",
                "VLM_MODEL": "qwen-vl",
            },
            clear=False,
        ):
            result = manage.plan_robot_config("station_b_dual_piper")
            self.assertTrue(result["allow_execute"])
            self.assertTrue(result["configs"]["vla"]["allow_execute"])
            self.assertEqual(result["configs"]["vla"]["desktop_config_path"], "/tmp/custom_desktop.json")
            self.assertIn("pilot", result)
            self.assertEqual(result["pilot"]["vlm"]["api_key"], "${VLM_API_KEY}")

            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                manage.render(result, out)
                manifest_text = (out / "robonix_manifest.yaml").read_text(encoding="utf-8")
                plan_text = (out / "plan.json").read_text(encoding="utf-8")
                self.assertNotIn("sk-test-must-not-leak", manifest_text)
                self.assertNotIn("sk-test-must-not-leak", plan_text)
                manifest = manage.read(out / "robonix_manifest.yaml")
                self.assertEqual(manifest["system"]["pilot"]["vlm"]["upstream"], "http://127.0.0.1:9000/v1")
                self.assertEqual(manifest["system"]["pilot"]["vlm"]["api_key"], "${VLM_API_KEY}")

    def test_top_level_allow_execute_false_blocks_string_or_int_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "strict_gate.yaml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "robot_id: strict_station",
                        "allow_motion: false",
                        "allow_execute: false",
                        "plugins: [system, peer_comm, vla]",
                        "skill_config:",
                        "  vla:",
                        '    allow_execute: "true"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            result = manage.plan_robot_config(cfg_path)
            self.assertFalse(result["allow_execute"])
            self.assertFalse(result["configs"]["vla"]["allow_execute"])

            omitted_path = Path(tmp) / "omitted_skill_cfg.yaml"
            omitted_path.write_text(
                "robot_id: strict_omitted\nallow_motion: false\nallow_execute: false\nplugins: [system, peer_comm, vla]\n",
                encoding="utf-8",
            )
            result2 = manage.plan_robot_config(omitted_path)
            self.assertFalse(result2["configs"]["vla"]["allow_execute"])

            # 非 pilot skill 配置中的明文 token/数字 password/环境变量 access_token 均不得明文落盘
            from unittest import mock

            secret_cfg_path = Path(tmp) / "skill_secret.yaml"
            secret_cfg_path.write_text(
                "\n".join(
                    [
                        "robot_id: secret_check",
                        "allow_motion: false",
                        "allow_execute: false",
                        "plugins: [system, peer_comm, vla]",
                        "skill_config:",
                        "  peer_comm:",
                        '    token: "plain-secret-token-xyz"',
                        "    password: 987654321",
                        '    access_token: "${MY_ACCESS_TOKEN:-}"',
                        '    api_tokens: ["list-secret-1", "list-secret-2"]',
                        "    secrets:",
                        '      nested_key: "dict-secret-3"',
                        "    context_window_tokens: 8192",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"MY_ACCESS_TOKEN": "tok-env-secret-999"}, clear=False):
                res_secret = manage.plan_robot_config(secret_cfg_path)
                out_dir = Path(tmp) / "rendered"
                manage.render(res_secret, out_dir)
                manifest_txt = (out_dir / "robonix_manifest.yaml").read_text(encoding="utf-8")
                plan_txt = (out_dir / "plan.json").read_text(encoding="utf-8")
                for leaked in (
                    "plain-secret-token-xyz",
                    "987654321",
                    "tok-env-secret-999",
                    "list-secret-1",
                    "list-secret-2",
                    "dict-secret-3",
                ):
                    self.assertNotIn(leaked, manifest_txt)
                    self.assertNotIn(leaked, plan_txt)
                self.assertIn("***REDACTED***", manifest_txt)
                self.assertIn("${MY_ACCESS_TOKEN}", manifest_txt)
                self.assertIn("8192", manifest_txt)


if __name__ == "__main__":
    unittest.main()
