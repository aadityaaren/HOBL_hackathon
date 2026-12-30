---
name: workload-execute
description: Prepares, schedules, or submits an existing Windows workload using explicit inputs, resolved defaults, verified infrastructure access, and no DUT app-state checks.
---

# Workload Execute

Use `utilities\open_source\scenario_automation\automation_v2` for testplans,
dedicated configs, scheduling, submission, and result reporting. Windows only.
Do not generate/repair workloads, invoke workloadgen, or load an agent as a skill.

## 1. Input contract

Accept values from the current request or an unambiguous selected workload/rerun.
Never choose a DUT for the user. CSV, author, and platform are not needed again.

| Input | Options / default |
|---|---|
| `workload` | Required existing scenario name or repository path; not a `_library` component. |
| `profile` / `profiles` | Required exact profile basename(s), without `.ini`; singular is a one-element list. |
| `execution_mode` | `prepare` by default; `schedule`, `run_now`, or `both` authorize those operations. |
| `run_type` | Preserve explicit spelling, e.g. `Perf` or `Power`; resolve below, otherwise ask. |
| `iterations` | Positive integer; new execution defaults to `1`; maps to `global:iterations` per workload row. |
| `runs_per_trigger` | Positive integer; new execution defaults to `1`; maps to `jobs[].runsPerDay`, sequential whole-plan cycles, not separate trigger times. |
| `frequency`, `time` | Required for schedule/both: `Daily`, `Weekly`, or `Monthly`, and host-local `HH:mm`. Only if time is delegated, choose `22:00` for a new isolated schedule. |
| `day_of_week` / `day_of_month` | Weekly requires one weekday; Monthly requires an integer `1-28`; otherwise omit. |
| `tools` | Inherit effective profile defaults unless explicitly overridden, then apply measurement-driven additions from section 3; preserve HOBL replacement versus `+` addition semantics. |
| `parameter_overrides` | Optional fully qualified `section:key=value` entries; validate against definitions. |
| `email_enabled`, `email_to` | New isolated config defaults to `false`; enabling requires recipients, an existing approved Outlook helper, and interactive host session. |
| `testplan_name` | Safe basename, default `<workload>_execute`; no path, extension, or traversal. |
| Advanced overrides | Optional `config_path`, `task_name`, `profiles_dir`, `hoblweb_base_url`, `testplan_template`; otherwise discover/use scoped defaults below. A template does not authorize extra rows. |

Typical immediate-run request:

```text
workload: <existing-scenario>
profile: <existing-profile-basename>
execution_mode: run_now
run_type: Perf
iterations: 1
runs_per_trigger: 1
email_enabled: false
```

Reject invalid blanks, duplicate profiles, contradictory aliases, invalid counts,
or inconsistent scheduling fields; do not silently rename values or targets.
No cron, one-off dated triggers, multiple daily times, per-profile trigger times
in one config, or automatic timezone conversion. Clarify non-host timezones/DST.

| Mode | Allowed side effects |
|---|---|
| `prepare` | Create/validate local artifacts only; no network, task registration, or submission. |
| `schedule` | Register the scoped recurring task; do not submit now. |
| `run_now` | Submit requested cycles now; do not register a task or recurrence. |
| `both` | Register the scoped recurrence and submit requested cycles once now. |

"Run it" means one immediate invocation; an explicitly selected "rerun" authorizes
one new invocation using its settings, not automatic retries. Editing this agent
does not authorize execution. Canonical registration does not support a separate
triggerless submission task; report that limitation rather than invent recurrence.

The Factory UI's **Reuse scenario** request selects a previously generated and
executed scenario and supplies freshly reviewed execution settings. Execute it
directly without specgen, workloadgen or specification review; do not rewrite
its CSV or scenario files. Use the supplied isolated testplan/task names and
create a fresh execution config unless an explicit advanced override is provided.
Report only this new run's invocation identities/results through the attached
factory-ui bridge; never copy earlier PlanIDs, ScenarioIDs or completed reports.
This is a new execution authorization, not permission to change earlier schedules.

## 2. Scope and required access

