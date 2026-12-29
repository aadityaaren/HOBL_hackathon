"""Analyze completed workload results or compare two explicitly selected analyses."""

import argparse
import csv
import hashlib
import json
import logging
import math
import re
import runpy
import statistics
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


LOGGER = logging.getLogger(__name__)
PARAMETER = re.compile(
    r"(?:File|Override|Resolved) - global\s*:\s*"
    r"(dashboard_plan_id|dashboard_scenario_id|iterations|tools|dut_type|"
    r"run_type|dut_architecture|typing_delay|collection|training)\s*=\s*(.*)$"
)
TOOL_PARAMETER = re.compile(
    r"(?:File|Override|Resolved) - (power_light|perf_utc|etl_trace)\s*:\s*"
    r"(providers|cm|filemode)\s*=\s*(.*)$"
)
GROUPS = ("Power rails", "Power calculations", "Performance metrics")
SCHEMA_VERSION = 1
COUNT_FIELDS = ("requested", "completed", "passed", "failed", "terminated", "skipped")
RESULT_FIELDS = {
    "schemaVersion", "kind", "status", "workloadStatus", "context", "counts",
    "tools", "metricCount", "metrics", "issues", "excel", "powerpoint",
    "manifest", "outputHashes",
}
DEFAULT_POWER_CALCULATION_SCRIPT = Path(__file__).resolve().parents[5] / "utilities" / "power_calculation.py"


@dataclass
class Run:
    directory: Path
    status: str
    parameters: dict[str, str]
    tools: set[str]


@dataclass
class Metric:
    group: str
    name: str
    unit: str
    values: list[Optional[float]]


def percentile(values: list[float], percentage: int) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentage / 100
    lower = math.floor(position)
    upper = math.ceil(position)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize(values: list[Optional[float]]) -> list[Optional[float]]:
    present = [value for value in values if value is not None]
    if not present:
        return [None, None, None, None]
    mean = statistics.mean(present)
    cov = statistics.pstdev(present) / abs(mean) if mean != 0 else None
    return [percentile(present, p) for p in (50, 70, 90)] + [cov]


def result_record(kind: str, context: dict, issues: Optional[list[str]] = None) -> dict:
    requested = context.get("iterations")
    if type(requested) is not int or requested < 0:
        requested = None
    return {
        "schemaVersion": SCHEMA_VERSION, "kind": kind, "status": "blocked",
        "workloadStatus": "unknown", "context": context,
        "counts": {key: requested if key == "requested" else None
                   for key in COUNT_FIELDS},
        "tools": [], "metricCount": 0, "metrics": [], "issues": issues or [],
        "excel": None, "powerpoint": None, "manifest": None, "outputHashes": {},
    }


def metric_record(metric: Metric) -> dict:
    return {
        "group": metric.group, "name": metric.name, "unit": metric.unit,
        "values": metric.values,
        "validSamples": sum(value is not None for value in metric.values),
        "requestedSamples": len(metric.values),
        **dict(zip(("P50", "P70", "P90", "CoV"),
                   summarize(metric.values) if len(metric.values) >= 5 else [None] * 4)),
    }


def validate_metric(record: dict) -> None:
    required = {"group", "name", "unit", "values", "validSamples", "requestedSamples",
                "P50", "P70", "P90", "CoV"}
    if not isinstance(record, dict) or set(record) != required:
        raise ValueError("Invalid metric schema.")
    if (record["group"] not in GROUPS or
            not all(isinstance(record[key], str) and record[key] for key in ("name", "unit"))):
        raise ValueError("Invalid metric identity or unit.")
    values = record["values"]
    if (not isinstance(values, list) or
            any(value is not None and (type(value) not in (int, float) or
                                      not math.isfinite(value)) for value in values)):
        raise ValueError("Metric values must be finite numbers or null.")
    if (type(record["requestedSamples"]) is not int or
            type(record["validSamples"]) is not int or
            record["requestedSamples"] != len(values) or
            record["validSamples"] != sum(value is not None for value in values)):
        raise ValueError("Metric sample counts do not match its values.")
    expected_stats = summarize(values) if len(values) >= 5 else [None] * 4
    if [record[key] for key in ("P50", "P70", "P90", "CoV")] != expected_stats:
        raise ValueError("Metric statistics do not match its values.")
    if any(record[key] is not None and type(record[key]) not in (int, float)
           for key in ("P50", "P70", "P90", "CoV")):
        raise ValueError("Metric statistics must be numeric or null.")


