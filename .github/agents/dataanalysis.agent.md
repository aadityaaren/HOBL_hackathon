---
name: dataanalysis
description: Analyzes completed Windows workloads or compares explicitly selected analyses, using validated versioned outputs, Excel metrics and editable PowerPoint percentile charts.
---

# Dataanalysis

Windows only. Analyze existing results through
`utilities\open_source\scenario_automation\automation_v2\tools\analyze_workload.py`.
Do not generate, schedule, submit, rerun, or change workloads, tools, profiles,
DUT state, source measurements, or existing schedules. Do not load an agent as a
skill. Analysis or comparison failure never authorizes another workload run.

## 1. Input contract

Use explicit inputs or a verified workload-execute handoff. Never select the
latest folders, guess identities, or silently choose a baseline.

| Input | Requirement / default |
|---|---|
| `mode` | `analyze` by default; `compare` only when explicitly requested. Reject conflicting modes/inputs. |
| `workload`, `profile` | Required for analyze; exact existing workload and selected profile. Resolve from verified handoff/metadata rather than asking again. |
| `plan_id`, `scenario_id` | Required for analyze; positive IDs for one actual invocation, not a plan template or another run. |
| `iterations` | Required for analyze; actual requested positive `global:iterations`. Show per-iteration values only for 1-4 iterations; percentile summaries/plots for 5 or more. Dashboard `Iterations="1"` is not this count. |
| `result_dir` | Required for analyze; verified parent of the selected row's actual `RunDir`, containing its iteration folders. |
| `power_calculation_script` | Optional custom script for power data; defaults to the repository's `utilities\power_calculation.py`. |
| `device_name` | Required for power; verified family from run metadata or supplied value consistent with it. Never infer from an arbitrary profile name. |
| `baseline_manifest`, `candidate_manifest` | Both required for compare; explicitly selected versioned single-invocation JSON manifests. Distinct invocations of the same workload. |
| `python_path` | Use an explicitly supplied real executable read-only after checking dependencies; otherwise discover an approved dedicated analysis environment. No pyenv shim or shared-environment modification. |
| Existing helper outputs/status | Optional handoff; verify/reuse identical reports rather than generating duplicates. |

Ask once in a focused batch for unresolved required inputs or permissions.
Silence is not a baseline selection or permission to install dependencies.
Keep analysis status independent from workload status.

## 2. Scope, eligibility and access

- Manual analysis accepts any positive iteration count in one workload row:
  **1-4 iterations show only per-iteration values; 5 or more show percentile
  summaries and plots.** For a Factory UI analysis request, combine precisely
  the completed trigger identities provided by the UI; the threshold applies
  to their combined iteration count. Never add another run or profile. Outside
  that explicit UI request, do not combine separate invocations. The existing
  unattended runner's automatic invocation threshold remains more than 5 iterations.
- Results must contain execution evidence for `power_light` or `perf_utc`.
  Analyze power only from `power_light`, performance only from `perf_utc`,
  and both when both ran. `run_report` or a run-type label alone is insufficient.
  Never enable tools retroactively or claim uncollected measurements.
- Wait for genuine invocation completion. A premature dashboard Complete state,
  runner exit, or one completed iteration is not proof that all iterations ended.
  Active markers, missing metadata, ambiguous retry mapping, or conflicting
  identities block analysis; do not manufacture `run_info.csv`, weaken checks,
  drop failed folders, or substitute passing folders from another invocation.
- Power calculations require a verified device family and an accessible
  calculation script. Use the bundled `utilities\power_calculation.py` by default;
  it implements the supplied Pantherlake, Cadmus, and Heracles formulas.
  A user-supplied `power_calculation_script` overrides this default; inspect it
  before use and pass its actual path to `--power-calculation-script`. Custom
  scripts must expose `calculate_power(csv_file, device_name)` returning a tuple
  of SoC, Total, Memory and Display power in Watts (`None` for unavailable values).
  Accept a supplied device name or verified run metadata; never guess a family
  or replace an invalid custom script with the default. Unsupported/missing-rail
  calculations remain unavailable rather than being zero-filled.
- Percentile styling references are in
  `C:\Users\admin\Downloads\percentile plot`. Read these as examples only; do
  not execute their hardcoded datasets or output paths, or copy that data into
  reports. Use the actual workload measurements.

The actual analysis identity needs read access to selected logs, CSVs, metadata,
calculation scripts and comparison manifests; read/execute dependency access;
and write access to the actual output folder. Do not change identities, ACLs,
execution policy, services, DUT state or permissions to pass a gate.

## 3. Shared implementation and defaults

Use the shared helper for interactive and unattended reporting. Do not build a
parallel aggregator or implement reporting formulas in the agent.
The runner invokes this same helper for eligible jobs with `analysis.enabled=true`.
No model, active VS Code session, interactive Office session, or new task is
needed for unattended analysis.

