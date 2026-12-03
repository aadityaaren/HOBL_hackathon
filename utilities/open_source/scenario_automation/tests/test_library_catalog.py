# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

import json
from pathlib import Path
import tempfile
import unittest

from utilities.open_source.scenario_automation.library_catalog import (
    build_catalog,
    search,
    table,
    verify,
)


class LibraryCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.root = self.repo / "scenarios" / "windows" / "_library"
        self.root.mkdir(parents=True)

    def library(self, name, actions, platform="windows"):
        folder = self.repo / "scenarios" / platform / "_library" / name
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / (folder.name + ".json")
        source.write_text(json.dumps(actions), encoding="utf-8")
        return folder

    def test_extracts_evidence_not_semantic_approval(self):
        folder = self.library("productivity/prod_word_run", [
            {"type": "Information", "description": "Edit Word doc"},
            {"type": "Set Default", "name": "[text]", "value": "hello"},
            {"type": "Type", "description": "Save document", "text": "\ue009s"},
            {"type": "Click", "file_name": ["word.png"]},
            {"type": "Command", "enabled": False, "command": "ignored"},
        ])
        (folder / "word.png").write_bytes(b"image")
        catalog = build_catalog(self.repo, "windows")
        entry = catalog["entries"][0]
        self.assertEqual(entry["semantic_status"], "requires_source_review")
        self.assertEqual(entry["parameters"][0]["name"], "[text]")
        self.assertNotIn("Command", entry["action_types"])
        self.assertIn("pointer", entry["interaction_methods"])
        self.assertTrue(entry["asset_references"][0]["exists"])
        self.assertIn("word.png", entry["file_hashes"])
        result = search(catalog, "Word")
        self.assertEqual(result["matching_candidates"], 1)
        self.assertEqual(result["candidates"][0]["information"][0]["description"], "Edit Word doc")
        self.assertIn("Edit Word doc", table(catalog))

    def test_nested_relative_and_repository_includes_are_verified(self):
        child = self.library("misc/child", [{"type": "Type", "text": "x"}])
        parent = self.library("productivity/parent", [
            {"type": "Include", "include_path": r"..\..\misc\child"},
            {"type": "Include", "include_path": r"scenarios\windows\_library\misc\child"},
        ])
        catalog = build_catalog(self.repo, "windows")
        path = str(parent.relative_to(self.repo)).replace("/", "\\")
        result = verify(catalog, self.repo, [path])
        self.assertEqual(result["status"], "current")
        self.assertEqual(len(result["dependencies"]), 2)
        self.assertEqual(result["semantic_validation"], "not_performed")
        (child / "new_asset.png").write_bytes(b"added")
        self.assertEqual(verify(catalog, self.repo, [path])["status"], "stale_or_invalid")

    def test_changed_deleted_and_added_files_invalidate_selected_entry(self):
        folder = self.library("action", [{"type": "Type", "text": "x"}])
        image = folder / "image.png"
        image.write_bytes(b"original")
        catalog = build_catalog(self.repo, "windows")
        path = catalog["entries"][0]["path"]
        image.write_bytes(b"changed")
        self.assertEqual(verify(catalog, self.repo, [path])["status"], "stale_or_invalid")
        image.unlink()
        self.assertEqual(verify(catalog, self.repo, [path])["status"], "stale_or_invalid")

    def test_include_cycles_and_escaping_paths_are_rejected(self):
        self.library("first", [{"type": "Include", "include_path": r"..\second"}])
        self.library("second", [{"type": "Include", "include_path": r"..\first"}])
        catalog = build_catalog(self.repo, "windows")
        result = verify(catalog, self.repo, [catalog["entries"][0]["path"]])
        self.assertTrue(any("Cyclic" in e for e in result["errors"]))
        for reference in [r"..\..\outside", r"C:\other\action",
                          r"scenarios\macos\_library\action", "[library]"]:
            with self.subTest(reference=reference):
                folder = self.library("escape", [{"type": "Include", "include_path": reference}])
                catalog = build_catalog(self.repo, "windows")
                path = str(folder.relative_to(self.repo)).replace("/", "\\")
                self.assertEqual(verify(catalog, self.repo, [path])["status"], "stale_or_invalid")

    def test_platform_scope_and_unindexed_library(self):
        self.library("word", [{"type": "Type", "text": "Windows"}])
        self.library("word", [{"type": "Type", "text": "macOS"}], platform="macos")
        catalog = build_catalog(self.repo, "macos")
        self.assertEqual(len(catalog["entries"]), 1)
        self.assertTrue(catalog["entries"][0]["path"].startswith(r"scenarios\macos\_library"))
        result = verify(catalog, self.repo, [r"scenarios\windows\_library\word"])
        self.assertEqual(result["status"], "stale_or_invalid")

    def test_disabled_children_do_not_authorize_libraries_or_parameters(self):
        self.library("disabled", [
            {"type": "If", "enabled": False, "children": [
                {"type": "Include", "include_path": "missing"},
                {"type": "Set Default", "name": "[hidden]", "value": "x"},
            ]},
        ])
        entry = build_catalog(self.repo, "windows")["entries"][0]
        self.assertEqual(entry["includes"], [])
        self.assertEqual(entry["parameters"], [])
        self.assertEqual(entry["errors"], [])

    def test_malformed_library_remains_visible_but_unusable(self):
        folder = self.library("broken", [{"type": "Type", "enabled": "true"}])
        catalog = build_catalog(self.repo, "windows")
        self.assertTrue(catalog["entries"][0]["errors"])
        path = str(folder.relative_to(self.repo)).replace("/", "\\")
        self.assertEqual(verify(catalog, self.repo, [path])["status"], "stale_or_invalid")

    def test_search_is_bounded_and_reports_more_candidates(self):
        for number in range(3):
            self.library(f"word{number}", [{"type": "Information", "description": "Word"}])
        result = search(build_catalog(self.repo, "windows"), "word", limit=1)
        self.assertEqual(result["matching_candidates"], 3)
        self.assertEqual(result["returned"], 1)
        self.assertEqual(len(result["candidates"]), 1)

    def test_search_prioritizes_named_app_over_incidental_behavior_mentions(self):
        self.library("word_open", [{"type": "Information", "description": "Open Word"}])
        self.library("meeting", [{"type": "Type", "description": "Open Word from launch menu"}])
        result = search(build_catalog(self.repo, "windows"), "Word launch", limit=1)
        self.assertTrue(result["candidates"][0]["path"].endswith("word_open"))

    def test_build_is_deterministic_and_does_not_execute_code(self):
        folder = self.library("code", [{"type": "Code", "file_name": ["script.py"]}])
        (folder / "script.py").write_text("raise RuntimeError('must not execute')", encoding="utf-8")
        first = build_catalog(self.repo, "windows")
        self.assertEqual(first, build_catalog(self.repo, "windows"))
        self.assertEqual(first["entries"][0]["interaction_methods"], ["code"])

    def test_table_escapes_cells_and_marks_truncated_evidence(self):
        self.library("table", [
            {"type": "Information", "description": "Word | test\nline"},
            {"type": "Type", "text": "x" * 200},
            {"type": "Type", "text": "\ue009s"},
        ])
        catalog = build_catalog(self.repo, "windows")
        self.assertTrue(catalog["entries"][0]["behavior_evidence"][0]["truncated"])
        self.assertIn(r"Word \| test line", table(catalog))
        self.assertIn(r"\ue009s", table(catalog))


if __name__ == "__main__":
    unittest.main()