def validate_result(result: dict) -> None:
    if not isinstance(result, dict) or set(result) != RESULT_FIELDS:
        raise ValueError("Invalid analysis result fields.")
    if type(result["schemaVersion"]) is not int or result["schemaVersion"] != SCHEMA_VERSION:
        raise ValueError("Unsupported analysis schemaVersion; reanalyze existing sources without overwriting reports.")
    if result["kind"] not in ("analysis", "comparison", "dependencies"):
        raise ValueError("Invalid analysis result kind.")
    if result["status"] not in ("pass", "partial", "blocked", "skipped"):
        raise ValueError("Invalid analysis result status.")
    if result["workloadStatus"] not in ("pass", "fail", "terminated", "skipped", "unknown"):
        raise ValueError("Invalid workload status.")
    if not isinstance(result["context"], dict):
        raise ValueError("Result context must be an object.")
    counts = result["counts"]
    if (not isinstance(counts, dict) or set(counts) != set(COUNT_FIELDS) or
            any(value is not None and (type(value) is not int or value < 0)
                for value in counts.values())):
        raise ValueError("Invalid iteration counts.")
    outcomes = [counts[key] for key in COUNT_FIELDS[2:]]
    if all(value is not None for value in outcomes) and sum(outcomes) != counts["completed"]:
        raise ValueError("Iteration outcomes do not add up to completed count.")
    for key in ("tools", "issues"):
        if not isinstance(result[key], list) or not all(isinstance(value, str) for value in result[key]):
            raise ValueError(f"{key} must be a string array.")
    if result["status"] in ("partial", "blocked") and not result["issues"]:
        raise ValueError("Partial or blocked results require explicit issues.")
    if result["status"] == "pass" and result["issues"]:
        raise ValueError("A pass result cannot hide data-quality issues.")
    if (not isinstance(result["metrics"], list) or type(result["metricCount"]) is not int or
            result["metricCount"] != len(result["metrics"])):
        raise ValueError("Metric count does not match the result.")
    for metric in result["metrics"]:
        if result["kind"] == "comparison":
            validate_comparison_metric(metric)
        else:
            validate_metric(metric)
            if metric["requestedSamples"] != counts["requested"]:
                raise ValueError("Metric iteration count does not match the invocation.")
    if not isinstance(result["outputHashes"], dict):
        raise ValueError("Output hashes must be an object.")
    for key in ("excel", "powerpoint", "manifest"):
        if result[key] is not None and (not isinstance(result[key], str) or
                                        not Path(result[key]).is_absolute()):
            raise ValueError(f"{key} must be an absolute path or null.")
    if result["status"] in ("pass", "partial") and result["kind"] != "dependencies":
        if not result["metrics"] or not all(result[key] for key in ("excel", "powerpoint", "manifest")):
            raise ValueError("Completed reports require metrics and all three artifact paths.")
        expected = {result["excel"], result["powerpoint"]}
        if set(result["outputHashes"]) != expected:
            raise ValueError("Report output hashes do not match the artifact paths.")
        context = result["context"]
        required_context = {
            "workload", "profile", "planId", "scenarioId", "iterations", "deviceName",
            "measurementSettings", "powerCalculationScript", "powerCalculationSha256",
            "analyzerSha256", "sources",
        }
        if not required_context.issubset(context):
            raise ValueError("Completed reports require invocation and measurement provenance.")
        if (not isinstance(context["workload"], str) or
                not re.fullmatch(r"[a-zA-Z0-9_]+", context["workload"]) or
                any(type(context[key]) is not int or context[key] < 1 for key in ("planId", "scenarioId")) or
                type(context["iterations"]) is not int or context["iterations"] < 1 or
                context["iterations"] != counts["requested"] or
                any(counts[key] is None for key in COUNT_FIELDS) or
                counts["completed"] != counts["requested"]):
            raise ValueError("Invalid completed-invocation identity or iteration counts.")
        if ((context["profile"] is not None and not isinstance(context["profile"], str)) or
                not isinstance(context["deviceName"], str) or
                not isinstance(context["measurementSettings"], dict) or
                not all(isinstance(key, str) and isinstance(value, str)
                        for key, value in context["measurementSettings"].items())):
            raise ValueError("Invalid profile, device or measurement settings.")
        invocations = context.get("invocations")
        if invocations is not None:
            if (not isinstance(invocations, list) or not invocations or
                    any(not isinstance(item, dict) or set(item) != {
                        "result_dir", "workload", "profile", "plan_id", "scenario_id", "iterations"
                    } for item in invocations)):
                raise ValueError("Invalid grouped invocation provenance.")
            if (any(item["workload"] != context["workload"] or
                    item["profile"] != context["profile"] or
                    not isinstance(item["result_dir"], str) or
                    not Path(item["result_dir"]).is_absolute() or
                    any(type(item[key]) is not int or item[key] < 1
                        for key in ("plan_id", "scenario_id", "iterations"))
                    for item in invocations) or
                    sum(item["iterations"] for item in invocations) != counts["requested"] or
                    len({(item["plan_id"], item["scenario_id"]) for item in invocations}) != len(invocations) or
                    (invocations[0]["plan_id"], invocations[0]["scenario_id"]) !=
                    (context["planId"], context["scenarioId"])):
                raise ValueError("Grouped invocation identities or counts do not match the report.")
        for hashes in (context["sources"], result["outputHashes"]):
            if (not isinstance(hashes, dict) or
                    not all(isinstance(name, str) and Path(name).is_absolute() and
                            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                            for name, value in hashes.items())):
                raise ValueError("Invalid provenance hash mapping.")
        script = context["powerCalculationScript"]
        if (not isinstance(script, str) or
                (script and (not Path(script).is_absolute() or
                             context["sources"].get(script) != context["powerCalculationSha256"])) or
                (not script and context["powerCalculationSha256"] is not None)):
            raise ValueError("Power-calculation provenance does not match the recorded source hash.")
        if any(metric["group"] == GROUPS[1] for metric in result["metrics"]) and not script:
            raise ValueError("Calculated power requires recorded script provenance.")
        if not isinstance(context["analyzerSha256"], str) or not re.fullmatch(
                r"[0-9a-f]{64}", context["analyzerSha256"]):
            raise ValueError("Invalid analyzer provenance hash.")
        identities = [(metric["group"], metric["name"]) for metric in result["metrics"]]
        if len(set(identities)) != len(identities):
            raise ValueError("Duplicate metric identities in the result.")
        if result["tools"] != sorted(set(result["tools"])) or not set(result["tools"]).issubset(
                {"power_light", "perf_utc"}):
            raise ValueError("Invalid measurement-tool evidence.")
        if result["kind"] == "comparison":
            baseline = context.get("baseline")
            if not isinstance(baseline, dict) or type(baseline.get("iterations")) is not int:
                raise ValueError("Comparison baseline identity is missing.")
            for metric in result["metrics"]:
                for role, requested in (("baseline", baseline["iterations"]),
                                        ("candidate", counts["requested"])):
                    if metric[role] and metric[role]["requestedSamples"] != requested:
                        raise ValueError("Comparison sample counts do not match the selected invocations.")
    json.dumps(result, allow_nan=False)


def verify_hashes(hashes: dict[str, str]) -> None:
    for name, expected in hashes.items():
        path = Path(name)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Provenance hash mismatch or missing file: {path}")


def output_paths(root: Path, stem: str, context: dict) -> tuple[Path, Path, Path, Optional[dict]]:
    for suffix in range(1, 10000):
        name = stem if suffix == 1 else f"{stem}_{suffix}"
        manifest, excel, powerpoint = (root / f"{name}{extension}"
                                       for extension in (".json", ".xlsx", ".pptx"))
        if manifest.exists():
            previous = json.loads(manifest.read_text(encoding="utf-8"))
            if (previous.get("schemaVersion") == SCHEMA_VERSION and
                    previous.get("context") == context and
                    previous.get("manifest") == str(manifest) and
                    excel.is_file() and powerpoint.is_file() and
                    previous.get("outputHashes") == {
                        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in (excel, powerpoint)
                    }):
                validate_result(previous)
                return manifest, excel, powerpoint, previous
        if not any(path.exists() for path in (manifest, excel, powerpoint)):
            return manifest, excel, powerpoint, None
    raise ValueError("No unused analysis output name remains.")


def read_pairs(path: Path) -> dict[str, str]:
    pairs = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if not row:
                continue
            if len(row) < 2 or row[0].strip() in pairs:
                raise ValueError(f"Ambiguous key/value row in {path}: {row}")
            pairs[row[0].strip()] = row[1].strip()
    return pairs


def discover_runs(root: Path, workload: str, plan_id: int, scenario_id: int,
                  iterations: int) -> list[Run]:
    runs = []
    for directory in root.iterdir():
        log_path = directory / "hobl.log"
        if not directory.is_dir() or not log_path.is_file():
            continue
        parameters = {}
        tool_evidence = set()
        with log_path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                match = PARAMETER.search(line.rstrip())
                if match:
                    parameters[match[1]] = match[2].strip()
                tool_match = TOOL_PARAMETER.search(line.rstrip())
                if tool_match:
                    parameters[f"{tool_match[1]}:{tool_match[2]}"] = tool_match[3].strip()
                if "Power light Tool - initializing" in line:
                    tool_evidence.add("power_light")
                if "Perf Tool - Running PerfParser" in line:
                    tool_evidence.add("perf_utc")
        if (parameters.get("dashboard_plan_id") != str(plan_id) or
                parameters.get("dashboard_scenario_id") != str(scenario_id)):
            continue
        info = read_pairs(directory / "run_info.csv")
        if info.get("Scenario") != workload:
            raise ValueError(f"Scenario identity does not match {workload}: {directory}")
        if parameters.get("iterations") != str(iterations):
            raise ValueError(f"Iteration setting does not match {iterations}: {directory}")
        if (directory / ".RUNNING").exists():
            raise ValueError(f"Run is still active: {directory}")
        statuses = [status for status in ("PASS", "FAIL", "TERMINATED", "SKIPPED")
                    if (directory / f".{status}").exists()]
        if len(statuses) != 1:
            raise ValueError(f"Expected one terminal status marker: {directory}")
        tools = set(parameters.get("tools", "").split()) | tool_evidence
        if not tools.intersection(("power_light", "perf_utc")):
            raise ValueError(f"No power_light or perf_utc execution evidence: {directory}")
        runs.append(Run(directory, statuses[0], parameters, tools))
    if len(runs) != iterations:
        raise ValueError(
            f"Expected exactly {iterations} iteration folders for PlanID={plan_id}, "
            f"ScenarioID={scenario_id}; found {len(runs)}. Resolve missing runs or "
            "retry-attempt mapping; unrelated runs must not be substituted."
        )

    def run_number(run: Run) -> int:
        match = re.search(r"_(\d+)(?:_fail)?$", run.directory.name)
        if match is None:
            raise ValueError(f"Cannot determine iteration order: {run.directory}")
        return int(match[1])

    runs.sort(key=run_number)
    numbers = [run_number(run) for run in runs]
    if len(set(numbers)) != len(numbers):
        raise ValueError("Duplicate run numbers; retry-attempt mapping is ambiguous.")
    return runs