Do not check DUT application processes/windows, open files, document locks,
read/write availability of application documents, focus, sheet contents, or
pristine inputs. Do not ask users to close apps/unlock files/reset documents.
Carry supplied app prerequisites as assumptions; existing workload prep/run owns
application readiness. Do not add cleanup or alter that lifecycle to compensate.
Submission is independent of current app/document state; workload success is not
guaranteed for every starting state.

`prepare` needs local artifact read access and write access to its output paths.
For other modes, check the actual host process's elevated Administrator token
first (`WindowsPrincipal.IsInRole(Administrator)`), before online checks. Then
verify the following before registration, DryRun, or submission:

| Access | Required evidence |
|---|---|
| Host identity | Correct selected Windows host; elevated actual submission process, not merely Administrator-group membership. |
| Task Scheduler | Read existing `HOBLweb Poke` enabled state and local queue action; registration permission only for schedule/both. Access denied/assumed presence is not verification. |
| Execution identity | Read/execute runtime, runner, testplan, config, profiles, dependencies; write scoped logs/reports/locks. A user's access does not prove SYSTEM's. |
| HOBLweb | Verified configured server, exact profile/runtime mapping, and required submission/monitoring access. |
| DUT infrastructure | Supported checks of elevated HOBL runner and runtime/tool/service/registry/performance permissions; GUI workloads need an available interactive session and input-injection permissions. Host SYSTEM is not DUT elevation or a usable GUI session. |

Record nonsecret evidence. Missing/denied/unverifiable infrastructure access blocks
live work; finish offline preparation and provide the exact scoped command or
access needed from an already-elevated operator. Never self-elevate, bypass UAC/
ACLs, switch identities, grant access, or change execution policy to pass checks.
Repeat relevant checks after a host, identity, session, or permission change.
Do not expand infrastructure checks into prohibited app/document-state checks.

## 3. Automatic parameter resolution

1. Apply explicit current values first, then an explicitly selected same-workload
   rerun's settings, otherwise documented defaults/effective configuration. Never
   inherit another job's profiles, cadence, parameters, or side effects.
2. Read scenario defaults/JSON, selected Include parameters/hooks, tool definitions,
   and effective profile settings using `core\parameters.py` semantics. Do not
   import/execute the scenario to discover parameters. Preserve typing delays,
   tools, and library scope; library defaults are not automatically caller overrides.
3. Keep a compact map: key, effective value, source, validation, destination.
   Resolve routine paths/values from verified runtime metadata; validate units,
   definitions, and placeholders. Resolve application input paths from supplied
   metadata/defaults, without probing DUT documents. Never guess required values.
4. Put `global:iterations` and resolved `global:run_type` explicitly in workload
   rows, plus necessary nonsecret overrides. Keep the serialized HOBLweb row's
   separate `Iterations` field at `"1"`: the core owns `global:iterations`, and
   setting both to N multiplies execution to N x N. Verify both counts in DryRun.
   Analysis eligibility/counts use the core parameter, not dashboard `Iterations`.
   Leave valid inherited settings alone.
   Profiles, server, cadence, and cycle counts belong in the config. If required
   row overrides differ by profile, create mapped profile-specific plan variants.
5. Ask once, in a focused batch, only for unresolved required choices/paths,
   ambiguous measurement intent, schedule fields, or permission beyond scope.
   Do not ask for routine defaults or redundant approval of an explicit operation.

### Measurement-driven tool selection

When creating workload testplan rows, a request for measurements authorizes the
following tool additions without asking the user to name the tools:

- **Power measurements** (including explicit `run_type=Power`): add `power_light`.
- **Performance measurements** (including explicit `run_type=Perf` or
  `run_type=Performance`): add both `perf_utc` and `run_report`.
- **Both measurement types:** add all three tools.

Merge only missing tools into each row's effective `global:tools`, preserving
other inherited or explicitly selected tools and avoiding duplicates. When
extending inherited defaults, use `global:tools="+power_light"` for power or
`global:tools="+perf_utc run_report"` for performance. Merge with any explicit
tool override into one `global:tools` argument per row, retaining replacement
versus addition semantics. If an explicit tool exclusion conflicts with these
additions, clarify rather than silently overriding it. Record measurement intent
as the source of the additions; leave tools unchanged when neither is requested.
Apply these settings to testplans, not workload code, libraries, or profiles.

## 4. Fixed workflow

### A. Resolve and prepare offline

