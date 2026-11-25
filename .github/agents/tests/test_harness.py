import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "harness.py"
SPEC = importlib.util.spec_from_file_location("hobl_harness", MODULE)
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run_dir = self.root / "logs"
        self.run_dir.mkdir()
        self.csv = self.root / "HoBL_workload_Windows_20261124_153450.csv"
        self.csv.write_text("test fixture", encoding="utf-8")
        self.scenario = self.root / "scenarios" / "windows" / self.csv.stem
        self.state = {
            "description": "Open Notepad and type a greeting.",
            "stages": list(harness.STAGES),
            "status": "created",
            "next_stage": 0,
            "results": [],
        }
        self.calls = []
        self.pending = []
        self.root_patch = patch.object(harness, "ROOT", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def response(self, status, artifacts=()):
        return {"status": status, "summary": f"Stage is {status}",
                "artifacts": [str(path) for path in artifacts]}

    def fake_cli(self, command, **kwargs):
        self.calls.append(command)
        response = self.pending.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, int):
            kwargs["stderr"].write("simulated CLI failure")
            return subprocess.CompletedProcess(command, response)
        kwargs["stdout"].write("Agent report\n" + harness.MARKER +
                               json.dumps(response) + "\n")
        return subprocess.CompletedProcess(command, 0)

    def execute(self, approve=False):
        with contextlib.redirect_stdout(io.StringIO()):
            return harness.execute(
                self.state, self.run_dir, "copilot", 10, ["write"],
                approve, run=self.fake_cli,
            )

    def checkpoint(self):
        self.pending = [
            self.response("completed", [self.csv]),
            self.response("needs_approval"),
        ]
        self.assertEqual(self.execute(), 2)

    def create_scenario(self):
        self.scenario.mkdir(parents=True)
        for name in ("__init__.py", f"{self.csv.stem}.py", "default_params.py"):
            (self.scenario / name).write_text("", encoding="utf-8")
        (self.scenario / f"{self.csv.stem}.json").write_text("{}", encoding="utf-8")

    def test_pipeline_stops_for_approval_then_passes_artifacts_to_all_stages(self):
        self.checkpoint()
        self.assertEqual(self.state["status"], "awaiting_approval")
        self.assertEqual(len(self.calls), 2)
        report = Path(self.state["approval_report"])
        self.assertIn("Agent report", report.read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "approve-workload"):
            self.execute()
        self.create_scenario()
        self.pending = [self.response("completed", [self.scenario])] + [
            self.response("placeholder") for _ in range(3)
        ]
        self.assertEqual(self.execute(approve=True), 0)
        self.assertEqual(
            [call[call.index("--agent") + 1] for call in self.calls],
            ["SpecGen", "WorkloadGen", "WorkloadGen", "Execute",
             "AnalyseData", "AnalyseTrace"],
        )
        self.assertIn(str(report), self.calls[2][self.calls[2].index("-p") + 1])
        last_prompt = self.calls[-1][self.calls[-1].index("-p") + 1]
        self.assertIn(self.scenario.name, last_prompt)
        self.assertIn("workload_description", last_prompt)
        self.assertEqual(self.calls[0][-2:], ["--allow-tool", "write"])
        outcome = json.loads((self.run_dir / "outcome.json").read_text())
        self.assertEqual(outcome["status"], "completed_with_placeholders")
        self.assertEqual(len(outcome["results"]), 5)
        events = [
            json.loads(line) for line in
            (self.run_dir / "progress.jsonl").read_text().splitlines()
        ]
        self.assertEqual(events[-1]["status"], "completed_with_placeholders")

    def test_cli_failure_stops_and_persists_errors(self):
        self.pending = [17]
        self.assertEqual(self.execute(), 1)
        self.assertEqual(len(self.calls), 1)
        saved = json.loads((self.run_dir / "state.json").read_text())
        self.assertEqual(saved["status"], "failed")
        self.assertIn("17", saved["error"])
        self.assertIn(" ERROR - ", (self.run_dir / "progress.jsonl").read_text())
        self.assertIn("simulated CLI failure",
                      next(self.run_dir.glob("*.stderr.log")).read_text())

    def test_timeout_and_missing_receipt_fail_closed(self):
        for response in (subprocess.TimeoutExpired("copilot", 10), {"bad": "result"}):
            with self.subTest(response=response):
                self.pending = [response]
                self.assertEqual(self.execute(), 1)
                self.assertEqual(self.state["next_stage"], 0)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            harness.receipt("No structured result", "SpecGen")

    def test_workload_cannot_complete_without_approval(self):
        self.create_scenario()
        self.pending = [
            self.response("completed", [self.csv]),
            self.response("completed", [self.scenario]),
        ]
        self.assertEqual(self.execute(), 1)
        self.assertIn("before explicit approval", self.state["error"])
        self.assertEqual(len(self.calls), 2)

    def test_changed_interpretation_can_require_renewed_approval(self):
        self.checkpoint()
        original_report = self.state["approval_report"]
        self.pending = [self.response("needs_approval")]
        self.assertEqual(self.execute(approve=True), 2)
        self.assertNotEqual(self.state["approval_report"], original_report)
        self.assertEqual(self.state["next_stage"], 1)
        self.assertEqual(len(self.state["results"]), 1)

    def test_unvalidated_or_missing_artifacts_fail(self):
        self.pending = [self.response("completed", [self.root / "missing.csv"])]
        self.assertEqual(self.execute(), 1)
        self.assertEqual(self.state["next_stage"], 0)
        self.state = {
            **self.state, "status": "awaiting_approval", "next_stage": 1,
            "results": [{"stage": "SpecGen", **self.response("completed", [self.csv])}],
            "approval_report": str(self.csv),
        }
        self.scenario.mkdir(parents=True)
        self.pending = [self.response("completed", [self.scenario])]
        self.assertEqual(self.execute(approve=True), 1)
        self.assertIn("complete derived scenario", self.state["error"])

    def test_dummy_stage_cannot_claim_completion_or_artifacts(self):
        for response in (
            self.response("completed", [self.csv]),
            self.response("placeholder", [self.csv]),
        ):
            with self.assertRaises(ValueError):
                harness.receipt(harness.MARKER + json.dumps(response), "Execute")

    def test_dry_run_creates_persistent_plan_without_cli(self):
        with patch.object(harness.shutil, "which") as discover, \
                contextlib.redirect_stdout(io.StringIO()):
            code = harness.main([
                "--description", "Open Notepad", "--logs-dir", str(self.run_dir),
                "--dry-run",
            ])
        self.assertEqual(code, 0)
        discover.assert_not_called()
        saved = json.loads(next(self.run_dir.glob("*\\state.json")).read_text())
        self.assertEqual(saved["status"], "dry_run")
        self.assertEqual(saved["stages"], list(harness.STAGES))

    def test_invalid_inputs_and_early_failure(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(harness.main(["--description", " "]), 1)
            self.assertEqual(harness.main([
                "--description", "work", "--approve-workload",
            ]), 1)
        with patch.object(harness.shutil, "which", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(harness.main([
                "--description", "work", "--logs-dir", str(self.run_dir),
            ]), 1)
        saved = json.loads(next(self.run_dir.glob("*\\state.json")).read_text())
        self.assertEqual(saved["status"], "failed")
        self.assertIn("Copilot CLI not found", saved["error"])


if __name__ == "__main__":
    unittest.main()