def metric_file(run: Run, power: bool) -> Optional[Path]:
    tool = "power_light" if power else "perf_utc"
    suffixes = ("power_light.csv",) if power else (
        "perfmetric.csv", "perfmetrics.csv", "perfutcmetrics.csv",
    )
    candidates = [
        path for directory in (run.directory, run.directory / tool)
        if directory.is_dir() for path in directory.iterdir()
        if path.is_file() and path.name.lower().endswith(suffixes)
    ]
    if len(candidates) > 1:
        raise ValueError(f"Multiple {tool} metric files in {run.directory}: {candidates}")
    if candidates and tool not in run.tools:
        raise ValueError(f"{tool} CSV exists without execution evidence: {candidates[0]}")
    return candidates[0] if candidates else None


def read_metrics(path: Path) -> list[tuple[str, float]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.reader(stream) if row]
    if not rows:
        raise ValueError(f"Empty metrics file: {path}")
    header = [column.strip().lower() for column in rows[0]]
    name_index, value_index = 0, 1
    if "metric" in header and "duration" in header:
        name_index, value_index = header.index("metric"), header.index("duration")
        rows = rows[1:]
    elif len(header) >= 2 and header[0] in ("metric", "rail", "name") and header[1] == "value":
        rows = rows[1:]
    metrics = []
    for row in rows:
        if len(row) <= max(name_index, value_index) or not row[name_index].strip():
            raise ValueError(f"Invalid metrics row in {path}: {row}")
        value = float(row[value_index])
        if not math.isfinite(value):
            raise ValueError(f"Nonfinite metric in {path}: {row[name_index]}")
        metrics.append((row[name_index].strip(), value))
    if not metrics:
        raise ValueError(f"No numeric metrics in {path}")
    return metrics


def derived_power(path: Path, rails: list[tuple[str, float]], script: Path,
                  device_name: str, issues: list[str]) -> list[tuple[str, Optional[float]]]:
    if len(dict(rails)) != len(rails):
        raise ValueError(f"Duplicate power rails cannot be used for calculations: {path}")
    available = dict(rails)
    device = device_name.lower()
    if "pantherlake" in device:
        cpu = [name for name in available if name.startswith("pm_emi_cpu_")]
        required = [
            cpu or ["pm_emi_cpu_*"],
            ["pm_emi_system" if "pm_emi_system" in available else "pm_emi_system_bat"],
            ["pm_emi_memory_vdd2h"],
            ["pm_emi_display_backlight", "pm_emi_display_3p3v_panel"],
        ]
    elif "cadmus" in device:
        required = [
            ["pm_emi_sys_1a", "pm_emi_sys_1b", "pm_emi_lpddr_vdd2h_1p08v"],
            ["pm_emi_sys"], ["pm_emi_lpddr_vdd2h_1p08v"],
            ["pm_emi_display_bklt", "pm_emi_display_panel_3p3v"],
        ]
    elif "heracles" in device:
        required = [["pm_emi_soc"], ["pm_emi_system"], [], []]
    else:
        raise ValueError("Power calculation needs a verified Pantherlake, Cadmus, or Heracles device name.")
    with redirect_stdout(sys.stderr):
        namespace = runpy.run_path(str(script), run_name="hobl_power_calculation")
    calculate = namespace.get("calculate_power")
    if not callable(calculate):
        raise ValueError(f"No calculate_power(csv_file, device_name) in {script}")
    with tempfile.TemporaryDirectory(prefix="hobl-power-calculation-") as temporary:
        normalized = Path(temporary) / "rails.csv"
        with normalized.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rails)
        with redirect_stdout(sys.stderr):
            result = calculate(str(normalized), device_name)
    if not isinstance(result, tuple) or len(result) != 4:
        raise ValueError(f"Power calculation script must return four values: {script}")
    derived = []
    for name, value, dependencies in zip(
            ("SoC Power", "Total Power", "Memory Power", "Display Power"), result, required):
        missing = [rail for rail in dependencies if rail not in available]
        if missing:
            issues.append(f"{path}: {name} unavailable; missing rails: {', '.join(missing)}")
            value = None
        elif value is None:
            if not dependencies:
                continue
            raise ValueError(f"Calculation script returned no {name} despite available rails: {path}")
        if value is not None and (not isinstance(value, (int, float)) or not math.isfinite(value)):
            raise ValueError(f"Invalid calculated value for {name}: {value}")
        derived.append((name, value))
    return derived


def collect_metrics(runs: list[Run], power_script: Optional[Path],
                    device_name: str) -> tuple[list[Metric], list[str], list[Path]]:
    issues = []
    sources = []
    collected: dict[tuple[str, str, int], list[Optional[float]]] = {}
    counts: dict[tuple[str, str], int] = {}
    units: dict[tuple[str, str], str] = {}
    for index, run in enumerate(runs):
        groups: dict[str, list[tuple[str, Optional[float]]]] = {}
        if run.status != "PASS":
            issues.append(f"it{index + 1}: {run.status}; values excluded from statistics.")
            continue
        for power, group in ((True, GROUPS[0]), (False, GROUPS[2])):
            path = metric_file(run, power)
            tool = "power_light" if power else "perf_utc"
            if path is None:
                if tool in run.tools:
                    issues.append(f"it{index + 1}: {tool} metrics file is missing.")
                continue
            sources.append(path)
            values = read_metrics(path)
            groups[group] = [(name, value) for name, value in values]
            if power:
                if power_script is None or not power_script.is_file():
                    raise ValueError("Power data requires an accessible --power-calculation-script.")
                device = device_name or run.parameters.get("dut_type", "")
                groups[GROUPS[1]] = derived_power(path, values, power_script, device, issues)
        repository = str(Path(__file__).resolve().parents[5])
        if repository not in sys.path:
            sys.path.append(repository)
        if GROUPS[1] in groups:
            config = next((path for path in run.directory.iterdir()
                           if path.name.casefold() == "config.csv"), None)
            if config is not None:
                from utilities.extractor.power_calculate import calculate_battery_life_hr

                sources.append(config)
                raw = read_pairs(config)
                capacity = raw.get("Battery Total Designed Capacity (Wh)")
                total = dict(groups[GROUPS[1]]).get("Total Power")
                if capacity is not None:
                    value = float(capacity)
                    if not math.isfinite(value) or value <= 0:
                        raise ValueError(f"Invalid battery design capacity: {config}")
                    if total is not None and total > 0:
                        battery = calculate_battery_life_hr(run.directory, total)
                        groups[GROUPS[1]].append(("Battery Life", battery))
                        units[GROUPS[1], "Battery Life"] = "hrs"
        team_file = run.directory / "teams_call_health_info_rollup.csv"
        if "perf_utc" in run.tools and team_file.is_file():
            from utilities.extractor.parsers import parse_teams_call_health

            sources.append(team_file)
            teams = parse_teams_call_health(run.directory)
            expected = read_pairs(team_file)
            for key, required in (
                    ("Video Sent frame rate", {"teams_fps"}),
                    ("Video Sent Resolution", {"teams_video_resolution_width", "teams_video_resolution_height"})):
                if (any(name.casefold() == key.casefold() for name in expected) and
                        not required.issubset({metric["name"] for metric in teams})):
                    issues.append(f"it{index + 1}: invalid Teams call-health measurements for {key}.")
            for metric in teams:
                value = metric["value"]
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"Invalid Teams call-health value: {team_file}")
                groups.setdefault(GROUPS[2], []).append((metric["name"], value))
                units[GROUPS[2], metric["name"]] = metric["unit"]
        for group, values in groups.items():
            occurrences: Counter[str] = Counter()
            for name, value in values:
                occurrences[name] += 1
                occurrence = occurrences[name]
                counts[group, name] = max(counts.get((group, name), 0), occurrence)
                key = group, name, occurrence
                collected.setdefault(key, [None] * len(runs))[index] = value
    metrics = []
    for group in GROUPS:
        names = set()
        for (row_group, name, occurrence), values in collected.items():
            if row_group != group:
                continue
            label = f"{name} [{occurrence}]" if counts[group, name] > 1 else name
            if label in names:
                raise ValueError(f"Ambiguous metric label in {group}: {label}")
            names.add(label)
            unit = units.get((group, name), "ms" if group == GROUPS[2] else "W")
            metrics.append(Metric(group, label, unit, values))
            if any(value is None for value in values):
                issues.append(f"{group} / {label}: incomplete iteration coverage.")
            if len(runs) >= 5 and summarize(values)[3] is None:
                issues.append(f"{group} / {label}: CoV unavailable (no data or zero mean).")
    if not metrics:
        raise ValueError("No usable power_light or perf_utc metrics for this invocation.")
    return metrics, issues, sources


