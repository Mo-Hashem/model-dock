"""Configuration loading, validation and token helpers."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from dock import config as C


class TokenTests(unittest.TestCase):
    def test_normalize_and_format(self):
        self.assertEqual(C.normalize_token(" abcd-ef12 3456 "), "ABCDEF123456")
        self.assertEqual(C.normalize_token(None), "")
        self.assertEqual(C.format_token("abcdef1234567890abcd"), "ABCD-EF12-3456-7890-ABCD")

    def test_new_token_shape(self):
        token = C.new_token()
        self.assertRegex(token, r"^[0-9A-F]{4}(-[0-9A-F]{4}){4}$")
        self.assertEqual(C.normalize_token(token), C.normalize_token(token.lower()))


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-config-"))
        self.root = self.tmp / "launchers"
        self.root.mkdir()
        self.path = self.tmp / "config.json"

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def load(self, **overrides):
        return C.load_config(self.path, overrides=overrides)

    def write_raw(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_first_run_creates_config_with_token(self):
        cfg = self.load(root=str(self.root))
        self.assertTrue(cfg["_created"])
        self.assertTrue(self.path.exists())
        self.assertRegex(cfg["auth"]["token"], r"^[0-9A-F]{4}(-[0-9A-F]{4}){4}$")
        self.assertEqual(cfg["port"], 8765)
        self.assertEqual(cfg["scanDepth"], 3)
        self.assertEqual(cfg["vramWarnPercent"], 85)
        self.assertTrue(cfg["auth"]["enabled"])
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["auth"]["token"], cfg["auth"]["token"])
        self.assertNotIn("_path", on_disk)

    def test_second_load_reuses_token_and_cli_overrides_are_runtime_only(self):
        first = self.load(root=str(self.root), port=8801, scanDepth=5, vramWarnPercent=42)
        self.assertEqual(first["port"], 8801)
        second = self.load()
        self.assertFalse(second["_created"])
        self.assertEqual(second["auth"]["token"], first["auth"]["token"])
        # Overrides were for this run only; the file kept its original values.
        self.assertEqual(second["port"], 8801)
        third = self.load(port=8802, scanDepth=1, vramWarnPercent=10)
        self.assertEqual(third["port"], 8802)
        self.assertEqual(third["scanDepth"], 1)
        self.assertEqual(third["vramWarnPercent"], 10)
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["port"], 8801)
        self.assertEqual(on_disk["scanDepth"], 5)

    def test_missing_token_is_generated_and_saved(self):
        self.load(root=str(self.root))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["auth"]["token"] = ""
        self.write_raw(data)
        cfg = self.load()
        self.assertTrue(cfg["auth"]["token"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["auth"]["token"], cfg["auth"]["token"])

    def test_token_is_normalized_on_load(self):
        self.load(root=str(self.root))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["auth"]["token"] = " abcd ef12-3456 7890 abcd "
        self.write_raw(data)
        cfg = self.load()
        self.assertEqual(cfg["auth"]["token"], "ABCD-EF12-3456-7890-ABCD")

    def test_invalid_json_and_non_object(self):
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(C.ConfigError):
            self.load()
        self.write_raw([])
        with self.assertRaises(C.ConfigError):
            self.load()

    def test_root_validation(self):
        with self.assertRaises(C.ConfigError) as ctx:
            self.load(root=str(self.tmp / "missing"))
        self.assertEqual(ctx.exception.field, "root")
        with self.assertRaises(C.ConfigError):
            self.load(root="relative\\path")
        with self.assertRaises(C.ConfigError):
            self.load(root="\\\\server\\share\\launchers")
        with self.assertRaises(C.ConfigError):
            self.load(root="")

    def test_numeric_field_validation(self):
        cases = [
            ({"port": 0}, "port"),
            ({"port": 65536}, "port"),
            ({"port": True}, "port"),
            ({"port": 8765.5}, "port"),
            ({"scanDepth": -1}, "scanDepth"),
            ({"scanDepth": 11}, "scanDepth"),
            ({"scanDepth": "3"}, "scanDepth"),
            ({"vramWarnPercent": -1}, "vramWarnPercent"),
            ({"vramWarnPercent": 101}, "vramWarnPercent"),
            ({"vramWarnPercent": False}, "vramWarnPercent"),
        ]
        for overrides, field in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(C.ConfigError) as ctx:
                    self.load(root=str(self.root), **overrides)
                self.assertEqual(ctx.exception.field, field)

    def test_monitor_interval_validation(self):
        self.load(root=str(self.root))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for value in (0, 11, True, 2.5):
            with self.subTest(value=value):
                data["monitorIntervalSeconds"] = value
                self.write_raw(data)
                with self.assertRaises(C.ConfigError) as ctx:
                    self.load()
                self.assertEqual(ctx.exception.field, "monitorIntervalSeconds")

    def test_extension_and_auth_validation(self):
        self.load(root=str(self.root))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["extension"] = "bat"
        self.write_raw(data)
        with self.assertRaises(C.ConfigError) as ctx:
            self.load()
        self.assertEqual(ctx.exception.field, "extension")

        data["extension"] = ".bat"
        data["auth"]["enabled"] = "yes"
        self.write_raw(data)
        with self.assertRaises(C.ConfigError) as ctx:
            self.load()
        self.assertEqual(ctx.exception.field, "auth.enabled")

        data["auth"]["enabled"] = True
        data["auth"]["token"] = 123
        self.write_raw(data)
        with self.assertRaises(C.ConfigError) as ctx:
            self.load()
        self.assertEqual(ctx.exception.field, "auth.token")

    def test_enabled_folders_validation(self):
        self.load(root=str(self.root))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["enabledFolders"] = None
        self.write_raw(data)
        self.assertIsNone(self.load()["enabledFolders"])

        data["enabledFolders"] = []
        self.write_raw(data)
        self.assertEqual(self.load()["enabledFolders"], [])

        data["enabledFolders"] = ["sub\\nested\\", "SUB/nested", "other", "  "]
        self.write_raw(data)
        cfg = self.load()
        self.assertEqual(cfg["enabledFolders"], ["other", "sub/nested"])

        for bad in (
            "not-a-list",
            [123],
            ["../outside"],
            ["a/../b"],
            ["C:\\Windows"],
            ["/abs"],
            ["."],
        ):
            with self.subTest(bad=bad):
                data["enabledFolders"] = bad
                self.write_raw(data)
                with self.assertRaises(C.ConfigError) as ctx:
                    self.load()
                self.assertEqual(ctx.exception.field, "enabledFolders")

    def test_auth_disabled_override(self):
        cfg = self.load(root=str(self.root), auth_enabled=False)
        self.assertFalse(cfg["auth"]["enabled"])


class ApplySettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-settings-"))
        self.root = self.tmp / "launchers"
        self.root.mkdir()
        self.other = self.tmp / "other"
        self.other.mkdir()
        self.cfg = C.load_config(self.tmp / "config.json", overrides={"root": str(self.root)})

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_allowed_keys_and_changed_list(self):
        new_cfg, changed = C.apply_settings(self.cfg, {"scanDepth": 4, "vramWarnPercent": 60})
        self.assertEqual(set(changed), {"scanDepth", "vramWarnPercent"})
        self.assertEqual(new_cfg["scanDepth"], 4)
        self.assertEqual(new_cfg["vramWarnPercent"], 60)
        # Original config is untouched.
        self.assertEqual(self.cfg["scanDepth"], 3)
        self.assertEqual(self.cfg["vramWarnPercent"], 85)

    def test_noop_returns_no_changes(self):
        new_cfg, changed = C.apply_settings(self.cfg, {"scanDepth": 3, "root": self.cfg["root"]})
        self.assertEqual(changed, [])
        self.assertEqual(new_cfg["root"], self.cfg["root"])

    def test_root_change_to_existing_folder(self):
        new_cfg, changed = C.apply_settings(self.cfg, {"root": str(self.other)})
        self.assertEqual(changed, ["root"])
        self.assertEqual(new_cfg["root"], os.path.normpath(str(self.other)))

    def test_enabled_folders_setting_change_and_noop(self):
        self.assertIsNone(self.cfg["enabledFolders"])
        empty_cfg, changed0 = C.apply_settings(self.cfg, {"enabledFolders": []})
        self.assertEqual(changed0, ["enabledFolders"])
        self.assertEqual(empty_cfg["enabledFolders"], [])
        new_cfg, changed = C.apply_settings(empty_cfg, {"enabledFolders": ["B\\x", "a"]})
        self.assertEqual(changed, ["enabledFolders"])
        self.assertEqual(new_cfg["enabledFolders"], ["a", "B/x"])
        _same, changed2 = C.apply_settings(new_cfg, {"enabledFolders": ["a", "b/x"]})
        self.assertEqual(changed2, [])
        reset_cfg, changed3 = C.apply_settings(new_cfg, {"enabledFolders": None})
        self.assertEqual(changed3, ["enabledFolders"])
        self.assertIsNone(reset_cfg["enabledFolders"])

    def test_unknown_and_invalid_payloads(self):
        with self.assertRaises(C.ConfigError):
            C.apply_settings(self.cfg, {"host": "127.0.0.1"})
        with self.assertRaises(C.ConfigError):
            C.apply_settings(self.cfg, ["scanDepth"])
        with self.assertRaises(C.ConfigError) as ctx:
            C.apply_settings(self.cfg, {"port": 0})
        self.assertEqual(ctx.exception.field, "port")
        with self.assertRaises(C.ConfigError) as ctx:
            C.apply_settings(self.cfg, {"vramWarnPercent": 101})
        self.assertEqual(ctx.exception.field, "vramWarnPercent")


class PublicSettingsTests(unittest.TestCase):
    def test_public_settings_hides_token(self):
        tmp = Path(tempfile.mkdtemp(prefix="dock-test-public-"))
        try:
            root = tmp / "launchers"
            root.mkdir()
            cfg = C.load_config(tmp / "config.json", overrides={"root": str(root)})
            public = C.public_settings(cfg, 8765, ["http://localhost:8765"])
            self.assertEqual(public["activePort"], 8765)
            self.assertEqual(public["urls"], ["http://localhost:8765"])
            self.assertTrue(public["authEnabled"])
            self.assertIsNone(public["enabledFolders"])
            self.assertNotIn("token", json.dumps(public))
            self.assertNotIn("auth", public)
        finally:
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