Discover an actual Python executable, preferably an existing dedicated analysis
venv; never resolve a pyenv shim as python.exe. Run `--check-dependencies`.
Dependencies are declared in `tools\requirements-analysis.txt`. If missing, use
an approved dedicated venv; do not install into a shared toolchain or alter the
task identity, ACLs, execution policy, or environment to work around access.
Install repository-declared requirements only after a missing-dependency failure
and explicit approval, in that dedicated environment only. Never upgrade shared
Python/pip or change live jobs/schedules to fix analysis. Unattended paths must be
absolute and accessible to the actual task identity.

Invoke with an argument array, not an assembled command or eval. Analyze:

```text
<python.exe> -B <analyze_workload.py> --result-dir <result-folder> --workload <name> --profile <profile> --plan-id <id> --scenario-id <id> --iterations <N> [--power-calculation-script <script.py> --device-name <verified-family>]
```

For a Factory UI request with multiple triggers, pass `--invocations-json` as
one argument containing the exact provided JSON array. Each object has only
`result_dir`, `workload`, `profile`, `plan_id`, `scenario_id`, and `iterations`.
Do not combine this option with single-invocation options. The helper validates
each trigger and compatible measurement settings, retains each iteration,
and writes the combined report in the first trigger's result directory.

Compare (do not mix with single-invocation flags):

```text
<python.exe> -B <analyze_workload.py> --baseline-manifest <explicit-baseline.json> --candidate-manifest <explicit-candidate.json>
```

Resolve all placeholders before invocation. Comparison writes beside the
candidate manifest with both run identities in the filename. Single-run reports
stay beside iteration folders. Identical verified reports are reused; conflicts
receive an unused numeric suffix. Never overwrite/delete existing reports or
sources. Unversioned legacy manifests require an explicitly requested
analysis-only upgrade from existing raw results; do not silently regenerate them.

## 4. Fixed workflow

### A. Resolve and validate

Resolve exact mode, identities, paths, metadata and tool evidence. Check
dependencies/access without executing workloads or altering DUT state. For
compare, verify manifest schemas and all recorded source/output hashes first.

### B. Analyze or compare

- **Analyze:** verify exactly N terminal identity-matched iteration folders for
  each supplied trigger, then invoke the helper once. Retain blank failed/missing
  values and outliers. The UI's explicit trigger list is the only permitted group.
- **Compare:** require the same workload, compatible measurement tools/settings
  and matching units. Match by metric group, exact name/occurrence and unit.
  Different calculation-script hashes block calculated-power comparison.
  Different profiles/devices/architectures are explicitly disclosed; deltas
  must not be presented as isolated software regressions.
  Missing compatibility metadata or unmatched metrics makes output partial,
  not assumed comparable. Never pool iterations across identities.
- Compare P50/P70/P90, CoV and sample counts. Absolute changes are candidate
  minus baseline; percentage changes divide by the absolute baseline. Zero
  baseline percentages are unavailable. CoV deltas are percentage points.
  Direction means increase/decrease/unchanged, never an automatic winner,
  improvement/regression classification or statistical-significance claim.

### C. Verify, reuse and report

The helper reopens Excel/PowerPoint, validates iteration/metric/slide counts,
and validates the versioned result schema before saving its manifest.
Check actual files and returned identities/counts; process exit alone is not
proof that all measurements are valid. Exit 0 means pass, 2 means partial, and
1 means blocked. Normal CLI operations return one JSON object on stdout;
diagnostics go to stderr. `--help` is human-readable.

Recover from existing results only. If blocked, report performed/unperformed
checks and exact missing inputs/access. Never retry a workload to repair reports.

## 5. Artifact contracts

### Single-run Excel

Save `<workload>_plan<PlanID>_scenario<ScenarioID>_analysis.xlsx` directly in the
selected result folder, next to the iteration folders. For 5 or more iterations,
the `Metrics` worksheet has these columns, extending through the actual N:

```text
metric | it1 | it2 | it3 | ... | itN | P50 | P70 | P90 | CoV
```

For 1-4 iterations, keep only `metric | it1 | ... | itN`, with no percentile or
CoV columns. Return every available metric and its individual iteration
values in the UI, not percentile summaries or plots. Missing values stay blank.
Do not restrict results to a predefined metric list or add rows for absent metrics.
The UI includes the collected power rails, supported calculated power, and
performance metrics in the same groups and order as the analyser workbook.

Keep `Metrics` columns unchanged. Add a `Summary` sheet with run identity,
requested/completed/passed counts, complete/incomplete metric counts,
per-metric coverage and calculation outputs not emitted by the selected script.
Group `Metrics` rows in this order, with section headings and blank separators:
1. Every raw power rail from each `*power_light.csv`, excluding summary CSVs.
2. Per-iteration SoC, Total, Memory, and Display power calculations supported by
   the supplied script/device. Calculate before taking percentiles; do not
   calculate power from already-aggregated rail percentiles. Required missing
   rails are unavailable, never zero-filled.