def excel_text(cell, value: str) -> None:
    cell.value = value
    cell.data_type = "s"


def append_report_row(sheet, values: list) -> None:
    sheet.append(values)
    for column, value in enumerate(values, 1):
        if isinstance(value, str):
            excel_text(sheet.cell(sheet.max_row, column), value)


def write_excel(path: Path, metrics: list[Metric], runs: list[Run],
                issues: list[str], context: dict) -> None:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill

    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise ValueError("Excel workbook has no active worksheet.")
    sheet.title = "Metrics"
    show_percentiles = len(runs) >= 5
    sheet.append(["metric", *[f"it{i + 1}" for i in range(len(runs))],
                  *(("P50", "P70", "P90", "CoV") if show_percentiles else ())])
    previous_group = ""
    for metric in metrics:
        if metric.group != previous_group:
            if previous_group:
                sheet.append([])
            sheet.append([metric.group])
            sheet.cell(sheet.max_row, 1).font = Font(bold=True)
            previous_group = metric.group
        sheet.append([None, *metric.values, *(summarize(metric.values) if show_percentiles else [])])
        excel_text(sheet.cell(sheet.max_row, 1), f"{metric.name} ({metric.unit})")
        if show_percentiles:
            sheet.cell(sheet.max_row, len(runs) + 5).number_format = "0.00%"
        for cell in list(sheet[sheet.max_row])[1:len(runs) + (4 if show_percentiles else 1)]:
            cell.number_format = "0.000000"
    sheet.freeze_panes = "B2"
    sheet.column_dimensions["A"].width = 65
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
    summary = workbook.create_sheet("Summary", 0)
    for row in [
        ("Analysis status", "partial" if issues else "pass"),
        ("Workload", context["workload"]), ("Profile", context["profile"] or "Unknown"),
        ("PlanID", f"{len(context['invocations'])} triggers (see Sources)"
         if "invocations" in context else context["planId"]),
        ("ScenarioID", "Multiple (see Sources)" if "invocations" in context else context["scenarioId"]),
        ("Requested iterations", context["iterations"]), ("Completed iterations", len(runs)),
        ("Passed iterations", sum(run.status == "PASS" for run in runs)),
        ("Metrics", len(metrics)),
        ("Complete metrics", sum(all(value is not None for value in metric.values) for metric in metrics)),
        ("Incomplete metrics", sum(any(value is None for value in metric.values) for metric in metrics)),
        ("Data-quality notes", len(issues)),
        ("Calculations not emitted", ", ".join(context["unavailableCalculations"]) or "None"),
    ]:
        append_report_row(summary, list(row))
    summary.append([])
    summary.append(["Metric", "Unit", "Valid samples", "Requested samples", "Coverage"])
    for metric in metrics:
        valid = sum(value is not None for value in metric.values)
        summary.append([None, metric.unit, valid, len(runs), valid / len(runs)])
        excel_text(summary.cell(summary.max_row, 1), f"{metric.group} / {metric.name}")
        summary.cell(summary.max_row, 5).number_format = "0.00%"
    summary.column_dimensions["A"].width = 65
    summary.column_dimensions["B"].width = 25
    provenance = workbook.create_sheet("Sources")
    provenance.append(["Iteration", "Run directory", "Status", "Measurement tools", "PlanID", "ScenarioID"])
    for index, run in enumerate(runs, 1):
        provenance.append([f"it{index}", None, run.status, " ".join(sorted(run.tools)),
                           run.parameters.get("dashboard_plan_id"),
                           run.parameters.get("dashboard_scenario_id")])
        excel_text(provenance.cell(provenance.max_row, 2), str(run.directory))
    notes = workbook.create_sheet("Notes")
    for key, value in context.items():
        notes.append([key, None])
        excel_text(notes.cell(notes.max_row, 2), str(value))
    for value in [
        "Percentiles: inclusive linear interpolation, position=(n-1)*p." if show_percentiles
        else "Per-iteration values only; percentile summaries and plots require 5 or more iterations.",
        "CoV: population standard deviation / absolute mean, displayed as percent." if show_percentiles else "",
        "Missing/failed values are blank and excluded; zero-mean CoV is blank.",
        "Outliers are highlighted, never removed. Units: power W; UTC durations ms; battery hrs; Teams fps/px.",
        *issues,
    ]:
        notes.append([None])
        excel_text(notes.cell(notes.max_row, 1), value)
    workbook.save(path)
    with path.open("rb") as stream:
        verified = load_workbook(stream, read_only=True, data_only=True)
        if verified["Metrics"].max_column != len(runs) + (5 if show_percentiles else 1):
            raise ValueError("Excel output has an unexpected iteration-column count.")
        verified.close()


