"""Launcher discovery: depth limits, filtering, caching and reparse points."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from dock import scanner


def touch(path: Path, content: str = "@echo off\r\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-scan-"))
        self.root = self.tmp / "launchers"
        touch(self.root / "run_alpha.bat")
        touch(self.root / "RUN_UPPER.BAT")
        touch(self.root / "helper_notes.bat")  # no "run" -> ignored
        touch(self.root / "run_not_batch.txt")  # wrong extension -> ignored
        touch(self.root / "sub" / "run_beta.bat")
        touch(self.root / "sub" / "deep" / "run_gamma.bat")
        touch(self.root / "deep" / "level1" / "level2" / "level3" / "run_delta.bat")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rel_paths(self, catalog):
        return sorted(s["relPath"] for f in catalog["folders"] for s in f["scripts"])

    def test_depth_zero_finds_root_only(self):
        catalog = scanner.scan_root(str(self.root), max_depth=0)
        self.assertEqual(catalog["scriptCount"], 2)
        self.assertEqual(
            self.rel_paths(catalog),
            ["RUN_UPPER.BAT", "run_alpha.bat"],
        )
        self.assertEqual(catalog["folderCount"], 1)
        self.assertEqual(catalog["folders"][0]["path"], "")
        self.assertEqual(catalog["folders"][0]["label"], "Root")

    def test_depth_three_and_four(self):
        catalog = scanner.scan_root(str(self.root), max_depth=3)
        paths = self.rel_paths(catalog)
        self.assertIn("sub/run_beta.bat", paths)
        self.assertIn("sub/deep/run_gamma.bat", paths)
        self.assertNotIn("deep/level1/level2/level3/run_delta.bat", paths)
        self.assertNotIn("helper_notes.bat", paths)
        self.assertNotIn("run_not_batch.txt", paths)

        deeper = scanner.scan_root(str(self.root), max_depth=4)
        self.assertIn("deep/level1/level2/level3/run_delta.bat", self.rel_paths(deeper))
        self.assertEqual(deeper["scriptCount"], catalog["scriptCount"] + 1)

    def test_name_and_extension_are_case_insensitive(self):
        catalog = scanner.scan_root(str(self.root), max_depth=3, name_contains="RUN", extension=".BAT")
        self.assertIn("RUN_UPPER.BAT", self.rel_paths(catalog))
        self.assertIn("sub/run_beta.bat", self.rel_paths(catalog))

    def test_custom_needle(self):
        touch(self.root / "start_server.bat")
        catalog = scanner.scan_root(str(self.root), max_depth=0, name_contains="start")
        self.assertEqual(self.rel_paths(catalog), ["start_server.bat"])

    def test_missing_root_returns_warning_catalog(self):
        catalog = scanner.scan_root(str(self.tmp / "nope"), max_depth=3)
        self.assertEqual(catalog["scriptCount"], 0)
        self.assertEqual(catalog["folders"], [])
        self.assertTrue(catalog["warnings"])

    def test_folder_ordering_and_natural_sort(self):
        touch(self.root / "zeta" / "run_10.bat")
        touch(self.root / "zeta" / "run_2.bat")
        touch(self.root / "alpha" / "run_one.bat")
        catalog = scanner.scan_root(str(self.root), max_depth=3)
        folder_paths = [f["path"] for f in catalog["folders"]]
        self.assertEqual(folder_paths[0], "")
        self.assertLess(folder_paths.index("alpha"), folder_paths.index("zeta"))
        zeta = next(f for f in catalog["folders"] if f["path"] == "zeta")
        self.assertEqual([s["filename"] for s in zeta["scripts"]], ["run_2.bat", "run_10.bat"])

    def test_display_name_and_ids(self):
        self.assertEqual(scanner.display_name("run_llama_cpp.bat"), "llama cpp")
        self.assertEqual(scanner.display_name("run_chat-demo.bat"), "chat demo")
        self.assertEqual(scanner.display_name("helper.bat"), "helper")
        self.assertEqual(scanner.display_name("prune.bat"), "prune")
        self.assertEqual(scanner.display_name("run-tp.bat", alias="qwen4-35b-a3b"), "qwen4-35b-a3b · tp")
        self.assertEqual(scanner.display_name("run.bat", alias="qwen4-35b-a3b"), "qwen4-35b-a3b")
        self.assertEqual(scanner.display_name("run-inkling-2-mini-gpu1.bat", alias="inkling-2-mini"), "inkling-2-mini · gpu1")
        self.assertEqual(scanner.display_name("run-inkling-2-mini.bat", alias="inkling-2-mini"), "inkling-2-mini")
        self.assertEqual(scanner.script_id("a/b.bat"), scanner.script_id("A\\B.bat"))
        self.assertNotEqual(scanner.script_id("a/b.bat"), scanner.script_id("a/c.bat"))
        self.assertEqual(len(scanner.script_id("a/b.bat")), 16)

    def test_extract_model_alias_and_composed_names(self):
        touch(
            self.root / "models" / "run-tp.bat",
            '@echo off\r\n'
            ':: --alias "wrong-comment"\r\n'
            'REM --model-id "wrong-rem"\r\n'
            '@REM --model "wrong-at-rem"\r\n'
            'echo Launching --model "wrong-echo"\r\n'
            'basalt serve model.basalt ^\r\n'
            '  --alias "qwen4-35b-a3b" ^\r\n'
            '  --port 11227\r\n',
        )
        touch(
            self.root / "models" / "run-inkling-2-mini-gpu1.bat",
            'ninfer-serve.exe m.ninfer --model-id "inkling-2-mini" --port 11235\r\n',
        )
        touch(
            self.root / "models" / "run-var.bat",
            'python server.py --model "%MODEL_NAME%"\r\n',
        )
        touch(
            self.root / "models" / "run-chat.bat",
            'python server.py --model=chat-demo-7b --port 8088\r\n',
        )
        catalog = scanner.scan_root(str(self.root), max_depth=3)
        models = next(f for f in catalog["folders"] if f["path"] == "models")
        by_file = {s["filename"]: s for s in models["scripts"]}
        self.assertEqual(by_file["run-tp.bat"]["alias"], "qwen4-35b-a3b")
        self.assertEqual(by_file["run-tp.bat"]["name"], "qwen4-35b-a3b · tp")
        self.assertEqual(by_file["run-inkling-2-mini-gpu1.bat"]["name"], "inkling-2-mini · gpu1")
        self.assertIsNone(by_file["run-var.bat"]["alias"])
        self.assertEqual(by_file["run-var.bat"]["name"], "var")
        self.assertEqual(by_file["run-chat.bat"]["name"], "chat-demo-7b · chat")

    def test_enabled_folders_whitelist_and_subfolders(self):
        touch(self.root / "other" / "run_other.bat")
        before = scanner.scan_root(str(self.root), max_depth=3)
        self.assertIsNone(before["enabledFolders"])
        self.assertIn("other/run_other.bat", self.rel_paths(before))

        # Whitelisting "SUB" shows Root + sub + sub/deep, hides other
        catalog = scanner.scan_root(str(self.root), max_depth=3, enabled_folders=["SUB"])
        self.assertNotEqual(before["revision"], catalog["revision"])
        self.assertEqual(
            self.rel_paths(catalog),
            ["RUN_UPPER.BAT", "run_alpha.bat", "sub/deep/run_gamma.bat", "sub/run_beta.bat"],
        )
        self.assertEqual(catalog["scriptCount"], 4)
        self.assertEqual(catalog["folderCount"], 3)
        all_by_path = {f["path"]: f for f in catalog["allFolders"]}
        self.assertTrue(all_by_path[""]["enabled"])
        self.assertFalse(all_by_path[""]["disabled"])
        self.assertTrue(all_by_path["sub"]["enabled"])
        self.assertTrue(all_by_path["sub/deep"]["enabled"])
        self.assertFalse(all_by_path["other"]["enabled"])
        self.assertTrue(all_by_path["other"]["disabled"])

        # Empty whitelist hides all subfolders, keeps Root visible
        empty = scanner.scan_root(str(self.root), max_depth=3, enabled_folders=[])
        self.assertEqual(self.rel_paths(empty), ["RUN_UPPER.BAT", "run_alpha.bat"])
        self.assertEqual(empty["folderCount"], 1)

        # Whitelisting only a nested child shows that child without its parent
        nested = scanner.scan_root(str(self.root), max_depth=3, enabled_folders=["sub/deep"])
        self.assertEqual(self.rel_paths(nested), ["RUN_UPPER.BAT", "run_alpha.bat", "sub/deep/run_gamma.bat"])

    def test_find_script(self):
        catalog = scanner.scan_root(str(self.root), max_depth=3)
        beta = next(s for f in catalog["folders"] for s in f["scripts"] if s["filename"] == "run_beta.bat")
        found = scanner.find_script(catalog, beta["id"])
        self.assertIsNotNone(found)
        self.assertEqual(found["folder"], "sub")
        self.assertEqual(found["relPath"], "sub/run_beta.bat")
        self.assertIsNone(scanner.find_script(catalog, "0" * 16))

    def test_revision_changes_with_tree(self):
        first = scanner.scan_root(str(self.root), max_depth=3)
        touch(self.root / "sub" / "run_new.bat")
        second = scanner.scan_root(str(self.root), max_depth=3)
        self.assertNotEqual(first["revision"], second["revision"])

    def test_directory_junction_is_not_followed(self):
        outside = self.tmp / "outside"
        touch(outside / "run_junction.bat")
        link = self.root / "linked"
        result = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not link.exists():
            self.skipTest(f"cannot create directory junction: {result.stderr or result.stdout}")
        catalog = scanner.scan_root(str(self.root), max_depth=3)
        self.assertNotIn("linked/run_junction.bat", self.rel_paths(catalog))
        self.assertNotIn("run_junction.bat", self.rel_paths(catalog))


class CatalogManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-test-catalog-"))
        self.root = self.tmp / "launchers"
        touch(self.root / "run_alpha.bat")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cache_and_force_rescan(self):
        mgr = scanner.CatalogManager(str(self.root), 3, max_age=3600)
        first = mgr.get()
        touch(self.root / "run_new.bat")
        cached = mgr.get()
        self.assertEqual(cached["revision"], first["revision"])
        self.assertEqual(cached["scriptCount"], 1)
        fresh = mgr.get(force=True)
        self.assertEqual(fresh["scriptCount"], 2)
        self.assertNotEqual(fresh["revision"], first["revision"])

    def test_configure_resets_cache_and_depth(self):
        touch(self.root / "sub" / "run_beta.bat")
        mgr = scanner.CatalogManager(str(self.root), 3, max_age=3600)
        self.assertEqual(mgr.get()["scriptCount"], 2)
        mgr.configure(scan_depth=0)
        shallow = mgr.get()
        self.assertEqual(shallow["scanDepth"], 0)
        self.assertEqual(shallow["scriptCount"], 1)
        other = self.tmp / "other"
        touch(other / "run_other.bat")
        mgr.configure(root=str(other))
        self.assertEqual(mgr.root, str(other))
        self.assertEqual(mgr.get()["scriptCount"], 1)

    def test_configure_enabled_folders(self):
        touch(self.root / "allowed" / "run_ok.bat")
        touch(self.root / "noise" / "run_skip.bat")
        mgr = scanner.CatalogManager(str(self.root), 3, max_age=3600)
        self.assertEqual(mgr.get()["scriptCount"], 3)
        mgr.configure(enabled_folders=["allowed"])
        filtered = mgr.get()
        self.assertEqual(filtered["scriptCount"], 2)
        self.assertEqual(filtered["enabledFolders"], ["allowed"])
        self.assertEqual(len(filtered["allFolders"]), 3)
        mgr.configure(enabled_folders=[])
        self.assertEqual(mgr.get()["scriptCount"], 1)
        mgr.configure(enabled_folders=None)
        self.assertEqual(mgr.get()["scriptCount"], 3)
        self.assertIsNone(mgr.enabled_folders)

    def test_returned_catalog_is_a_shallow_copy(self):
        mgr = scanner.CatalogManager(str(self.root), 3, max_age=3600)
        catalog = mgr.get()
        catalog["warnings"].append("mutated")
        catalog["folders"].clear()
        again = mgr.get()
        self.assertEqual(again["warnings"], [])
        self.assertEqual(again["scriptCount"], 1)


if __name__ == "__main__":
    unittest.main()
