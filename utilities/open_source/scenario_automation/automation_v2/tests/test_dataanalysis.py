import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from openpyxl import load_workbook
from pptx import Presentation

from utilities.open_source.scenario_automation.automation_v2.tools.analyze_workload import (
    analyze,
    compare,
    summarize,
    validate_result,
)


class DataanalysisTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.script = self.root / "power calculation.py"
        self.script.write_text(
            "import csv\n"
            "def calculate_power(path, device):\n"
            "    with open(path) as stream:\n"
            "        rails = {row[0]: float(row[1]) for row in csv.reader(stream)}\n"
            "    return rails.get('pm_emi_soc', 0) * 2, rails.get('pm_emi_system', 0), None, None\n",
            encoding="utf-8",
        )
        for number in range(6):
            self.make_run(number)

    def make_run(self, number, plan_id=41, scenario_id=51, root=None, scale=1):
        directory = (root or self.root) / f"sample_{number:03d}"
        directory.mkdir()
        (directory / "hobl.log").write_text(
            f"DEBUG File - global : dashboard_plan_id = {plan_id}\n"
            f"DEBUG Override - global : dashboard_scenario_id = {scenario_id}\n"
            "DEBUG Override - global : iterations = 6\n"
            "DEBUG Override - global : tools = power_light perf_utc\n"
            "DEBUG File - global : dut_type = Heracles\n",
            encoding="utf-8",
        )
        with (directory / "hobl.log").open("a", encoding="utf-8") as stream:
            stream.write(
                "DEBUG Resolved - global : run_type = Perf\n"
                "DEBUG Resolved - global : dut_architecture = arm64\n"
                "DEBUG Resolved - global : typing_delay = 200\n"
                "DEBUG Resolved - global : collection = 1\n"
                "DEBUG Resolved - global : training = 0\n"
                "DEBUG Resolved - power_light : providers = power_light.wprp\n"
                "DEBUG Resolved - perf_utc : providers = perf_utc.wprp\n"
                "DEBUG Resolved - perf_utc : cm = 1\n"
            )
        (directory / "run_info.csv").write_text(
            "Scenario,sample\n", encoding="utf-8"
        )
        (directory / ".PASS").touch()
        power = directory / "power_light"
        power.mkdir()
        (power / "sample_power_light.csv").write_text(
            f"pm_emi_soc,{(number + 1) * scale}\npm_emi_system,{(number + 10) * scale}\n", encoding="utf-8"
        )
        performance = directory / "perf_utc"
        performance.mkdir()
        (performance / "sample_PerfUtcMetrics.csv").write_text(
            f"Duration,Metric\n{(number + 1) * scale},launch\n{(number + 101) * scale},launch\n",
            encoding="utf-8",
        )
        return directory

    def run_analysis(self, **overrides):
        options = {
            "root": self.root, "workload": "sample", "plan_id": 41,
            "scenario_id": 51, "iterations": 6, "power_script": self.script,
            "profile": "DUT",
        }
        options.update(overrides)
        return analyze(**options)

    def candidate_runs(self):
        root = self.root / "candidate"
        root.mkdir()
        for number in range(6):
            self.make_run(number, plan_id=42, scenario_id=52, root=root, scale=2)
        return root

    def candidate_analysis(self, root, **overrides):
        return self.run_analysis(root=root, plan_id=42, scenario_id=52, **overrides)

    def workbook_rows(self, path):
        workbook = load_workbook(path, data_only=True)
        self.addCleanup(workbook.close)
        return workbook, {
            row[0]: row for row in workbook["Metrics"].iter_rows(values_only=True)
            if row[0]
        }

    def test_six_iterations_produce_exact_excel_statistics_and_percentile_slides(self):
        self.make_run(999, plan_id=999)
        result = self.run_analysis()
        self.assertEqual(result["status"], "pass")
        validate_result(result)
        self.assertEqual(result["kind"], "analysis")
        self.assertEqual(result["counts"], {
            "requested": 6, "completed": 6, "passed": 6, "failed": 0, "terminated": 0, "skipped": 0,
        })
        self.assertEqual(result["workloadStatus"], "pass")
        self.assertEqual(result["metrics"][0]["validSamples"], 6)
        workbook, rows = self.workbook_rows(result["excel"])
        self.assertEqual(rows["metric"], (
            "metric", "it1", "it2", "it3", "it4", "it5", "it6", "P50", "P70", "P90", "CoV"
        ))
        rail = rows["pm_emi_soc (W)"]
        self.assertEqual(rail[1:10], (1, 2, 3, 4, 5, 6, 3.5, 4.5, 5.5))
        self.assertAlmostEqual(rail[10], math.sqrt(35 / 12) / 3.5)
        self.assertEqual(rows["SoC Power (W)"][1:7], (2, 4, 6, 8, 10, 12))
        self.assertNotIn("Memory Power (W)", rows)
        self.assertEqual(rows["launch [1] (ms)"][1:7], (1, 2, 3, 4, 5, 6))
        self.assertEqual(rows["launch [2] (ms)"][1:7], (101, 102, 103, 104, 105, 106))
        self.assertEqual(workbook["Sources"].max_row, 7)
        self.assertIn("Summary", workbook.sheetnames)
        self.assertEqual(workbook["Summary"]["B7"].value, 6)
        slides = Presentation(result["powerpoint"]).slides
        self.assertEqual(len(slides), result["metricCount"] + 1)
        chart = next(shape.chart for shape in slides[1].shapes if shape.has_chart)
        self.assertEqual([series.name for series in chart.series][-3:], ["P50", "P70", "P90"])
        self.assertEqual(len(chart.series[0].values), 101)
        self.assertEqual(chart.series[0].values[70], 4.5)
        self.assertEqual(self.run_analysis(), result)
        self.assertEqual(len(list(self.root.glob("*.xlsx"))), 1)

    def test_multiple_triggers_pool_individual_iterations_and_preserve_provenance(self):
        invocations = []
        for number in range(6):
            log = self.root / f"sample_{number:03d}" / "hobl.log"
            log.write_text(log.read_text().replace("dashboard_plan_id = 41", f"dashboard_plan_id = {41 + number}")
                           .replace("iterations = 6", "iterations = 1"), encoding="utf-8")
            invocations.append({
                "result_dir": str(self.root), "workload": "sample", "profile": "DUT",
                "plan_id": 41 + number, "scenario_id": 51, "iterations": 1,
            })
        result = self.run_analysis(invocations=invocations)
        validate_result(result)
        self.assertEqual(result["context"]["invocations"], invocations)
        self.assertEqual(result["counts"]["completed"], 6)
        workbook, rows = self.workbook_rows(result["excel"])
        self.assertEqual(rows["pm_emi_soc (W)"][1:10], (1, 2, 3, 4, 5, 6, 3.5, 4.5, 5.5))
        self.assertEqual(workbook["Sources"].max_row, 7)
        self.assertEqual(len(Presentation(result["powerpoint"]).slides), result["metricCount"] + 1)
        self.assertEqual(self.run_analysis(invocations=invocations), result)
        short = self.run_analysis(iterations=4, invocations=invocations[:4])
        self.assertEqual(short["counts"]["requested"], 4)
        self.assertTrue(all(metric["P50"] is None for metric in short["metrics"]))
        self.assertFalse(any(shape.has_chart for slide in Presentation(short["powerpoint"]).slides
                             for shape in slide.shapes))
        cli = subprocess.run([
            sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "tools" / "analyze_workload.py"),
            "--invocations-json", json.dumps(invocations), "--power-calculation-script", str(self.script),
        ], text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(cli.stdout)["context"]["invocations"], invocations)

        with self.assertRaisesRegex(ValueError, "identities"):
            self.run_analysis(invocations=[invocations[0]] * 6)
        log = self.root / "sample_005" / "hobl.log"
        log.write_text(log.read_text().replace("typing_delay = 200", "typing_delay = 300"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Measurement settings differ"):
            self.run_analysis(invocations=invocations)

    def test_invalid_iteration_counts_are_rejected(self):
        for count in (0, -1, True):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "positive integer"):
                self.run_analysis(iterations=count)
        self.assertFalse(list(self.root.glob("*.xlsx")))

    def test_short_runs_have_iteration_values_only_and_five_runs_have_plots(self):
        for count in (1, 4, 5):
            with self.subTest(count=count):
                root = self.root / f"count_{count}"
                root.mkdir()
                for number in range(count):
                    directory = self.make_run(number, root=root)
                    log = directory / "hobl.log"
                    log.write_text(log.read_text().replace("iterations = 6", f"iterations = {count}"))
                result = self.run_analysis(root=root, iterations=count)
                validate_result(result)
                self.assertEqual(result["status"], "pass")
                workbook, rows = self.workbook_rows(result["excel"])
                columns = count + (5 if count >= 5 else 1)
                self.assertEqual(workbook["Metrics"].max_column, columns)
                self.assertEqual(rows["pm_emi_soc (W)"][1:count + 1], tuple(range(1, count + 1)))
                slides = Presentation(result["powerpoint"]).slides
                charts = [shape for slide in slides for shape in slide.shapes if shape.has_chart]
                self.assertEqual(len(charts), result["metricCount"] if count >= 5 else 0)
                if count < 5:
                    self.assertFalse(any(result["metrics"][0][key] is not None
                                         for key in ("P50", "P70", "P90", "CoV")))
                    self.assertNotIn("P50", rows["metric"])
                else:
                    self.assertEqual(rows["metric"][-4:], ("P50", "P70", "P90", "CoV"))

    def test_performance_only_runs_do_not_require_power_calculations(self):
        for directory in sorted(self.root.glob("sample_*")):
            (directory / "power_light" / "sample_power_light.csv").unlink()
            log = directory / "hobl.log"
            log.write_text(log.read_text().replace("power_light perf_utc", "perf_utc"))
        result = self.run_analysis(power_script=None)
        self.assertEqual(result["status"], "pass")
        _, rows = self.workbook_rows(result["excel"])
        self.assertNotIn("Power rails", rows)
        self.assertIn("Performance metrics", rows)

    def test_bom_and_header_are_normalized_before_calling_power_script(self):
        for directory in sorted(self.root.glob("sample_*")):
            path = directory / "power_light" / "sample_power_light.csv"
            path.write_text("rail,value\n" + path.read_text(), encoding="utf-8-sig")
        result = self.run_analysis()
        _, rows = self.workbook_rows(result["excel"])
        self.assertEqual(rows["SoC Power (W)"][1:7], (2, 4, 6, 8, 10, 12))

    def test_command_line_reports_partial_output_with_nonzero_exit(self):
        helper = Path(__file__).resolve().parents[1] / "tools" / "analyze_workload.py"
        arguments = [
            sys.executable, "-B", str(helper), "--result-dir", str(self.root),
            "--workload", "sample", "--plan-id", "41", "--scenario-id", "51",
            "--iterations", "6", "--power-calculation-script", str(self.script),
        ]
        completed = subprocess.run(arguments, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "pass")
        (self.root / "sample_002" / "perf_utc" / "sample_PerfUtcMetrics.csv").unlink()
        completed = subprocess.run(arguments, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(Path(result["excel"]).is_file())
        self.assertTrue(Path(result["powerpoint"]).is_file())
        self.assertIn(" ERROR - ", completed.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows Task Scheduler uses Windows PowerShell")
    def test_windows_powershell_process_wrapper_preserves_spaced_arguments(self):
        automation = Path(__file__).resolve().parents[1]
        environment = dict(os.environ)
        environment.update({
            "HOBL_ANALYSIS_LIBRARY": str(automation / "lib" / "dataanalysis.ps1"),
            "HOBL_ANALYSIS_PYTHON": sys.executable,
            "HOBL_ANALYSIS_ARGUMENTS": json.dumps([
                str(automation / "tools" / "analyze_workload.py"),
                "--result-dir", str(self.root), "--workload", "sample",
                "--plan-id", "41", "--scenario-id", "51", "--iterations", "6",
                "--power-calculation-script", str(self.script),
            ]),
        })
        command = (
            "$ErrorActionPreference = 'Stop'; "
            ". $env:HOBL_ANALYSIS_LIBRARY; "
            "$arguments = $env:HOBL_ANALYSIS_ARGUMENTS | ConvertFrom-Json; "
            "$code = Invoke-HoblDataAnalysisProcess "
            "-PythonPath $env:HOBL_ANALYSIS_PYTHON -Arguments $arguments "
            "-Log { param($message) Write-Host $message }; exit $code"
        )
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            env=environment, capture_output=True, text=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(list(self.root.glob("*.xlsx"))), 1)
        self.assertEqual(len(list(self.root.glob("*.pptx"))), 1)

    def test_missing_metric_preserves_iteration_column_and_marks_partial(self):
        path = self.root / "sample_002" / "perf_utc" / "sample_PerfUtcMetrics.csv"
        path.unlink()
        result = self.run_analysis()
        self.assertEqual(result["status"], "partial")
        _, rows = self.workbook_rows(result["excel"])
        self.assertEqual(rows["launch [1] (ms)"][1:7], (1, 2, None, 4, 5, 6))
        self.assertEqual(rows["launch [1] (ms)"][7], 4)
        self.assertTrue(any("it3" in issue for issue in result["issues"]))

    def test_retry_or_incomplete_iteration_mapping_is_rejected(self):
        self.make_run(6)
        with self.assertRaisesRegex(ValueError, "found 7"):
            self.run_analysis()
        self.assertFalse(list(self.root.glob("*.xlsx")))

    def test_running_runs_and_ambiguous_sources_are_rejected(self):
        running = self.root / "sample_000" / ".RUNNING"
        running.touch()
        with self.assertRaisesRegex(ValueError, "still active"):
            self.run_analysis()
        running.unlink()
        (self.root / "sample_000" / "duplicate_power_light.csv").write_text(
            "pm_emi_soc,3\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "Multiple power_light"):
            self.run_analysis()

    def test_nonfinite_data_is_rejected_and_zero_mean_cov_is_unavailable(self):
        path = self.root / "sample_000" / "perf_utc" / "sample_PerfUtcMetrics.csv"
        path.write_text("metric,duration\nlaunch,nan\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Nonfinite"):
            self.run_analysis()
        self.assertEqual(summarize([0, 0, None]), [0, 0, 0, None])

    def test_missing_rail_is_not_zero_filled_by_calculation_script(self):
        path = self.root / "sample_000" / "power_light" / "sample_power_light.csv"
        path.write_text("pm_emi_system,10\n", encoding="utf-8")
        result = self.run_analysis()
        self.assertEqual(result["status"], "partial")
        _, rows = self.workbook_rows(result["excel"])
        self.assertIsNone(rows["SoC Power (W)"][1])
        self.assertTrue(any("pm_emi_soc" in issue for issue in result["issues"]))

    def test_alias_files_formula_like_names_and_existing_reports_are_preserved(self):
        for directory in sorted(self.root.glob("sample_*")):
            path = directory / "perf_utc" / "sample_PerfUtcMetrics.csv"
            path.rename(directory / "sample_perfMetric.csv")
            with (directory / "sample_perfMetric.csv").open("a", encoding="utf-8") as stream:
                stream.write("1,=dangerous_formula()\n")
        result = self.run_analysis()
        workbook, rows = self.workbook_rows(result["excel"])
        self.assertIn("=dangerous_formula() (ms)", rows)
        cell = next(cell for row in workbook["Metrics"] for cell in row[:1]
                    if cell.value == "=dangerous_formula() (ms)")
        self.assertEqual(cell.data_type, "s")
        original_excel = Path(result["excel"]).read_bytes()
        Path(result["powerpoint"]).write_bytes(b"changed by another user")
        second = self.run_analysis()
        self.assertNotEqual(second["excel"], result["excel"])
        self.assertEqual(Path(result["excel"]).read_bytes(), original_excel)
        self.assertTrue(Path(second["excel"]).stem.endswith("_2"))
        manifest = Path(second["excel"]).with_suffix(".json")
        self.assertEqual(json.loads(manifest.read_text())["status"], "pass")

    def test_explicit_comparison_has_exact_deltas_and_editable_overlaid_curves(self):
        baseline = self.run_analysis()
        candidate = self.candidate_analysis(self.candidate_runs())
        original = Path(baseline["manifest"]).read_bytes()
        result = compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        validate_result(result)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["kind"], "comparison")
        rail = next(row for row in result["metrics"] if row["name"] == "pm_emi_soc")
        self.assertEqual(rail["deltas"]["P50"], {"absolute": 3.5, "percent": 100})
        self.assertEqual(rail["deltas"]["P70"], {"absolute": 4.5, "percent": 100})
        self.assertEqual(rail["deltas"]["P90"], {"absolute": 5.5, "percent": 100})
        self.assertEqual(rail["direction"], "increase")
        self.assertEqual(rail["CoVDeltaPercentagePoints"], 0)
        workbook = load_workbook(result["excel"], data_only=True)
        self.addCleanup(workbook.close)
        self.assertEqual(workbook.sheetnames, ["Summary", "Comparison", "Sources", "Notes"])
        row = next(row for row in workbook["Comparison"].iter_rows(values_only=True)
                   if row[0] == "pm_emi_soc")
        self.assertEqual(row[2:8], ("6/6", "6/6", 3.5, 7, 3.5, 100))
        slides = Presentation(result["powerpoint"]).slides
        self.assertEqual(len(slides), result["metricCount"] + 1)
        chart = next(shape.chart for shape in slides[1].shapes if shape.has_chart)
        curves = [series for series in chart.series if "curve" in series.name]
        self.assertEqual(len(curves), 2)
        self.assertEqual(curves[0].values[70], 4.5)
        self.assertEqual(curves[1].values[70], 9)
        self.assertEqual(compare(Path(baseline["manifest"]), Path(candidate["manifest"])), result)
        self.assertEqual(Path(baseline["manifest"]).read_bytes(), original)
        helper = Path(__file__).resolve().parents[1] / "tools" / "analyze_workload.py"
        completed = subprocess.run([
            sys.executable, "-B", str(helper), "--baseline-manifest", baseline["manifest"],
            "--candidate-manifest", candidate["manifest"],
        ], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), result)

    def test_comparison_preserves_missing_samples_and_unmatched_metrics(self):
        baseline = self.run_analysis()
        root = self.candidate_runs()
        (root / "sample_002" / "power_light" / "sample_power_light.csv").write_text(
            "pm_emi_system,24\n", encoding="utf-8"
        )
        for directory in root.glob("sample_*"):
            with (directory / "perf_utc" / "sample_PerfUtcMetrics.csv").open("a", encoding="utf-8") as stream:
                stream.write("99,new metric\n")
        candidate = self.candidate_analysis(root)
        result = compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        self.assertEqual(result["status"], "partial")
        rail = next(row for row in result["metrics"] if row["name"] == "pm_emi_soc")
        self.assertEqual(rail["baseline"]["validSamples"], 6)
        self.assertEqual(rail["candidate"]["validSamples"], 5)
        self.assertIsNone(rail["candidate"]["values"][2])
        extra = next(row for row in result["metrics"] if row["name"] == "new metric")
        self.assertIsNone(extra["baseline"])
        self.assertIsNone(extra["deltas"]["P50"]["absolute"])
        self.assertEqual(extra["direction"], "unavailable")

    def test_comparison_blocks_different_collection_settings_and_calculations(self):
        baseline = self.run_analysis()
        root = self.candidate_runs()
        for directory in root.glob("sample_*"):
            path = directory / "hobl.log"
            path.write_text(path.read_text().replace("cm = 1", "cm = 0"), encoding="utf-8")
        candidate = self.candidate_analysis(root)
        with self.assertRaisesRegex(ValueError, "Measurement settings differ"):
            compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        for directory in root.glob("sample_[0-9][0-9][0-9]"):
            path = directory / "hobl.log"
            path.write_text(path.read_text().replace("cm = 0", "cm = 1"), encoding="utf-8")
        other_script = self.root / "different calculation.py"
        other_script.write_text(self.script.read_text() + "\n# Alternate provenance\n", encoding="utf-8")
        candidate = self.candidate_analysis(root, power_script=other_script)
        with self.assertRaisesRegex(ValueError, "calculation provenance"):
            compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        for directory in root.glob("sample_[0-9][0-9][0-9]"):
            path = directory / "hobl.log"
            path.write_text(path.read_text().replace("power_light perf_utc", "power_light"), encoding="utf-8")
            (directory / "perf_utc" / "sample_PerfUtcMetrics.csv").unlink()
        candidate = self.candidate_analysis(root)
        with self.assertRaisesRegex(ValueError, "Measurement tools differ"):
            compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        self.assertFalse(list(root.glob("*comparison*")))

    def test_device_profile_and_architecture_differences_are_disclosed_not_ranked(self):
        baseline = self.run_analysis()
        root = self.candidate_runs()
        for directory in root.glob("sample_*"):
            path = directory / "hobl.log"
            path.write_text(path.read_text().replace("architecture = arm64", "architecture = x64"), encoding="utf-8")
        candidate = self.candidate_analysis(root, profile="DUT-B")
        result = compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any("Different architectures" in issue for issue in result["issues"]))
        self.assertTrue(any("Different profiles" in issue for issue in result["issues"]))

    def test_comparison_zero_baselines_and_unknown_settings_are_not_fabricated(self):
        for directory in self.root.glob("sample_*"):
            (directory / "power_light" / "sample_power_light.csv").write_text(
                "pm_emi_soc,0\npm_emi_system,0\n", encoding="utf-8"
            )
        baseline = self.run_analysis(profile="")
        root = self.candidate_runs()
        for directory in root.glob("sample_*"):
            path = directory / "hobl.log"
            path.write_text(path.read_text().replace(
                "DEBUG Resolved - global : training = 0\n", ""
            ), encoding="utf-8")
        candidate = self.candidate_analysis(root)
        result = compare(Path(baseline["manifest"]), Path(candidate["manifest"]))
        self.assertEqual(result["status"], "partial")
        rail = next(row for row in result["metrics"] if row["name"] == "pm_emi_soc")
        self.assertEqual(rail["deltas"]["P50"]["absolute"], 7)
        self.assertIsNone(rail["deltas"]["P50"]["percent"])
        self.assertTrue(any("global:training" in issue for issue in result["issues"]))
        self.assertTrue(any("profile metadata" in issue for issue in result["issues"]))
        json.dumps(result, allow_nan=False)

    def test_comparison_rejects_tampered_sources_units_legacy_and_same_invocation(self):
        baseline = self.run_analysis()
        root = self.candidate_runs()
        candidate = self.candidate_analysis(root)
        with self.assertRaisesRegex(ValueError, "distinct invocations"):
            compare(Path(baseline["manifest"]), Path(baseline["manifest"]))
        legacy = self.root / "legacy.json"
        legacy.write_text('{"status":"pass"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "versioned manifests"):
            compare(legacy, Path(candidate["manifest"]))
        candidate["metrics"][0]["unit"] = "mW"
        manifest = Path(candidate["manifest"])
        original = manifest.read_bytes()
        manifest.write_text(json.dumps(candidate), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Units differ"):
            compare(Path(baseline["manifest"]), manifest)
        manifest.write_bytes(original)
        (root / "sample_000" / "power_light" / "sample_power_light.csv").write_text(
            "pm_emi_soc,999\npm_emi_system,20\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "Provenance hash mismatch"):
            compare(Path(baseline["manifest"]), manifest)
        self.assertFalse(list(root.glob("*comparison*")))

    def test_schema_rejects_inconsistent_counts_and_cli_errors_emit_structured_json(self):
        result = self.run_analysis()
        calculation_hash = result["context"]["powerCalculationSha256"]
        result["context"]["powerCalculationSha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "provenance does not match"):
            validate_result(result)
        result["context"]["powerCalculationSha256"] = calculation_hash
        result["counts"]["completed"] = 5
        with self.assertRaisesRegex(ValueError, "do not add up"):
            validate_result(result)
        helper = Path(__file__).resolve().parents[1] / "tools" / "analyze_workload.py"
        for arguments in (
                [], ["--iterations", "invalid"],
                ["--result-dir", str(self.root), "--workload", "sample", "--plan-id", "41",
                 "--scenario-id", "51", "--iterations", "-1"],
                ["--baseline-manifest", result["manifest"]],
                ["--check-dependencies", "--result-dir", str(self.root)]):
            completed = subprocess.run(
                [sys.executable, "-B", str(helper), *arguments],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(completed.returncode, 1, completed.stderr)
            blocked = json.loads(completed.stdout)
            validate_result(blocked)
            self.assertEqual(blocked["status"], "blocked")
            self.assertIsNone(blocked["excel"])
            self.assertIn(" ERROR - ", completed.stderr)

    def test_calculation_script_output_does_not_corrupt_cli_json(self):
        self.script.write_text("print('calculation notice')\n" + self.script.read_text(), encoding="utf-8")
        helper = Path(__file__).resolve().parents[1] / "tools" / "analyze_workload.py"
        completed = subprocess.run([
            sys.executable, "-B", str(helper), "--result-dir", str(self.root),
            "--workload", "sample", "--plan-id", "41", "--scenario-id", "51",
            "--iterations", "6", "--power-calculation-script", str(self.script),
        ], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        validate_result(json.loads(completed.stdout))
        self.assertIn("calculation notice", completed.stderr)

    def test_actual_battery_capacity_and_teams_units_are_preserved(self):
        for directory in sorted(self.root.glob("sample_*")):
            (directory / "Config.csv").write_text(
                "Battery Total Designed Capacity (Wh),64\n", encoding="utf-8")
            (directory / "teams_call_health_info_rollup.csv").write_text(
                "Video Sent frame rate,29.5 fps\nVideo Sent Resolution,960 x 540 px\n", encoding="utf-8")
        result = self.run_analysis()
        self.assertEqual(result["status"], "pass")
        metrics = {m["name"]: m for m in result["metrics"]}
        self.assertEqual(metrics["Battery Life"]["unit"], "hrs")
        self.assertEqual(metrics["Battery Life"]["values"], [64 / value for value in range(10, 16)])
        self.assertEqual(metrics["teams_fps"]["unit"], "fps")
        self.assertEqual(metrics["teams_fps"]["values"], [29.5] * 6)
        self.assertEqual(metrics["teams_video_resolution_width"]["unit"], "px")
        self.assertEqual(metrics["teams_video_resolution_height"]["values"], [540] * 6)
        self.assertTrue(any(name.endswith("Config.csv") for name in result["context"]["sources"]))
        self.assertTrue(any(name.endswith("teams_call_health_info_rollup.csv") for name in result["context"]["sources"]))

    def test_bundled_power_script_is_default_and_custom_override_still_wins(self):
        from utilities.power_calculation import calculate_power

        default = self.run_analysis(power_script=None)
        self.assertEqual(default["status"], "pass")
        self.assertEqual(Path(default["context"]["powerCalculationScript"]).name, "power_calculation.py")
        soc = next(metric for metric in default["metrics"] if metric["name"] == "SoC Power")
        self.assertEqual(soc["values"], [1, 2, 3, 4, 5, 6])
        custom = self.run_analysis()
        self.assertEqual(custom["context"]["powerCalculationScript"], str(self.script))
        self.assertEqual(next(metric for metric in custom["metrics"] if metric["name"] == "SoC Power")["values"],
                         [2, 4, 6, 8, 10, 12])
        with self.assertRaises(FileNotFoundError):
            self.run_analysis(power_script=self.root / "missing_custom.py")

        rails = self.root / "device_rails.csv"
        for device, content, expected in (
            ("Pantherlake", "pm_emi_cpu_a,2\npm_emi_cpu_b,3\npm_emi_system_bat,10\n"
             "pm_emi_memory_vdd2h,1\npm_emi_display_backlight,2\npm_emi_display_3p3v_panel,0.5\n",
             (5, 10, 1, 2.5)),
            ("Cadmus", "pm_emi_sys_1a,4\npm_emi_sys_1b,6\npm_emi_lpddr_vdd2h_1p08v,1\n"
             "pm_emi_sys,12\npm_emi_display_bklt,2\npm_emi_display_panel_3p3v,0.5\n",
             (7.68, 12, 1, 2.5)),
            ("Heracles", "pm_emi_soc,3\npm_emi_system,7\n", (3, 7, None, None)),
        ):
            with self.subTest(device=device):
                rails.write_text(content, encoding="utf-8")
                result = calculate_power(rails, device)
                for actual, value in zip(result, expected):
                    if value is None:
                        self.assertIsNone(actual)
                    else:
                        self.assertAlmostEqual(actual, value)
        rails.write_text("pm_emi_system,7\n", encoding="utf-8")
        self.assertEqual(calculate_power(rails, "Heracles"), (None, 7, None, None))
        with self.assertRaisesRegex(ValueError, "Unknown device"):
            calculate_power(rails, "unsupported")
        for content in ("pm_emi_soc,3\npm_emi_soc,4\n", "pm_emi_soc,nan\n"):
            rails.write_text(content, encoding="utf-8")
            with self.assertRaises(ValueError):
                calculate_power(rails, "Heracles")


if __name__ == "__main__":
    unittest.main()