def write_powerpoint(path: Path, metrics: list[Metric], iterations: int,
                     context: dict, issues: list[str]) -> None:
    from pptx import Presentation
    from pptx.chart.data import XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_MARKER_STYLE
    from pptx.util import Inches, Pt

    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    show_percentiles = iterations >= 5
    overview = presentation.slides.add_slide(presentation.slide_layouts[1])
    overview.shapes.title.text = f"{context['workload']} - " + (
        "percentile analysis" if show_percentiles else "per-iteration metrics")
    identity = (f"{len(context['invocations'])} triggers (see Excel Sources)"
                if "invocations" in context else
                f"Plan {context['planId']} / Scenario {context['scenarioId']}")
    overview.placeholders[1].text = (
        f"{identity}\n"
        f"{iterations} iterations; {len(metrics)} metrics\n"
        f"Status: {'partial' if issues else 'pass'}; {len(issues)} data-quality notes\n"
        + ("P50 / P70 / P90: inclusive linear interpolation\n"
           "CoV: population standard deviation / absolute mean\n"
           "Outliers: 1.5 x IQR; retained in all statistics\n" if show_percentiles
           else "Per-iteration values only; no percentile plots for fewer than 5 iterations.\n") +
        "See the Excel Sources and Notes sheets for provenance and missing values."
    )
    for metric in metrics:
        values = [value for value in metric.values if value is not None]
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = f"{metric.group}: {metric.name}"
        if not show_percentiles:
            table = slide.shapes.add_table(
                2, iterations + 1, Inches(0.5), Inches(2), Inches(12.3), Inches(1.5),
            ).table
            table.cell(0, 0).text = f"Metric ({metric.unit})"
            table.cell(1, 0).text = metric.name
            for index, value in enumerate(metric.values, 1):
                table.cell(0, index).text = f"it{index}"
                table.cell(1, index).text = f"{value:.6g}" if value is not None else "Unavailable"
            continue
        if not values:
            slide.shapes.add_textbox(Inches(1), Inches(2), Inches(11), Inches(2)).text = (
                "No valid values; see Excel Notes. No percentile curve was fabricated."
            )
            continue
        data = XyChartData()
        curve = data.add_series("Percentile curve")
        for p in range(101):
            curve.add_data_point(p, percentile(values, p))
        normal = data.add_series("Raw values")
        outliers = data.add_series("Outliers (1.5 x IQR)")
        q1, q3 = percentile(values, 25), percentile(values, 75)
        iqr = q3 - q1
        for index, value in enumerate(sorted(values)):
            p = 100 * index / (len(values) - 1) if len(values) > 1 else 50
            series = outliers if value < q1 - 1.5 * iqr or value > q3 + 1.5 * iqr else normal
            series.add_data_point(p, value)
        for p in (50, 70, 90):
            data.add_series(f"P{p}").add_data_point(p, percentile(values, p))
        chart = slide.shapes.add_chart(
            XL_CHART_TYPE.XY_SCATTER_LINES, Inches(0.5), Inches(1.25),
            Inches(12.3), Inches(5.3), data,
        ).chart
        chart.has_legend = True
        chart.category_axis.minimum_scale = 0
        chart.category_axis.maximum_scale = 100
        chart.category_axis.has_title = True
        chart.category_axis.axis_title.text_frame.text = "Percentile"
        chart.value_axis.has_title = True
        chart.value_axis.axis_title.text_frame.text = metric.unit
        chart.value_axis.has_major_gridlines = True
        for index, series in enumerate(chart.series):
            series.marker.style = XL_MARKER_STYLE.NONE
            if index != 0:
                series.format.line.fill.background()
                series.marker.style = XL_MARKER_STYLE.X if index == 2 else XL_MARKER_STYLE.CIRCLE
                series.marker.size = 9 if index >= 2 else 5
                series.marker.format.fill.solid()
                series.marker.format.fill.fore_color.rgb = RGBColor.from_string(
                    "C00000" if index == 2 else "2E86AB"
                )
        stats = summarize(metric.values)
        cov = f"{stats[3]:.2%}" if stats[3] is not None else "N/A"
        summary = slide.shapes.add_textbox(Inches(0.6), Inches(6.7), Inches(12), Inches(0.5))
        summary.text = (
            f"n={len(values)}/{iterations} | P50={percentile(values, 50):.6g} | "
            f"P70={percentile(values, 70):.6g} | P90={percentile(values, 90):.6g} "
            f"{metric.unit} | CoV={cov}"
        )
        summary.text_frame.paragraphs[0].font.size = Pt(16)
    presentation.save(path)
    if len(Presentation(str(path)).slides) != len(metrics) + 1:
        raise ValueError("PowerPoint output is missing metric slides.")


def analyze(root: Path, workload: str, plan_id: int, scenario_id: int,
            iterations: int, power_script: Optional[Path] = None,
            device_name: str = "", profile: str = "",
            invocations: Optional[list[dict]] = None) -> dict:
    if type(iterations) is not int or iterations < 1:
        raise ValueError("Dataanalysis requires a positive integer iteration count.")
    if (type(plan_id) is not int or plan_id < 1 or type(scenario_id) is not int or scenario_id < 1
            or not isinstance(workload, str) or not re.fullmatch(r"[a-zA-Z0-9_]+", workload)):
        raise ValueError("Invalid workload, PlanID, or ScenarioID.")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a result folder: {root}")
    if power_script is not None:
        power_script = power_script.resolve(strict=True)
    if invocations is None:
        selected = [{"result_dir": str(root), "workload": workload, "profile": profile or None,
                     "plan_id": plan_id, "scenario_id": scenario_id, "iterations": iterations}]
    else:
        if not isinstance(invocations, list) or not invocations:
            raise ValueError("At least one completed invocation is required.")
        selected = []
        for item in invocations:
            if not isinstance(item, dict) or set(item) != {
                    "result_dir", "workload", "profile", "plan_id", "scenario_id", "iterations"}:
                raise ValueError("Invalid invocation identity.")
            if (item["workload"] != workload or item["profile"] != (profile or None) or
                    any(type(item[key]) is not int or item[key] < 1
                        for key in ("plan_id", "scenario_id", "iterations")) or
                    not isinstance(item["result_dir"], str) or not Path(item["result_dir"]).is_absolute()):
                raise ValueError("Grouped invocations must have matching workload/profile and valid identities.")
            directory = Path(item["result_dir"]).resolve(strict=True)
            if not directory.is_dir():
                raise ValueError(f"Not a result folder: {directory}")
            selected.append(dict(item, result_dir=str(directory)))
        if (len({(item["plan_id"], item["scenario_id"]) for item in selected}) != len(selected) or
                sum(item["iterations"] for item in selected) != iterations or
                (selected[0]["plan_id"], selected[0]["scenario_id"], selected[0]["result_dir"]) !=
                (plan_id, scenario_id, str(root))):
            raise ValueError("Grouped invocation identities, output folder or iteration count conflict.")
    stem = f"{workload}_plan{plan_id}_scenario{scenario_id}_" + (
        "combined_analysis" if len(selected) > 1 else "analysis")
    lock = root / f".{stem}.lock"
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        runs = []
        for item in selected:
            runs.extend(discover_runs(Path(item["result_dir"]), workload, item["plan_id"],
                                      item["scenario_id"], item["iterations"]))
        if len({run.directory.resolve() for run in runs}) != len(runs):
            raise ValueError("The same iteration folder appears in multiple invocations.")
        if power_script is None and any("power_light" in run.tools for run in runs):
            power_script = DEFAULT_POWER_CALCULATION_SCRIPT.resolve(strict=True)
        devices = {run.parameters["dut_type"] for run in runs if run.parameters.get("dut_type")}
        if len(devices) > 1:
            raise ValueError("Device metadata differs between iterations.")
        if device_name and devices and device_name.casefold() != next(iter(devices)).casefold():
            raise ValueError("Supplied device name conflicts with run metadata.")
        resolved_device = device_name or next(iter(devices), "")
        settings = []
        for run in runs:
            values = {f"global:{key}": run.parameters[key]
                      for key in ("run_type", "dut_architecture", "typing_delay", "collection", "training")
                      if key in run.parameters}
            values.update({key: value for key, value in run.parameters.items() if ":" in key})
            values["global:tools"] = " ".join(sorted(run.tools))
            settings.append(values)
        if any(value != settings[0] for value in settings[1:]):
            raise ValueError("Measurement settings differ between iterations.")
        metrics, issues, sources = collect_metrics(runs, power_script, resolved_device)
        inputs = sources + [run.directory / "hobl.log" for run in runs]
        inputs += [run.directory / "run_info.csv" for run in runs]
        inputs += [run.directory / f".{run.status}" for run in runs]
        if power_script is not None:
            inputs.append(power_script)
        context = {
            "workload": workload, "planId": plan_id, "scenarioId": scenario_id,
            "iterations": iterations, "profile": profile or None,
            "deviceName": resolved_device, "measurementSettings": settings[0],
            "unavailableCalculations": [
                name for name in ("SoC Power", "Total Power", "Memory Power", "Display Power")
                if not any(metric.group == GROUPS[1] and metric.name == name for metric in metrics)
            ] if any(metric.group == GROUPS[0] for metric in metrics) else [],
            "powerCalculationScript": str(power_script) if power_script else "",
            "powerCalculationSha256": hashlib.sha256(power_script.read_bytes()).hexdigest()
            if power_script else None,
            "analyzerSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "sources": {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in inputs},
        }
        if len(selected) > 1:
            context["invocations"] = selected
        manifest, excel, powerpoint, previous = output_paths(root, stem, context)
        if previous is not None:
            return previous
        result = result_record("analysis", context, issues)
        result.update({
            "status": "partial" if issues else "pass",
            "workloadStatus": "pass" if all(run.status == "PASS" for run in runs) else (
                "fail" if any(run.status == "FAIL" for run in runs) else (
                    "terminated" if any(run.status == "TERMINATED" for run in runs) else "skipped"
                )
            ),
            "counts": {"requested": iterations, "completed": len(runs),
                       **{key: sum(run.status == status for run in runs)
                          for key, status in (("passed", "PASS"), ("failed", "FAIL"),
                                              ("terminated", "TERMINATED"), ("skipped", "SKIPPED"))}},
            "tools": sorted({metric for metric, group in (("power_light", GROUPS[0]), ("perf_utc", GROUPS[2]))
                             if any(m.group == group for m in metrics)}),
            "excel": str(excel), "powerpoint": str(powerpoint), "manifest": str(manifest),
            "metricCount": len(metrics), "metrics": [metric_record(metric) for metric in metrics],
        })
        json.dumps(result, allow_nan=False)
        with tempfile.TemporaryDirectory(prefix=".dataanalysis-", dir=root) as temporary:
            temporary_dir = Path(temporary)
            write_excel(temporary_dir / excel.name, metrics, runs, issues, context)
            write_powerpoint(temporary_dir / powerpoint.name, metrics, iterations, context, issues)
            (temporary_dir / excel.name).rename(excel)
            (temporary_dir / powerpoint.name).rename(powerpoint)
        result["outputHashes"] = {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (excel, powerpoint)
        }
        verify_hashes(context["sources"])
        validate_result(result)
        manifest.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
        return result
    finally:
        lock.unlink()