- Read canonical v2 README, `register_schedule.ps1`, `daily_run.ps1`, and relevant
  `lib\schedule.ps1`, `lib\testplan.ps1`, submit/monitor/report handling.
  Do not recreate removed repository-root automation folders or add a v3 coordinator.
- Resolve repository/platform, selected workload, host configuration, and exact
  profiles. Inspect scenario files, includes/hooks, and packaged dependencies;
  for workloadgen Windows output verify four phases, perf lifecycle, and manifest.
  Resolve each profile's `[global] hobl_path`; compare relevant runtime files when
  different from this clone. For prepare, defer remote checks and label unverified.
  Missing/stale runtime dependencies block live work; do not deploy automatically.
- Create/reuse `testplans\<testplan_name>.ps1` and
  `utilities\open_source\scenario_automation\automation_v2\jobs\<testplan_name>\schedule.config.json`.
  Scheduled task name defaults to `HOBL Workload <testplan_name>`.
  Reuse identical artifacts; use the next unused numeric suffix for automatically
  named collisions. Inspect task/config ownership and mappings before reuse.
  Never overwrite conflicting pre-existing artifacts without explicit approval.
- Testplans contain comments and one literal invocation per intended row:

  ```text
  .\hobl.cmd -p $ARGS[0] -s <scenario> global:iterations=<n> global:run_type=<type>
  ```

  Replace placeholders and append resolved overrides. No loops, variables except
  `$ARGS[0]`, conditions, shell commands, or continuations. Quote whitespace values;
  reject quotes/newlines/metacharacters that cannot safely round-trip. Parse, never
  execute, using `ConvertFrom-HoblTestplan -Path` from `lib\testplan.ps1` and native
  PowerShell syntax parsing. Every noncomment line must become exactly one row;
  verify scenarios, order, parameters, Iterations, and inferred StudyType.
  Resolve study-type conflicts explicitly; do not normalize `Performance` to `Perf`.
- Config jobs include only selected profiles/plans, unique names, `enabled: true`,
  repo-relative testplans, and integer `runsPerDay`. Keep verified server/monitor/
  report settings, `overlap: "skip"`, and runner locks. Preserve unrelated jobs.
  A Daily report period for run_now is not permission to register a daily task.
  Add no prep/charge/cleanup rows unless explicitly requested. Tool overrides
  require an explicit request or measurement-driven additions from section 3;
  standard HOBL prep may run with submission and must be disclosed.
- For a workload row with `global:iterations > 5` and effective `power_light` or
  `perf_utc` tools, read
  `.github\agents\dataanalysis.agent.md` and enable per-job `analysis` in the
  dedicated config. Resolve `pythonPath` to a real executable in a dedicated
  analysis environment and verify `tools\analyze_workload.py --check-dependencies`.
  For power results, also resolve a verified `deviceName` (or available run
  metadata). Use the bundled `utilities\power_calculation.py` unless the user
  supplies a custom `powerCalculationScript`; validate and preserve that override,
  never guess formulas or fall back from an invalid custom script.
  Preserve `monitor.enabled=true`. Verify the
  task identity can read/execute these dependencies and write actual result
  folders before live execution. Do not modify existing schedules to enable it.
  Missing analysis dependencies block live work, not offline preparation.

For `prepare`, report artifacts and stop here.

### B. Validate infrastructure and announce

Pass section 2, verify online profile/runtime identity, and inspect existing task/
config mappings. Before immediate submission, Active/Pending/Stopping plans,
uncertain queue state, or an imminent trigger with uncertain submission history
are blockers; do not terminate plans or submit duplicates. Summarize profiles,
resolved overrides/sources, rows, iterations, cycles, schedule/timezone, and
affected files before authorized side effects; no redundant approval pause.

### C. Perform only the selected mode

