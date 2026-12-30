# HOBL Factory Control Room

A local browser dashboard for the repository's Windows factory:
**specgen → human CSV approval → workloadgen → workload-execute**.
It supervises Agency rather than implementing a second workload or submission engine.

## Launch

From the HOBL repository in PowerShell:

```powershell
.\utilities\open_source\scenario_automation\factory_ui\start.ps1
```

Requires Python 3.10+ and an authenticated `agency` executable on PATH. No Python
packages, Node, frontend build, or database service are required. The launcher
discovers the repository's embedded Python first, then `pyenv which python`.
Use `-PythonExe <actual-python.exe>` for another installation.

The host opens the browser and runs Agency as a hidden managed child, in this
checkout, under the signed-in operator. Keep the host running. It is not
installed as a SYSTEM Windows Service. On startup it checks ACP without sending
a model prompt. **No factory work starts until Start AI Factory.**

Try the complete question/draft/approval/results interaction without Agency:

```powershell
.\utilities\open_source\scenario_automation\factory_ui\start.ps1 -Demo
```

Fixture mode cannot start real runs. The **Explore demo** button is also
available in normal mode. Demo data is labeled and never writes a finalized CSV,
generates a workload, schedules tasks, sends mail, or contacts a DUT.

Optional switches: `-Port`, `-DataDir`, `-NoBrowser`. Use the printed launch URL
to connect another browser on this host. Do not share that URL: its fragment
bootstraps an HttpOnly, SameSite session cookie. The host binds only to
`127.0.0.1`; remote hosting and multiple operators are out of scope.

## Workflow

1. **New run:** enter workload name/definition, author, explicit DUT profile,
   execution intent, measurement type and counts. Load profile basenames from
   the verified directory; no DUT is selected automatically. Enter the definition
   directly; there is no reference-file intake.
2. **Start AI Factory:** one click validates and starts the selected operation,
   without a second input-review screen. Schedule/email fields are conditional;
   inactive values are omitted. Inputs are locked while startup is pending,
   repeated clicks are suppressed, and an explicit retry of unchanged inputs
   reuses the same start token. There is no automatic retry after an uncertain
   acknowledgment. Advanced settings retain the existing orchestrator contract.
   To execute an existing scenario again, choose **Reuse scenario** from the
   navigation, run history page, or a completed run. Select a scenario previously
   generated and executed through this UI, review its prefilled profile, mode,
   measurements and counts, then click **Start execution**. This starts
   `workload-execute` directly: no specgen, workloadgen, CSV rewrite or scenario
   regeneration. The same scenario can be selected repeatedly.
   Each execution has a separate run, fresh invocation identities and its own
   results/analysis. Default testplan/task names are unique; old config paths
   are not automatically copied. Explicit advanced overrides remain available.
   A completed source run's idle agent session is closed before reuse; active
   turns, pending questions and in-progress analysis are never interrupted.
   The host verifies the original approved spec and all four registered scenario
   files at review/start and pins them for execution handoff. Missing or changed
   files block reuse explicitly rather than regenerating them. Scenarios not
   previously generated and executed by this UI, and demos, are not offered.
3. **Live workspace:** follow the compact pipeline and reported active agents
   and models. Pending clarification and permission questions appear when
   needed; there is no log stream, inspector, technical tab set or general chat
   composer. Polling preserves unfinished answers. Parent questions and
   relayed child questions resume the same ACP request/session.
4. **Specification:** inspect all seven columns and the original CSV, including
   multiline literal text. Approve only the current revision/destination, or
   request changes. The expandable table retains all seven columns; raw CSV and
   download remain secondary controls. The corrections form opens on demand.
   Approval is not execution permission. The bridge verifies
   saved content before recording the spec or accepting a generation handoff;
   execution handoff requires all four reported scenario files.
5. **Results:** results, analysis controls and reports appear only on the
   Results Analysis page. Click **View results analysis** or the **Results**
   pipeline step in a run to open that run's results there, or open separately.
   Select a run from the UI's run history; manual CSV and folder inputs are not
   offered. On host restart, older completed analysis
   views are rebuilt from their validated manifest without running an agent or
   workload; matching report-artifact classifications are repaired. Missing or
   changed report/provenance files block that refresh explicitly.
6. **Analyse:** the executed-result box on the Results Analysis page offers an
   **Analyse** button when all configured trigger iterations have completed.
   Workload-execute must publish each actual invocation through `execution_result`
   with its workload/profile/PlanID/ScenarioID, core iteration count, observed
   completed count, collected tools, parent result folder and evidence source.
   All reported triggers belonging to the selected factory run are analysed
   together, with each iteration retained separately. The number of reported
   triggers must match the configured runs per trigger; missing or incompatible
   triggers block analysis instead of selecting other folders. Prepare,
   schedule-only, demo, incomplete runs and missing power_light/perf_utc
   evidence cannot start analysis. Execution or Results stage reporting may
   remain blocked; the issue stays visible and analysis does not clear it.
   The host still verifies each actual result folder and iteration evidence
   before launching analysis; active folders or missing evidence block it.