def comparison_metric(baseline: Optional[dict], candidate: Optional[dict]) -> dict:
    identity = baseline if baseline is not None else candidate
    if identity is None:
        raise ValueError("A comparison metric needs at least one source.")
    deltas = {}
    for key in ("P50", "P70", "P90"):
        before = baseline[key] if baseline else None
        after = candidate[key] if candidate else None
        change = after - before if before is not None and after is not None else None
        deltas[key] = {
            "absolute": change,
            "percent": change / abs(before) * 100 if change is not None and before != 0 else None,
        }
    before_cov = baseline["CoV"] if baseline else None
    after_cov = candidate["CoV"] if candidate else None
    median_delta = deltas["P50"]["absolute"]
    return {
        "group": identity["group"], "name": identity["name"], "unit": identity["unit"],
        "baseline": baseline, "candidate": candidate, "deltas": deltas,
        "CoVDeltaPercentagePoints": (after_cov - before_cov) * 100
        if after_cov is not None and before_cov is not None else None,
        "direction": "unavailable" if median_delta is None else (
            "increase" if median_delta > 0 else "decrease" if median_delta < 0 else "unchanged"
        ),
    }


def validate_comparison_metric(record: dict) -> None:
    if not isinstance(record, dict) or set(record) != {
            "group", "name", "unit", "baseline", "candidate", "deltas",
            "CoVDeltaPercentagePoints", "direction"}:
        raise ValueError("Invalid comparison metric schema.")
    for role in ("baseline", "candidate"):
        if record[role] is not None:
            validate_metric(record[role])
            if any(record[key] != record[role][key] for key in ("group", "name", "unit")):
                raise ValueError("Comparison metric identities or units differ.")
    if record != comparison_metric(record["baseline"], record["candidate"]):
        raise ValueError("Comparison deltas do not match the source metrics.")


def load_analysis_manifest(path: Path) -> dict:
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict) or result.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError("Comparison requires versioned manifests; reanalyze the selected existing sources first.")
    validate_result(result)
    if result["kind"] != "analysis" or result["status"] not in ("pass", "partial"):
        raise ValueError("Comparison requires two completed single-invocation analyses.")
    if Path(result["manifest"]).resolve() != path:
        raise ValueError(f"Manifest identity does not match its selected path: {path}")
    verify_hashes(result["context"]["sources"])
    verify_hashes(result["outputHashes"])
    return result


def write_comparison_excel(path: Path, metrics: list[dict], context: dict,
                           issues: list[str], baseline: dict, candidate: dict) -> None:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    summary = workbook.active
    if summary is None:
        raise ValueError("Excel workbook has no active worksheet.")
    summary.title = "Summary"
    append_report_row(summary, ["Comparison status", "partial" if issues else "pass"])
    append_report_row(summary, ["Workload", context["workload"]])
    summary.append(["Role", "Profile", "Device", "PlanID", "ScenarioID", "Completed", "Requested", "Workload status"])
    for role, result in (("Baseline", baseline), ("Candidate", candidate)):
        source = result["context"]
        append_report_row(summary, [
            role, source["profile"] or "Unknown", source["deviceName"] or "Unknown",
            source["planId"], source["scenarioId"], result["counts"]["completed"],
            result["counts"]["requested"], result["workloadStatus"],
        ])
    summary.append(["Metrics in either run", len(metrics)])
    summary.append(["Matched metrics", sum(row["baseline"] is not None and row["candidate"] is not None
                                           for row in metrics)])
    summary.append(["Data-quality notes", len(issues)])
    sheet = workbook.create_sheet("Comparison")
    headers = ["metric", "unit", "baseline n/N", "candidate n/N"]
    for label in ("P50", "P70", "P90"):
        headers.extend([f"baseline {label}", f"candidate {label}", f"delta {label}", f"delta {label} %"])
    headers.extend(["baseline CoV", "candidate CoV", "CoV delta (percentage points)", "P50 direction (not benefit)"])
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    previous_group = ""
    for row in metrics:
        if row["group"] != previous_group:
            if previous_group:
                sheet.append([])
            sheet.append([row["group"]])
            sheet.cell(sheet.max_row, 1).font = Font(bold=True)
            previous_group = row["group"]
        before, after = row["baseline"], row["candidate"]
        values = [row["name"], row["unit"]]
        for source in (before, after):
            values.append(f"{source['validSamples']}/{source['requestedSamples']}" if source else "Unavailable")
        for label in ("P50", "P70", "P90"):
            values.extend([
                before[label] if before else None, after[label] if after else None,
                row["deltas"][label]["absolute"], row["deltas"][label]["percent"],
            ])
        values.extend([before["CoV"] if before else None, after["CoV"] if after else None,
                       row["CoVDeltaPercentagePoints"], row["direction"]])
        append_report_row(sheet, values)
        for column in (17, 18):
            sheet.cell(sheet.max_row, column).number_format = "0.00%"
    sheet.freeze_panes = "E2"
    sheet.column_dimensions["A"].width = 65
    sources = workbook.create_sheet("Sources")
    sources.append(["Role", "Manifest", "SHA256"])
    for role in ("baseline", "candidate"):
        name = context[f"{role}Manifest"]
        append_report_row(sources, [role, name, context["sources"][name]])
    notes = workbook.create_sheet("Notes")
    for issue in [
        "Changes are candidate minus baseline; percentages divide by the absolute baseline.",
        "Zero baselines produce unavailable percentage changes, never infinity or zero-filled deltas.",
        "Direction describes P50 increase/decrease, not improvement or statistical significance.",
        "CoV deltas are percentage points. Missing metrics/samples remain unavailable; outliers are retained.",
        *issues,
    ]:
        append_report_row(notes, [issue])
    workbook.save(path)
    with path.open("rb") as stream:
        verified = load_workbook(stream, read_only=True, data_only=True)
        if verified["Comparison"].max_column != len(headers):
            raise ValueError("Comparison Excel columns do not match the contract.")
        verified.close()


