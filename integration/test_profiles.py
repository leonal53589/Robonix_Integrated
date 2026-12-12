import tempfile
import unittest
from pathlib import Path

import manage
import run


class Profiles(unittest.TestCase):
    def test_conflicting_owners(self):
        for pair in (["classic", "embodied"], ["fixed", "vla"]):
            with self.assertRaisesRegex(ValueError, "conflict"):
                manage.plan(manage.discover(), pair)

    def test_invalid_dependency(self):
        with self.assertRaises(ValueError):
            manage.resolve({"a": {"requires": ["b"]}, "b": {"requires": ["a"]}}, ["a"])

    def test_filter_and_relocate(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            for names, expected in [(["fixed", "embodied"], ["piper_arm", "embodied_nav"]),
                                    (["classic", "vla"], ["classic_nav", "vla"]), (["embodied"], ["embodied_nav"])]:
                result = manage.plan(manage.discover(), names)
                manage.render(result, out)
                manifest = manage.read(out / "robonix_manifest.yaml")
                self.assertEqual([s["name"] for s in manifest["skill"]], expected)
                self.assertIn("peer_receiver", result["host"])
                self.assertTrue((out / manifest["system"]["soma"]["robot_yaml"]).is_file())
                for entry in manifest["skill"]:
                    self.assertTrue((out / entry["path"] / "package_manifest.yaml").is_file())
                if "classic" in names:
                    self.assertEqual(result["external"]["classic"]["env"]["ENABLE_CONTROL"], "false")
                    self.assertNotIn("--execute", result["external"]["vla"]["argv"])

    def test_entry_is_selected_and_console_is_read_only(self):
        result = manage.plan(manage.discover(), ["embodied", "fixed"])
        with self.assertRaises(ValueError):
            run.command(result, "classic", "")
        args, cwd, env = run.command(result, "console", "")
        self.assertNotIn("--allow-motion", args)
        self.assertTrue((cwd / args[1]).is_file())
        self.assertEqual(Path(env["NAV_WORKSPACE"]), manage.ROOT / "modules/project_slam")
        self.assertEqual(Path(env["LIGHTNAV_TOKEN_PATH"]).parent,
                         manage.ROOT / "modules/results/console")