The results page leads with compact completed-trigger, reported-iteration and
passed-trigger counts. Expand **Plans and iterations** for the Plan ID, Scenario
ID and analysis-column mapping for each trigger. Completed execution evidence
and earlier Results-reporting blockers are kept in collapsed details once a
validated analysis exists; active blockers and analysis failures remain visible.
The run workspace and history use the recorded execution outcome, not the
connection state of an ended agent session. A matching validated report moves
earlier blocked Results messages into expandable history without deleting them
or changing the stored stage records. Missing triggers, failed execution and
unmatched analyses do not resolve blockers. Request notices can be dismissed
and clear when navigating to another view or successfully selecting a run.

The click invokes the repository's **dataanalysis** agent (through an idle
orchestrator session, or directly in a fresh analysis-only session if disconnected).
It uses the existing shared analysis helper and never submits or reruns workloads.
The host supplies its actual Python executable for a read-only dependency check
and analysis; missing dependencies require an approved dedicated environment.
Double clicks reuse the pending request. Dependency/calculation questions stay in
the same run workspace; use **Answer analysis question** to open them.

Power analysis uses the bundled
[power_calculation.py](../../../power_calculation.py) by default; no operator
Desktop/OneDrive script is required. A custom `power_calculation_script` can be
supplied to the agent when needed, and is passed to the shared helper's
`--power-calculation-script` override. Device-family metadata is still required.

The agent returns the saved manifest through `analysis_report`. Before display,
the host checks every reported trigger, per-iteration provenance, source/report
hashes, and Excel/PowerPoint locations inside the first approved result folder.
Missing or invalid reports are explicitly blocked, not treated as success.
The actual result folder must be an approved artifact root (or inside the repository
or UI data directory). No broad drive approval or remote document-state checks
are introduced. Older runs without an explicit invocation report cannot be
automatically mapped by timestamps; have workload-execute report their identity.

Results without registered invocation identities cannot be automatically
associated with an older run; investigate missing evidence rather than guessing.

The UI shows only metrics with collected values, without a predefined metric list
or rows for absent metrics. Like the analyser workbook, results are grouped as
**Power rails**, **Power calculations**, and **Performance metrics**, retaining
original names, occurrences, order and units. Empty groups are omitted.
Measured zero values remain visible; gaps within a collected metric stay blank,
without shifting iteration columns or inventing zeros.
For **1-4 iterations**, tables show per-iteration values (`it1` through `itN`),
without percentile summaries or plots. For **5 or more iterations**, the tables
also show P50/P70/P90, CoV and n/N. A **Percentile plots** section at the end,
after all metric tables, shows every available metric, grouped in the same order.
Click a plot (or focus it and press Enter) to open an enlarged view. Close it
with **Close** or Escape; its values and percentile markers stay unchanged.
Rails and nonstandard performance measurements are not
hidden in an "other" section. Reference measurements and battery capacity are
never copied into reports.

For 5 or more iterations, percentile plots use measured iteration values, inclusive interpolation over
0-100, raw observations, retained IQR outliers and P50/P70/P90 markers. Power,
milliseconds, fps, pixels and estimated battery hours retain their own units.
The Excel, editable PowerPoint and JSON report are downloadable from the result
box and stay in the actual result folder. Analysis status remains independent
from workload status. Restarting the host never replays an analysis request.

One live Agency session is supported at a time. Stop it before another real run.
The history list includes all runs recorded in the UI data directory.
History and pending requests survive browser reload. Reusing inputs requires a
new unused workload name, explicit target selection, and a new Start action.
Host restart marks unfinished sessions disconnected and expires their questions:
it **never** restarts a session or resubmits uncertain device work automatically.

## Visible progress and retained diagnostics

The run page deliberately shows only the current pipeline stage, reported active
or waiting agents and models, pending questions, actionable session errors, and
spec review. It does not show Logs, Tools, Artifacts or Device tabs, raw activity,
usage dumps, session identifiers or a general message box. The theme control is
an icon with an action tooltip. Results Analysis and Environment remain separate.

Explicit blockers and failures from orchestrator, specgen, workloadgen and
workload-execute appear as compact amber/red cards with agent, stage and reported
reason, including while the overall session is idle. These issues survive
activity updates, child completion, refresh and host restart. Only an explicit
working/finished report for the same agent/stage clears that issue; answering a
question is not proof of recovery and never triggers an automatic execution retry.
Questions in any stage use the existing forms, including parent-relayed child
questions. A stage message is not itself an interactive question.

The host retains these reasons independently of the bounded activity history
and restores older runs from explicit saved stage/error events. If no reason
was reported, the card says so. Messages are shown as literal text up to 4,000
characters with a truncation notice; full reports remain in diagnostics.
Ordinary logs, stderr, recoverable tool errors and natural-language guesses do
not create failure cards. Reporting depends on agents using the UI bridge:
the host brief requests actionable blocked/failed messages and proper questions,
but cannot recover an unreported cause from arbitrary logs.