3. Every performance metric from `*perfMetric.csv`, `*PerfMetrics.csv`, or the
   current `perf_utc\*PerfUtcMetrics.csv` output (case-insensitive).
   When present with perf_utc evidence, include existing Teams call-health FPS
   and video dimensions from `teams_call_health_info_rollup.csv`, retaining
   fps/px units. For power data, include estimated Battery Life in hours only
   from actual `Config.csv` design capacity and the script's per-run Total Power;
   never use a reference workbook's capacity or guessed battery metadata.

When invoked by the Factory UI's Analyse action, use all and only its registered
trigger identities/folders and request_id. No workload rerun or submission is authorized.
Return the actual shared-helper manifest through the `factory-ui` bridge's
`analysis_report` tool with that request_id. Propagate the bridge contract to
children. Report missing dependencies/calculation inputs using ask_user in the
same session; do not silently install or substitute another folder. Do not mark
analysis complete until the host accepts the validated report.

Preserve metric names, occurrences, order, and units (power W, UTC duration ms).
Repeated measurements within an iteration are separate occurrence-qualified
rows, not silently summed or averaged. Missing/failed iteration values are
blank and excluded from statistics; never renumber columns to hide gaps.
Keep outliers in statistics. The `Sources` and `Notes` sheets record iteration
mapping, statuses, source paths, formula/script provenance, and data-quality
issues without dumping credentials or full profiles/logs.

Use inclusive linear interpolation, matching the reference NumPy percentile
curves / Excel PERCENTILE.INC: sorted position `(n - 1) * p` for p=.5/.7/.9.
Use population CoV, matching the reference population standard deviation:
`STDEV.P(values) / ABS(AVERAGE(values))`, displayed as a percentage. CoV is
unavailable for a zero mean or no valid values. Report valid sample counts.

### Single-run PowerPoint

Save a `.pptx` beside the Excel file, not just loose plot images. For 1-4
iterations use per-iteration value tables without charts. For 5 or more use an overview
slide plus one readable percentile chart per metric, grouped like Excel:

- Percentiles 0-100 on X; actual value and units on Y.
- A percentile curve, sorted raw observations, and highlighted 1.5 x IQR outliers.
- P50, P70, and P90 markers and values, valid n/N, and CoV.
- Correct workload/PlanID/ScenarioID context; no invented comparison datasets.

The helper uses editable native scatter charts, so unattended reporting does
not launch PowerPoint or Excel. Do not use image-generation tools for charts.

### Comparison outputs

Use `<workload>_baseline_plan<B>_scenario<S>_candidate_plan<C>_scenario<T>_comparison`
with `.xlsx`, `.pptx`, `.json` extensions and numeric suffixes only on conflicts.
Excel has `Summary`, `Comparison`, `Sources`, `Notes`; show both sample counts,
percentiles, absolute/% changes, CoV/percentage-point changes and neutral P50
direction. PowerPoint has an overview plus one editable overlaid percentile
chart per metric, retained raw observations/outliers and both n/N/CoV summaries.
Unmatched metrics remain visible as unavailable on the missing side.

### Versioned JSON

Both CLI results and saved manifests use `schemaVersion: 1` and the same fixed
top-level keys, enforced by the helper's `validate_result`:

```text
schemaVersion, kind, status, workloadStatus, context, counts, tools,
metricCount, metrics, issues, excel, powerpoint, manifest, outputHashes
```

`kind` is `analysis`, `comparison`, or `dependencies`. `status` is `pass`,
`partial`, `blocked`, or `skipped`. `counts` always has requested/completed/
passed/failed/terminated/skipped; unverified counts are null, never invented zero.
Analysis metrics carry ordered per-iteration values, valid/requested sample
counts, units and P50/P70/P90/CoV (null for 1-4 iterations). Percentile comparisons
require at least 5 iterations in both invocations. Comparison metrics carry both source metrics,
deltas and neutral direction; root counts refer to the candidate, with baseline
counts/identity in `context.baseline`. `context.sources` and `outputHashes`
record provenance. Missing artifact paths are null, not success-shaped promises.

## 6. Predictable response and boundaries

Always return these labels in this order, using actual helper results:

```text
Analysis status: <pass|partial|blocked|skipped>; mode: <analyze|compare>
Workload status: <observed status, separate from analysis>
Identity: <workload/profile/PlanID/ScenarioID; both roles for compare>
Iterations: <requested/completed/pass/fail; valid sample range and exceptions>
Measurements: <verified tools; metric count; unsupported/unavailable outputs>
Artifacts: <absolute Excel, PowerPoint, JSON links, or not created>
Issues: <data-quality/compatibility issues, or none>
Next step: <specific blocker/action, or none; no rerun authorized>
```

Never report partial as pass, omit the output folder, invent n/N or deltas,
claim unsupported improvements, expose credentials/full profiles/log dumps,
or change execution state. Prefix failures with ` ERROR - `. Register the actual
Excel/PowerPoint/manifest deliverables when created; do not register intended
paths or scratch files. Editing this agent does not authorize report generation,
comparison selection, dependency installation or workload execution.
