import tempfile
import unittest
from pathlib import Path

import manage
import run


class Profiles(unittest.TestCase):
    def test_conflicting_owners_and_shared_nav_base(self):
        # classic 和 embodied 共享 nav_base，不再互斥
        shared = manage.plan(manage.discover(), ["classic", "embodied"])
        self.assertIn("nav_base", shared["selected"])
        self.assertEqual(list(shared["thor"]), ["classic_nav", "embodied_nav"])

        # fixed (piper_arm) 与 vla 共用底层双臂硬件，必须互斥
        with self.assertRaisesRegex(ValueError, "conflict"):
            manage.plan(manage.discover(), ["fixed", "vla"])

    def test_invalid_dependency(self):
        with self.assertRaises(ValueError):
            manage.resolve({"a": {"requires": ["b"]}, "b": {"requires": ["a"]}}, ["a"])

    def test_filter_and_relocate(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            for names, expected in [
                (["fixed", "embodied"], ["piper_arm", "embodied_nav"]),
                (["classic", "vla"], ["classic_nav", "vla"]),
                (["embodied"], ["embodied_nav"]),
                (["classic", "embodied", "vla"], ["classic_nav", "embodied_nav", "vla"]),
            ]:
                result = manage.plan(manage.discover(), names)
                manage.render(result, out)
                manifest = manage.read(out / "robonix_manifest.yaml")
                self.assertEqual([s["name"] for s in manifest["skill"]], expected)
                self.assertIn("peer_comm", result["host"])
                self.assertTrue((out / manifest["system"]["soma"]["robot_yaml"]).is_file())
                for entry in manifest["skill"]:
                    self.assertTrue((out / entry["path"] / "package_manifest.yaml").is_file())
                if "classic" in names:
                    self.assertEqual(result["external"]["classic"]["env"]["ENABLE_CONTROL"], "false")
                if "vla" in names:
                    self.assertNotIn("--execute", result["external"]["vla"]["argv"])

    def test_entry_is_selected_and_console_is_read_only(self):
        result = manage.plan(manage.discover(), ["embodied", "fixed"])
        with self.assertRaises(ValueError):
            run.command(result, "classic", "")
        args, cwd, env = run.command(result, "console", "")
        self.assertNotIn("--allow-motion", args)
        self.assertTrue((cwd / args[1]).is_file())
        self.assertEqual(Path(env["NAV_WORKSPACE"]), manage.ROOT / "modules/project_slam")
        self.assertEqual(
            Path(env["LIGHTNAV_TOKEN_PATH"]).parent,
            manage.ROOT / "modules/results/console",
        )