def write_comparison_powerpoint(path: Path, metrics: list[dict], context: dict,
                                issues: list[str]) -> None:
    from pptx import Presentation
    from pptx.chart.data import XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_MARKER_STYLE
    from pptx.util import Inches, Pt

    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    overview = presentation.slides.add_slide(presentation.slide_layouts[1])
    overview.shapes.title.text = f"{context['workload']} - baseline vs candidate"
    baseline = context["baseline"]
    overview.placeholders[1].text = (
        f"Baseline: Plan {baseline['planId']} / Scenario {baseline['scenarioId']}\n"
        f"  {baseline['profile'] or 'Unknown profile'} / {baseline['deviceName'] or 'Unknown device'}\n"
        f"Candidate: Plan {context['planId']} / Scenario {context['scenarioId']}\n"
        f"  {context['profile'] or 'Unknown profile'} / {context['deviceName'] or 'Unknown device'}\n"
        f"Status: {'partial' if issues else 'pass'}; {len(metrics)} metrics\n"
        "Descriptive percentile changes only; no automatic winner or significance claim.\n"
        "Missing values stay unavailable; outliers remain in statistics.\n"
        "See Excel Summary / Notes for coverage and compatibility warnings."
    )
    for row in metrics:
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = f"{row['group']}: {row['name']}"
        data = XyChartData()
        details = []
        for role in ("baseline", "candidate"):
            source = row[role]
            values = [value for value in source["values"] if value is not None] if source else []
            if not values:
                details.append(f"{role}: unavailable")
                continue
            curve = data.add_series(f"{role}: percentile curve")
            for p in range(101):
                curve.add_data_point(p, percentile(values, p))
            raw = data.add_series(f"{role}: raw observations")
            outliers = data.add_series(f"{role}: 1.5 x IQR outliers")
            q1, q3 = percentile(values, 25), percentile(values, 75)
            for index, value in enumerate(sorted(values)):
                p = index * 100 / (len(values) - 1) if len(values) > 1 else 50
                target = outliers if value < q1 - 1.5 * (q3 - q1) or value > q3 + 1.5 * (q3 - q1) else raw
                target.add_data_point(p, value)
            stats = " ".join(f"{key}={source[key]:.5g}" for key in ("P50", "P70", "P90"))
            cov = f"{source['CoV']:.2%}" if source["CoV"] is not None else "N/A"
            details.append(f"{role}: n={source['validSamples']}/{source['requestedSamples']} {stats} CoV={cov}")
        if any(row[role] and row[role]["validSamples"] for role in ("baseline", "candidate")):
            chart = slide.shapes.add_chart(
                XL_CHART_TYPE.XY_SCATTER_LINES, Inches(0.5), Inches(1.25),
                Inches(12.3), Inches(5.1), data,
            ).chart
            chart.has_legend = True
            chart.category_axis.minimum_scale = 0
            chart.category_axis.maximum_scale = 100
            chart.category_axis.has_title = True
            chart.category_axis.axis_title.text_frame.text = "Percentile"
            chart.value_axis.has_title = True
            chart.value_axis.axis_title.text_frame.text = row["unit"]
            for series in chart.series:
                color = RGBColor.from_string("2E86AB" if series.name.startswith("baseline") else "E67E22")
                series.format.line.color.rgb = color
                series.marker.style = XL_MARKER_STYLE.NONE
                if "curve" not in series.name:
                    series.format.line.fill.background()
                    series.marker.style = XL_MARKER_STYLE.X if "outliers" in series.name else XL_MARKER_STYLE.CIRCLE
                    series.marker.format.fill.solid()
                    series.marker.format.fill.fore_color.rgb = color
        delta = row["deltas"]["P50"]
        absolute = f"{delta['absolute']:.5g} {row['unit']}" if delta["absolute"] is not None else "N/A"
        percentage = f"{delta['percent']:.2f}%" if delta["percent"] is not None else "N/A"
        details.append(f"P50 change: {absolute} ({percentage}); {row['direction']}, not an improvement claim")
        detail = slide.shapes.add_textbox(Inches(0.6), Inches(6.45), Inches(12), Inches(0.9))
        detail.text = "\n".join(details)
        for paragraph in detail.text_frame.paragraphs:
            paragraph.font.size = Pt(13)
    presentation.save(path)
    if len(Presentation(str(path)).slides) != len(metrics) + 1:
        raise ValueError("Comparison PowerPoint is missing metric slides.")