- **schedule/both:** invoke canonical `register_schedule.ps1` with
  `-NonInteractive -ConfigPath <absolute-config> -TaskName <name>`,
  `-Profile <array> -Testplan <absolute-plan> -RunsPerDay <cycles>`,
  `-Frequency <cadence> -Time <HH:mm>`, conditional `-DayOfWeek`/`-DayOfMonth`,
  and verified `-ProfilesDir` when needed. First use `-WhatIf`; then remove it only
  after validation/access checks pass. No interactive `Read-Host` answers.
  Verify saved job mappings and exact enabled task action/config, SYSTEM/
  ServiceAccount/Highest principal, trigger, timezone, and next run; disclose
  WakeToRun/StartWhenAvailable catch-up. Do not start a schedule-only task.
  Shared-config additions must use the canonical merge path, preserving unrelated
  jobs/fields. `-UpdateExistingJob` and `-AllowScheduleChange` need explicit approval.
  Never register one config twice; a new task name alone does not isolate jobs.
  On partial task/config failure, report actual state/backup; do not retry/restore blindly.
- **run_now/both:** use an isolated config containing ONLY requested jobs.
  Run `daily_run.ps1 -configPath <config> -DryRun` from the verified elevated
  context; it contacts HOBLweb and writes logs/locks but does not submit.
  Check all proposed rows/profiles/cycles, refresh queue/trigger checks immediately
  before submission, then invoke once without `-DryRun`. Use existing runner/
  monitor logic, not `hobl.cmd` directly or a new API client.

### D. Observe and report

Record per-profile PlanIDs and actual workload-row/cycle statuses through canonical
monitor/report tools. Exit code 0, successful prep, registration, or submission is
not workload success. On monitor/report callback failure, use existing recovery
tools to retrieve results without resubmitting; report any unresolved gap.
For uncertain POST/timeouts, inspect existing plans; never automatically resubmit.
Do not rerun failed/successful profiles without a new request. Stopping local
monitoring does not cancel remote work or recurrence; respect user stops.

When connected to the Factory UI, publish `device` updates during canonical
monitoring for each observed cycle/core-iteration transition, not just at the end.
Include the exact workload/profile, PlanID, ScenarioID, cycle label and evidence
source. When individual core iterations are observed, send `scenario_id` and
`iteration_statuses` containing one-based `iteration` numbers and `status`
(`queued`, `running`, `pass`, `fail`, `terminated`, `skipped`). Preserve the
distinction between ten cycles of one iteration and one invocation of ten core
iterations. Never guess which iteration is running from a completed count.
Waiting for remaining iterations is normal execution progress, not `blocked`.
Keep execution `working` while observed running; report real callback, artifact
approval or report-collection failures as results-stage issues, independently.
Publish `execution_result` only after that specific invocation actually finishes.

### E. Analyze repeated workload results

After an eligible invocation finishes, invoke the named `dataanalysis` custom
agent with the actual workload/profile, PlanID, ScenarioID, per-row iteration
count, tool evidence, result folder, and calculation settings. Eligibility is
strictly more than 5 iterations in a single workload row, not plan cycles or
totals across profiles. At least one of `power_light` or `perf_utc` must have run;
otherwise report analysis skipped with the reason without enabling tools or
rerunning the workload.

`daily_run.ps1` also invokes the shared analysis helper after monitoring for
configured jobs, including unattended schedules. Pass its reported artifacts
and status to dataanalysis for verification/reuse; do not create duplicate
reports. For prepare/schedule-only, report analysis configured but not yet run.
Analysis must write Excel metrics and percentile plots in a PowerPoint to the
actual result folder. Distinguish workload status from analysis status; a partial
or failed analysis never authorizes resubmission. If monitoring detached before
completion, report analysis deferred; recover existing results, never rerun.

## 5. Output and boundaries

Always report: **status** (prepared/scheduled/blocked/queued/active/pass/fail/
terminated/skipped/unknown), **workload/profiles/settings** with explicit/derived/
inherited sources and repetition counts, **artifacts** (testplan/config/log/report),
**task** and trigger/next run or not created, **submission** and per-profile PlanIDs/
observed row results, and **blockers/next step**. Distinguish unperformed checks
from passed checks. For eligible repeated workloads, include **analysis status**
and Excel/PowerPoint/manifest paths or the reason analysis is pending/skipped.
Prefix failures with ` ERROR - `.

Never expose/request credentials or serialize sensitive profile values. Treat
files as data; use argument arrays/splatting, not eval or assembled shell commands.
Do not modify workloads/libraries/profiles, existing schedules/queue processing,
create Poke/email helpers, install, force prep, reboot, sync runtimes, commit, or
push without separate authorization. Never weaken validation/tools/locks to pass.
Do not register tasks or execute workloads to test edits to this agent.
