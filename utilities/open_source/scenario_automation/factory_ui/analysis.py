"""Validate run-scoped analysis reports and select the reference workbook metrics."""

import importlib.util
import json
import re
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


POWER_METRICS = {
    "SoC Power": ("soc power",),
    "Memory Power": ("memory power",),
    "Display Power": ("display power",),
    "System Power": ("system power", "total power"),
    "Battery Life": ("battery life", "battery life hrs", "battery_life"),
}
PERF_METRICS = {
    "Office-Outlook-Boot v2": ("office outlook boot v2",),
    "Office-Word-Boot v2": ("office word boot v2",),
    "Office-XL-Boot v2": ("office xl boot v2",),
    "Office-PPT-Boot v2": ("office ppt boot v2",),
    "Edge Launch (First Launch)": ("edge launch first launch", "edge launch"),
    "Edge Page Load": ("edge page load",),
    "Start Launch P50": ("start launch p50",),
    "Start Launch P70": ("start launch p70",),
    "Start Launch P90": ("start launch p90",),
    "File Explorer Launch": ("file explorer launch",),
    "Snipping Tool Overlay Launch Performance": ("snipping tool overlay launch performance",),
    "Type-to-Search P50": ("type to search p50",),
    "Type-to-Search P70": ("type to search p70",),
    "Type-to-Search P90": ("type to search p90",),
    "Search Full Activation P50": ("search full activation p50",),
    "Search Full Activation P70": ("search full activation p70",),
    "Search Full Activation P90": ("search full activation p90",),
    "Explorer Input Delay": ("explorer input delay",),
    "Teams FPS": ("teams fps",),
    "Teams Video Resolution Width": ("teams video resolution width",),
    "Teams Video Resolution Height": ("teams video resolution height",),
}


def metric_name(value):
    value = re.sub(r"\s*\[\d+\]$", "", value)
    value = re.sub(r"^PT_\d+_", "", value, flags=re.I)
    value = re.sub(r"_[0-9a-f]{6,}(?:-[0-9a-f-]+)?$", "", value, flags=re.I)
    value = re.sub(r"^_TIP_\s*", "", value, flags=re.I)
    value = re.sub(r"\s*\((W|ms|hrs|fps|px)\)$", "", value, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def present_report(report):
    helper = load_helper()
    major, used = [], set()
    for group, targets in (("Power calculations", POWER_METRICS), ("Performance metrics", PERF_METRICS)):
        for label, aliases in targets.items():
            matches = [(index, metric) for index, metric in enumerate(report["metrics"])
                       if metric["group"] == group and metric_name(metric["name"]) in aliases]
            if not matches:
                major.append({"label": label, "group": group, "available": False})
            for index, metric in matches:
                used.add(index)
                major.append(dict(metric, label=label, available=True))
    charts = []
    for metric in report["metrics"] if report["counts"]["requested"] >= 5 else []:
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
        "majorMetrics": major, "charts": charts,
        "otherMetricCount": len(report["metrics"]) - len(used),
    }


def read_report(path, result, safe_file):
    path = safe_file(str(path))
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    helper = load_helper()
    helper.validate_result(report)
    context = report["context"]
    expected = {
        "workload": result["workload"], "profile": result["profile"],
        "planId": result["plan_id"], "scenarioId": result["scenario_id"],
        "iterations": result["iterations"],
    }
    if report["kind"] != "analysis" or report["status"] not in {"pass", "partial"}:
        raise ValueError(" ERROR - A completed single-invocation analysis manifest is required.")
    if any(context.get(key) != value for key, value in expected.items()):
        raise ValueError(" ERROR - Analysis identity does not match the selected executed result.")
    root = Path(result["result_dir"]).resolve()
    if path.parent != root or Path(report["manifest"]).resolve() != path:
        raise ValueError(" ERROR - Analysis must be stored in the selected result folder.")
    runs = helper.discover_runs(root, result["workload"], result["plan_id"],
                                result["scenario_id"], result["iterations"])
    expected_counts = {
        "requested": result["iterations"], "completed": len(runs),
        **{key: sum(run.status == status for run in runs)
           for key, status in (("passed", "PASS"), ("failed", "FAIL"),
                               ("terminated", "TERMINATED"), ("skipped", "SKIPPED"))},
    }
    if report["counts"] != expected_counts:
        raise ValueError(" ERROR - Report iteration outcomes differ from the selected invocation.")
    if not report["tools"] or not set(report["tools"]).issubset(result["tools"]):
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
        if source != Path(context["powerCalculationScript"]).resolve() and root not in source.parents:
            raise ValueError(" ERROR - Analysis source is outside the selected invocation result folder.")
    helper.verify_hashes(context["sources"])
    helper.verify_hashes(report["outputHashes"])
    return report
