"""Validate run-scoped analysis reports and present collected measurements."""

import importlib.util
import json
import sys
from pathlib import Path


def load_helper():
    name = "hobl_factory_workload_analysis"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[1] / "automation_v2" / "tools" / "analyze_workload.py"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ValueError(" ERROR - The shared workload analysis helper is unavailable.")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except (OSError, ImportError):
            del sys.modules[name]
            raise
    return sys.modules[name]


def present_report(report):
    helper = load_helper()
    metrics = [metric for metric in report["metrics"]
               if any(value is not None for value in metric["values"])]
    charts = []
    for metric in metrics if report["counts"]["requested"] >= 5 else []:
        values = [value for value in metric["values"] if value is not None]
        chart = dict(metric, curve=[], observations=[])
        if values:
            q1, q3 = helper.percentile(values, 25), helper.percentile(values, 75)
            iqr = q3 - q1
            chart["curve"] = [[p, helper.percentile(values, p)] for p in range(101)]
            chart["observations"] = [
                {"percentile": 100 * index / (len(values) - 1) if len(values) > 1 else 50,
                 "value": value, "outlier": value < q1 - 1.5 * iqr or value > q3 + 1.5 * iqr}
                for index, value in enumerate(sorted(values))
            ]
        charts.append(chart)
    return {
        "status": report["status"], "workloadStatus": report["workloadStatus"],
        "counts": report["counts"], "tools": report["tools"], "issues": report["issues"],
        "metrics": metrics, "charts": charts,
    }


def read_report(path, result, safe_file):
    path = safe_file(str(path))
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    helper = load_helper()
    helper.validate_result(report)
    context = report["context"]
    results = result if isinstance(result, list) else [result]
    if not results:
        raise ValueError(" ERROR - No executed results were selected for analysis.")
    first = results[0]
    expected = {
        "workload": first["workload"], "profile": first["profile"],
        "planId": first["plan_id"], "scenarioId": first["scenario_id"],
        "iterations": sum(item["iterations"] for item in results),
    }
    if report["kind"] != "analysis" or report["status"] not in {"pass", "partial"}:
        raise ValueError(" ERROR - A completed analysis manifest is required.")
    if any(context.get(key) != value for key, value in expected.items()):
        raise ValueError(" ERROR - Analysis identity does not match the selected executed result.")
    identities = [{key: item[key] for key in
                   ("result_dir", "workload", "profile", "plan_id", "scenario_id", "iterations")}
                  for item in results]
    if len(results) > 1 and context.get("invocations") != identities:
        raise ValueError(" ERROR - Analysis trigger identities do not match the selected factory run.")
    if len(results) == 1 and context.get("invocations") not in (None, identities):
        raise ValueError(" ERROR - Analysis trigger identities do not match the selected factory run.")
    roots = [Path(item["result_dir"]).resolve() for item in results]
    root = roots[0]
    if path.parent != root or Path(report["manifest"]).resolve() != path:
        raise ValueError(" ERROR - Analysis must be stored in the selected result folder.")
    runs = []
    for item, directory in zip(results, roots):
        runs.extend(helper.discover_runs(directory, item["workload"], item["plan_id"],
                                         item["scenario_id"], item["iterations"]))
    if len({run.directory.resolve() for run in runs}) != len(runs):
        raise ValueError(" ERROR - Iteration folders overlap between triggers.")
    expected_counts = {
        "requested": expected["iterations"], "completed": len(runs),
        **{key: sum(run.status == status for run in runs)
           for key, status in (("passed", "PASS"), ("failed", "FAIL"),
                               ("terminated", "TERMINATED"), ("skipped", "SKIPPED"))},
    }
    if report["counts"] != expected_counts:
        raise ValueError(" ERROR - Report iteration outcomes differ from the selected invocation.")
    if not report["tools"] or not set(report["tools"]).issubset(
            {tool for item in results for tool in item["tools"]}):
        raise ValueError(" ERROR - Analysis tool evidence differs from the selected invocation.")
    for run in runs:
        for name in ("hobl.log", "run_info.csv", f".{run.status}"):
            if str(run.directory / name) not in context["sources"]:
                raise ValueError(" ERROR - Analysis is missing this invocation's per-iteration provenance.")
    for key in ("excel", "powerpoint"):
        output = safe_file(report[key])
        if output.parent != root:
            raise ValueError(" ERROR - Report artifacts must remain in the selected result folder.")
    for name in context["sources"]:
        source = Path(name).resolve()
        if source != Path(context["powerCalculationScript"]).resolve() and not any(
                directory in source.parents for directory in roots):
            raise ValueError(" ERROR - Analysis source is outside the selected invocation result folder.")
    helper.verify_hashes(context["sources"])
    helper.verify_hashes(report["outputHashes"])
    return report
