import contextlib
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


AGENT = Path(__file__).resolve().parents[1] / "SpecGen.agent.md"


class StandaloneSpecGenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        agent = AGENT.read_text(encoding="utf-8")
        blocks = re.findall(r"^```python\n(.*?)^```", agent, re.M | re.S)
        if len(blocks) != 1:
            raise ValueError("Expected one self-contained embedded Python writer")
        cls.code = blocks[0]
        cls.namespace = {"__name__": "specgen_test"}
        exec(compile(cls.code, str(AGENT), "exec"), cls.namespace)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="specgen-csv-test-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "workload.json"
        self.output = self.root / "output.csv"

    def fixture(self, count=4):
        return {
            "workload_name": "HoBL_workload",
            "actions": [
                {
                    "sequence": i,
                    "scenario": "Keyboard fixture" if i == 1 else (
                        "Wait fixture" if i == 3 else ""),
                    "actions": "Wait 10 seconds" if i == 3 else "Press Tab",
                    "inter-action_delay_seconds": 0 if i == 3 else 0.5,
                    "expected_result": "=1+1" if i == 1 else "",
                    "enabled": i != 2,
                    "notes": "+literal reviewer text" if i == 2 else "",
                }
                for i in range(1, count + 1)
            ],
        }

    def write(self, spec, output=None):
        self.source.write_text(json.dumps(spec), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return self.namespace["write_spec"](self.source, output or self.output)

    def read(self):
        with self.output.open(encoding="utf-8-sig", newline="") as saved:
            return list(csv.DictReader(saved, strict=True))

    def test_isolated_standard_library_execution(self):
        writer = self.root / "write_spec.py"
        writer.write_text(self.code, encoding="utf-8")
        self.source.write_text(json.dumps(self.fixture()), encoding="utf-8")
        runner = (
            "import os,runpy,sys\n"
            "allowed=[os.path.realpath(sys.argv[1]),os.path.realpath(sys.base_prefix)]\n"
            "def audit(event,args):\n"
            " if event=='open' and isinstance(args[0],(str,bytes,os.PathLike)):\n"
            "  path=os.path.realpath(os.fsdecode(args[0]))\n"
            "  if not any(os.path.commonpath([path,root])==root for root in allowed):\n"
            "   raise PermissionError('External file dependency: '+path)\n"
            "sys.addaudithook(audit)\n"
            "sys.argv=sys.argv[2:]\n"
            "runpy.run_path(sys.argv[0],run_name='__main__')\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", runner, str(self.root),
             str(writer), str(self.source), str(self.output)],
            cwd=self.root, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertIs(report["Validated"], True)
        self.assertEqual((report["ActionCount"], report["ScenarioCount"]), (4, 2))
        self.assertEqual(report["Platform"], "Windows")
        self.assertRegex(report["WorkloadName"], r"^HoBL_workload_Windows_\d{8}_\d{6}$")
        self.assertGreater(self.output.stat().st_size, 0)
        self.assertEqual(list(self.root.glob(".specgen-*")), [])

    def test_actions_only_csv_contract(self):
        self.write(self.fixture())
        rows = self.read()
        self.assertEqual(list(rows[0]), self.namespace["HEADERS"])
        self.assertEqual(len(rows), 4)
        self.assertEqual([row["sequence"] for row in rows], ["1", "2", "3", "4"])
        self.assertEqual(rows[1]["scenario"], "")
        self.assertEqual(rows[0]["inter-action_delay_seconds"], "0.5")
        self.assertEqual(rows[2]["inter-action_delay_seconds"], "0")
        self.assertEqual(rows[0]["enabled"], "true")
        self.assertEqual(rows[1]["enabled"], "false")
        self.assertEqual(rows[0]["expected_result"], "=1+1")
        self.assertEqual(rows[1]["notes"], "+literal reviewer text")
        self.assertEqual(list(self.root.glob("*.csv")), [self.output])
        self.assertEqual(list(self.root.glob("*.xlsx")), [])
        raw = self.output.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbfsequence,scenario,actions,"))
        self.assertIn(b"\r\n", raw)

    def test_csv_quotes_unicode_and_multiline_reviewer_text_round_trip(self):
        spec = self.fixture()
        literal = '  =1+1, "quoted"\r\nnext\t\u03a9  '
        spec["actions"][0]["expected_result"] = literal
        spec["actions"][0]["notes"] = "comma, quote \" and newline\npreserved"
        self.write(spec)
        rows = self.read()
        self.assertEqual(rows[0]["expected_result"], literal)
        self.assertEqual(rows[0]["notes"], spec["actions"][0]["notes"])
        self.assertEqual(len(rows), 4)

    def test_long_workload_and_explicit_platform(self):
        spec = self.fixture(60)
        spec["platform"] = "macOS"
        report = self.write(spec)
        self.assertEqual(report["ActionCount"], 60)
        self.assertEqual(report["Platform"], "macOS")
        self.assertRegex(report["WorkloadName"], r"^HoBL_workload_macOS_\d{8}_\d{6}$")
        self.assertEqual(len(self.read()), 60)

    def test_keyboard_switch_sequence_and_literal_typing(self):
        instructions = [
            "Hold Alt", "Press Tab", "Press Tab", "Release Alt",
            "Press Ctrl+L", "Type Click the Search box", "Wait 0.5 seconds",
            "Press Command+Shift+S", "Press the Windows key",
        ]
        spec = self.fixture(len(instructions))
        for row, instruction in zip(spec["actions"], instructions):
            row["actions"] = instruction
        self.write(spec)
        self.assertEqual([row["actions"] for row in self.read()], instructions)

    def test_mouse_vague_and_joined_actions_are_rejected(self):
        instructions = [
            "Click the Microsoft Edge window preview titled YouTube",
            "Double-click the Search box", "Right-click the taskbar",
            "Move the mouse to 100, 200", "Scroll the mouse wheel down",
            "Drag the window", "Turn off Automatically save original screenshots",
            "Focus Microsoft Edge", "Press the left mouse button",
            "Press Ctrl+L and click Edge", "Hold Alt then click Edge",
            "Wait 10 seconds and click Edge",
        ]
        for instruction in instructions:
            for enabled in (True, False):
                with self.subTest(instruction=instruction, enabled=enabled):
                    spec = self.fixture()
                    spec["actions"][0].update(actions=instruction, enabled=enabled)
                    with self.assertRaisesRegex(ValueError, "keyboard-only"):
                        self.write(spec)
                    self.assertFalse(self.output.exists())

    def test_library_invocations_require_an_exact_allowlist(self):
        invocation = r"Include scenarios\windows\_library\productivity\prod_word_switchto"
        spec = self.fixture()
        notes = invocation + "\nWord must be pinned to the taskbar."
        spec["actions"][0].update(actions="library", notes=notes)
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            self.write(spec)
        spec["library_actions"] = [invocation]
        self.write(spec)
        rows = self.read()
        self.assertEqual(rows[0]["actions"], "library")
        self.assertEqual(rows[0]["notes"], notes)

    def test_library_reference_must_be_the_exact_first_notes_line(self):
        invocation = r"Include scenarios\windows\_library\productivity\prod_word_switchto"
        for notes in [
            "", "Word must be pinned.", invocation + "_unverified",
            invocation + " and click Edge", "Prerequisite\n" + invocation,
            " " + invocation, invocation + " ",
        ]:
            for enabled in (True, False):
                with self.subTest(notes=notes, enabled=enabled):
                    spec = self.fixture()
                    spec["library_actions"] = [invocation]
                    spec["actions"][0].update(actions="library", notes=notes, enabled=enabled)
                    with self.assertRaisesRegex(ValueError, "allowlisted"):
                        self.write(spec)
                    self.assertFalse(self.output.exists())

    def test_multiple_library_rows_keep_their_own_references(self):
        invocations = [
            r"Include scenarios\windows\_library\productivity\prod_word_switchto",
            r"Include scenarios\windows\_library\productivity\prod_word_open",
        ]
        spec = self.fixture()
        spec["library_actions"] = invocations
        for action, invocation in zip(spec["actions"], invocations):
            action.update(actions="library", notes=invocation + "\r\nReviewer context.")
        self.write(spec)
        rows = self.read()
        self.assertEqual([row["actions"] for row in rows[:2]], ["library", "library"])
        self.assertEqual([row["notes"] for row in rows[:2]],
                         [invocation + "\r\nReviewer context." for invocation in invocations])

    def test_library_exception_does_not_allow_explicit_mouse_actions(self):
        invocation = r"Include scenarios\windows\_library\productivity\prod_word_switchto"
        for allowlist, instruction in [
            ([invocation], "Click the Edge preview"),
            ([invocation], invocation),
            ([invocation], invocation + "_unverified"),
            ([invocation], "Library"),
            (["Click the Edge preview"], "Click the Edge preview"),
            (invocation, invocation),
        ]:
            with self.subTest(allowlist=allowlist, instruction=instruction):
                spec = self.fixture()
                spec["library_actions"] = allowlist
                spec["actions"][0]["actions"] = instruction
                with self.assertRaises(ValueError):
                    self.write(spec)
                self.assertFalse(self.output.exists())

    def test_csv_text_is_not_limited_to_excel_cells(self):
        spec = self.fixture()
        spec["actions"][0]["notes"] = "x" * 150000
        self.write(spec)
        self.assertEqual(self.read()[0]["notes"], spec["actions"][0]["notes"])

    def test_removed_scenario_metadata_is_rejected(self):
        spec = self.fixture()
        spec["scenario_fields"] = {"description": "Previously valid metadata"}
        with self.assertRaisesRegex(ValueError, "Actions-only CSV"):
            self.write(spec)
        self.assertFalse(self.output.exists())

    def test_platform_name_is_filename_safe_without_changing_metadata(self):
        spec = self.fixture()
        spec["platform"] = " Example OS / Test:*? "
        report = self.write(spec)
        self.assertEqual(report["Platform"], spec["platform"])
        self.assertRegex(
            report["WorkloadName"], r"^HoBL_workload_Example_OS_Test__\d{8}_\d{6}$")

    def test_existing_output_is_unchanged(self):
        self.output.write_bytes(b"existing user file")
        with self.assertRaisesRegex(FileExistsError, "Refusing to overwrite"):
            self.write(self.fixture())
        self.assertEqual(self.output.read_bytes(), b"existing user file")
        self.assertEqual(list(self.root.glob(".specgen-*")), [])

    def test_output_collision_at_publish_is_unchanged(self):
        original = self.namespace["validate"]

        def race(path, rows):
            original(path, rows)
            self.output.write_bytes(b"concurrent user file")

        self.namespace["validate"] = race
        try:
            with self.assertRaises(FileExistsError):
                self.write(self.fixture())
        finally:
            self.namespace["validate"] = original
        self.assertEqual(self.output.read_bytes(), b"concurrent user file")
        self.assertEqual(list(self.root.glob(".specgen-*")), [])

    def test_corrupted_csv_does_not_publish(self):
        original = self.namespace["validate"]

        def corrupt(path, rows):
            Path(path).write_text("wrong,headers\n", encoding="utf-8")
            original(path, rows)

        self.namespace["validate"] = corrupt
        try:
            with self.assertRaisesRegex(ValueError, "failed validation"):
                self.write(self.fixture())
        finally:
            self.namespace["validate"] = original
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.root.glob(".specgen-*")), [])

    def test_invalid_inputs_are_rejected_without_output(self):
        mutations = [
            lambda s: s.update(actions=[]),
            lambda s: s.update(actions={}),
            lambda s: s["actions"][1].update(sequence=8),
            lambda s: s["actions"][0].update(sequence=True),
            lambda s: s["actions"][0].update(enabled="TRUE"),
            lambda s: s["actions"][0].update(enabled=1),
            lambda s: s["actions"][0].update(scenario=" "),
            lambda s: s["actions"][0].pop("scenario"),
            lambda s: s["actions"][0].update(actions="Press Tab\nPress Enter"),
            lambda s: s["actions"][0].update(actions=" "),
            lambda s: s["actions"][0].update(notes="\0"),
            lambda s: s["actions"][0].update({"inter-action_delay_seconds": -1}),
            lambda s: s["actions"][0].update({"inter-action_delay_seconds": "1"}),
            lambda s: s["actions"][0].update({"inter-action_delay_seconds": True}),
            lambda s: s["actions"][0].update({"inter-action_delay_seconds": float("nan")}),
            lambda s: s["actions"][0].update({"inter-action_delay_seconds": float("inf")}),
            lambda s: s["actions"][0].pop("inter-action_delay_seconds"),
            lambda s: s.update(platform=""),
            lambda s: s.update(workload_name="wrong"),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                spec = deepcopy(self.fixture())
                mutate(spec)
                output = self.root / ("invalid-%d.csv" % i)
                with self.assertRaises(ValueError):
                    self.write(spec, output)
                self.assertFalse(output.exists())
                self.assertEqual(list(self.root.glob(".specgen-*")), [])

    def test_nested_output_directory_is_created(self):
        output = self.root / "new directory" / "spec.csv"
        result = self.write(self.fixture(), output)
        self.assertTrue(output.is_file())
        self.assertIs(result["Validated"], True)

    def test_rejects_non_csv_extension(self):
        with self.assertRaisesRegex(ValueError, "Output must end in .csv"):
            self.write(self.fixture(), self.root / "spec.xlsx")


if __name__ == "__main__":
    unittest.main()