def compare(baseline_manifest: Path, candidate_manifest: Path) -> dict:
    baseline_manifest = baseline_manifest.resolve(strict=True)
    candidate_manifest = candidate_manifest.resolve(strict=True)
    baseline = load_analysis_manifest(baseline_manifest)
    candidate = load_analysis_manifest(candidate_manifest)
    if "invocations" in baseline["context"] or "invocations" in candidate["context"]:
        raise ValueError("Comparison of combined trigger analyses is not supported.")
    before, after = baseline["context"], candidate["context"]
    if min(before["iterations"], after["iterations"]) < 5:
        raise ValueError("Percentile comparisons require 5 or more iterations in each invocation.")
    if before["workload"] != after["workload"]:
        raise ValueError("Comparison requires the same workload in both selected manifests.")
    if (before["planId"], before["scenarioId"]) == (after["planId"], after["scenarioId"]):
        raise ValueError("Baseline and candidate must identify distinct invocations.")
    if baseline["tools"] != candidate["tools"]:
        raise ValueError("Measurement tools differ; comparison would mix collection conditions.")
    before_settings, after_settings = before["measurementSettings"], after["measurementSettings"]
    common_settings = before_settings.keys() & after_settings.keys()
    different_settings = {key for key in common_settings if before_settings[key] != after_settings[key]}
    if different_settings - {"global:dut_architecture"}:
        raise ValueError("Measurement settings differ; select compatible runs.")
    issues = [f"Baseline: {issue}" for issue in baseline["issues"]]
    issues += [f"Candidate: {issue}" for issue in candidate["issues"]]
    if "global:dut_architecture" in different_settings:
        issues.append("Different architectures; results describe different devices, not an isolated software change.")
    required_settings = {
        "global:run_type", "global:typing_delay", "global:collection", "global:training",
        *[f"{tool}:providers" for tool in baseline["tools"]],
    }
    missing_settings = ((before_settings.keys() ^ after_settings.keys()) |
                        (required_settings - common_settings))
    if missing_settings:
        issues.append("Collection-setting compatibility is unverified for: " + ", ".join(sorted(missing_settings)))
    for key, label in (("profile", "profile"), ("deviceName", "device")):
        if not before[key] or not after[key]:
            issues.append(f"Baseline/candidate {label} metadata is incomplete.")
        elif before[key] != after[key]:
            issues.append(f"Different {label}s; deltas are not an isolated software-regression claim.")
    before_metrics = {(row["group"], row["name"]): row for row in baseline["metrics"]}
    after_metrics = {(row["group"], row["name"]): row for row in candidate["metrics"]}
    common = before_metrics.keys() & after_metrics.keys()
    if not common:
        raise ValueError("Selected runs have no matching metric identities.")
    if any(before_metrics[key]["unit"] != after_metrics[key]["unit"] for key in common):
        raise ValueError("Units differ for a matching metric; no implicit conversion is allowed.")
    if any(key[0] == GROUPS[1] for key in common):
        if (not before["powerCalculationSha256"] or
                before["powerCalculationSha256"] != after["powerCalculationSha256"]):
            raise ValueError("Power-calculation provenance differs or is missing.")
    ordered_keys = list(dict.fromkeys([*before_metrics, *after_metrics]))
    metrics = []
    for group in GROUPS:
        for key in ordered_keys:
            if key[0] != group:
                continue
            row = comparison_metric(before_metrics.get(key), after_metrics.get(key))
            metrics.append(row)
            if row["baseline"] is None or row["candidate"] is None:
                issues.append(f"{group} / {key[1]}: metric is unavailable in one selected run.")
            elif any(row["baseline"][label] == 0 for label in ("P50", "P70", "P90")):
                issues.append(f"{group} / {key[1]}: percentage change unavailable for zero baseline.")
    json.dumps(metrics, allow_nan=False)
    context = {
        **after, "baseline": {**before, "counts": baseline["counts"]},
        "baselineManifest": str(baseline_manifest), "candidateManifest": str(candidate_manifest),
        "analyzerSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "sources": {
            **before["sources"], **after["sources"],
            **{str(path): hashlib.sha256(path.read_bytes()).hexdigest()
               for path in (baseline_manifest, candidate_manifest)},
        },
    }
    stem = (f"{after['workload']}_baseline_plan{before['planId']}_scenario{before['scenarioId']}"
            f"_candidate_plan{after['planId']}_scenario{after['scenarioId']}_comparison")
    root = candidate_manifest.parent
    lock = root / f".{stem}.lock"
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        manifest, excel, powerpoint, previous = output_paths(root, stem, context)
        if previous is not None:
            return previous
        result = result_record("comparison", context, issues)
        result.update({
            "status": "partial" if issues else "pass",
            "workloadStatus": candidate["workloadStatus"], "counts": candidate["counts"],
            "tools": candidate["tools"], "metricCount": len(metrics), "metrics": metrics,
            "excel": str(excel), "powerpoint": str(powerpoint), "manifest": str(manifest),
        })
        with tempfile.TemporaryDirectory(prefix=".dataanalysis-", dir=root) as temporary:
            temporary_dir = Path(temporary)
            write_comparison_excel(temporary_dir / excel.name, metrics, context, issues, baseline, candidate)
            write_comparison_powerpoint(temporary_dir / powerpoint.name, metrics, context, issues)
            (temporary_dir / excel.name).rename(excel)
            (temporary_dir / powerpoint.name).rename(powerpoint)
        verify_hashes(context["sources"])
        result["outputHashes"] = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                  for path in (excel, powerpoint)}
        validate_result(result)
        manifest.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
        return result
    finally:
        lock.unlink()


class AnalysisArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def main() -> int:
    parser = AnalysisArgumentParser(description=__doc__)
    parser.add_argument("--check-dependencies", action="store_true")
    parser.add_argument("--result-dir", type=Path)
    parser.add_argument("--workload")
    parser.add_argument("--plan-id", type=int)
    parser.add_argument("--scenario-id", type=int)
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--invocations-json",
                        help="JSON array of exact completed trigger identities for a combined analysis.")
    parser.add_argument("--power-calculation-script", type=Path,
                        help="Custom power script; defaults to the repository utilities\\power_calculation.py for power data.")
    parser.add_argument("--device-name", default="")
    parser.add_argument("--profile", default="")
    parser.add_argument("--baseline-manifest", type=Path)
    parser.add_argument("--candidate-manifest", type=Path)
    kind = "analysis"
    context = {}
    try:
        args = parser.parse_args()
        kind = "dependencies" if args.check_dependencies else (
            "comparison" if args.baseline_manifest or args.candidate_manifest else "analysis"
        )
        if args.check_dependencies:
            if any(value is not None for value in (
                    args.result_dir, args.workload, args.plan_id, args.scenario_id, args.iterations,
                    args.power_calculation_script, args.baseline_manifest,
                    args.candidate_manifest, args.invocations_json)) or args.device_name or args.profile:
                raise ValueError("Do not mix --check-dependencies with analysis or comparison inputs.")
            import openpyxl
            import pptx

            result = result_record(kind, {"openpyxl": openpyxl.__version__, "python-pptx": pptx.__version__})
            result["status"] = "pass"
            validate_result(result)
            print(json.dumps(result, indent=2, allow_nan=False))
            return 0
        if kind == "comparison":
            if args.baseline_manifest is None or args.candidate_manifest is None:
                raise ValueError("Both --baseline-manifest and --candidate-manifest are required.")
            if any(value is not None for value in (
                    args.result_dir, args.workload, args.plan_id, args.scenario_id,
                    args.iterations, args.power_calculation_script, args.invocations_json)) or args.device_name or args.profile:
                raise ValueError("Do not mix comparison manifests with single-invocation arguments.")
            context = {"baselineManifest": str(args.baseline_manifest),
                       "candidateManifest": str(args.candidate_manifest)}
            result = compare(args.baseline_manifest, args.candidate_manifest)
        else:
            if args.invocations_json is not None:
                if any(value is not None for value in (
                        args.result_dir, args.workload, args.plan_id, args.scenario_id, args.iterations)) or args.profile:
                    raise ValueError("Do not mix grouped invocations with single-invocation arguments.")
                selected = json.loads(args.invocations_json)
                required = {"result_dir", "workload", "profile", "plan_id", "scenario_id", "iterations"}
                if (not isinstance(selected, list) or not selected or
                        any(not isinstance(item, dict) or set(item) != required for item in selected) or
                        any(not isinstance(item["result_dir"], str) or
                            not isinstance(item["workload"], str) or
                            (item["profile"] is not None and not isinstance(item["profile"], str)) or
                            any(type(item[key]) is not int or item[key] < 1
                                for key in ("plan_id", "scenario_id", "iterations"))
                            for item in selected)):
                    raise ValueError("Invalid grouped invocation identities.")
                first = selected[0]
                result = analyze(Path(first["result_dir"]), first["workload"], first["plan_id"],
                                 first["scenario_id"], sum(item["iterations"] for item in selected),
                                 args.power_calculation_script, args.device_name, first["profile"] or "",
                                 invocations=selected)
            else:
                context = {"workload": args.workload, "profile": args.profile or None,
                           "planId": args.plan_id, "scenarioId": args.scenario_id,
                           "iterations": args.iterations}
                if any(value is None for value in (
                        args.result_dir, args.workload, args.plan_id, args.scenario_id, args.iterations)):
                    raise ValueError("--result-dir, --workload, --plan-id, --scenario-id and --iterations are required")
                result = analyze(
                    args.result_dir, args.workload, args.plan_id, args.scenario_id, args.iterations,
                    args.power_calculation_script, args.device_name, args.profile,
                )
        validate_result(result)
        print(json.dumps(result, indent=2, allow_nan=False))
        for issue in result["issues"]:
            LOGGER.error(" ERROR - %s", issue)
        return 2 if result["status"] == "partial" else 0
    except (OSError, ValueError, ImportError, csv.Error) as error:
        LOGGER.error(" ERROR - Dataanalysis failed: %s", error)
        result = result_record(kind, context, [str(error)])
        validate_result(result)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