Models are shown only when reported for that agent; an unavailable child model
is not replaced with the parent's model. Child identities in ACP metadata are
preserved. Because this runtime does not send child model configuration over
ACP, the host also incrementally reads only child lifecycle identity/model fields
from the launched session's `events.jsonl` under
`$COPILOT_HOME\session-state` (default `~\.copilot\session-state`). This read-only
fallback does not retain message/thought content or scan other sessions. If the
journal is unavailable or has no model, the UI shows **Model not reported**.
Named stage cards are not duplicated while matching runtime children are active;
simultaneous children retain their individual models.
Agent names that have not been supplied
are labeled as unreported. Foreground idle, process exit, scheduling and
submission do not establish DUT success.

The host still persists ACP messages/tool events, configuration, stage reports,
file references, sourced device observations, and any ACP usage reports. These
support history and correlated results without cluttering the workspace.
Artifact access and event-export APIs remain authenticated even though they are
no longer exposed as run-page tabs. Large log previews remain bounded to a
labeled final 8 MiB; other text previews are limited to 8 MiB.

Device observations remain agent-reported V2/HOBLweb evidence, not independent
telemetry. ACP `used`/`size` describes context occupancy, not billing. This build
rejects `--usage-output-file` together with `--acp`; the host does not use it,
invent dollar costs, or convert tokens/credits into currency.

### Running iterations and result collection

Results Analysis shows **Execution progress** while a workload is in progress,
including the reported cycle, PlanID, ScenarioID, one-based core iteration
statuses, evidence source and last-report timestamps. Agent `device` updates can
include `scenario_id` and `iteration_statuses` (`iteration`, `status`). Statuses
are `queued`, `running`, `pass`, `fail`, `terminated` or `skipped`. Updates merge
by invocation and iteration, persist across reload, and retain earlier cycles.
Unreported iterations are **Not reported**, not assumed queued or running.
Ten cycles of one core iteration are never displayed as ten core iterations.
Legacy observations still show their reported cycle/count text; they do not
identify the next running iteration. A disconnected host shows last-reported
progress, not current live state.

Waiting for remaining iterations is normal execution progress, not a blocker.
When execution is explicitly working, a results-only blocker does not change
the primary run status to Blocked: execution remains **Running** and the actual
reporting/approval warning remains visible separately. Real execution blockers
and failures still take priority. Analyse stays disabled until execution and
result collection finish; no completion or success is inferred from progress.

**Stopping Agency, closing the browser, or stopping this host does not cancel
remote plans, disable scheduled tasks, or stop DUT applications.** No remote
cancel button is provided. Prepare mode does not authorize submission or
scheduling. Target/scope/permission changes require a new input submission.

The bridge is a reporting and handoff-validation protocol, not OS containment of
an allow-all agent. Enterprise policy, native sign-in and UAC remain in force.
No credentials are requested or profile contents displayed. Structured
credential keys in event payloads are redacted; arbitrary tool text can still
contain sensitive data, so review logs before exporting/sharing.

## Local state and artifact access

Run records, event history and decisions are in
`%LOCALAPPDATA%\HOBL\factory-ui\factory.sqlite3`, unless `-DataDir` is supplied.
Do not run two host instances against the same data directory.

File previews require an artifact reported for that run, resolved inside the
repository, UI data directory, or an explicitly approved additional artifact
root. Add specific existing external results/log folders before starting.
Paths are resolved before containment checks, including links. Do not approve a
whole drive or home directory. Manual folder and CSV selection are not offered.

## Validation

From the repository root:

```powershell
.\downloads\python_embed\python.exe -m unittest discover -s utilities\open_source\scenario_automation\factory_ui\tests -p test_*.py -v
```

Opt-in browser test, using a discovered Edge/Chromium executable and an isolated
temporary browser profile (no third-party Python packages):

```powershell
.\downloads\python_embed\python.exe utilities\open_source\scenario_automation\factory_ui\tests\browser_smoke.py --browser "<actual browser executable>"
```

Opt-in actual Agency transport test:

```powershell
.\downloads\python_embed\python.exe utilities\open_source\scenario_automation\factory_ui\tests\runtime_probe.py
# The following also spends normal model usage, but performs no factory/DUT work:
.\downloads\python_embed\python.exe utilities\open_source\scenario_automation\factory_ui\tests\runtime_probe.py --prompt
```

The diagnostic automatically answers only its synthetic `diagnostic_reply`
questions and rejects its synthetic CSV draft. It never approves or saves a spec.
The normal dashboard never automatically answers questions or approvals.

The browser smoke test redirects real-start requests to isolated fixture runs
inside the test only. It checks direct start, duplicate clicks, lost
acknowledgments, spec correction/approval, refresh, run isolation, both themes,
and desktop/mobile layouts without launching Agency or contacting a DUT.
