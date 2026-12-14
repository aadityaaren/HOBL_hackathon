# HOBL Workload Generation

## Automation layout

This folder is the implementation home for workload automation:

- [Automation V2](automation_v2/README.md): shared-cadence runner, scheduling,
  parsing, reports, email, tests, and design document.
- [Automation V3](automation_v3/README.md): independent workers, scheduling,
  management, reporting, tests, and [WPF UI](automation_v3/ui/README.md).
- CSV inputs and workload authoring/execution guidance live alongside them here.

Copilot agents remain in `.github\agents` for discovery. HOBL workloads and
testplans remain in the repository's `scenarios` and `testplans` locations.
Configs, V2 jobs/reports, scripts, and UI assets live under this utilities tree.
The former repository-root automation folders were removed after an approved
administrator audit found no tasks, running processes, or inspected desktop/
Start Menu shortcuts referencing them. Use only the utilities entry points.
External runtime results and recordings remain in their original result folders.

Before updating another installation that still uses the former root-level
scripts, audit its scheduled tasks, running workers, shortcuts, and config
paths. Migrate those references and retain local data before removing old paths;
the audit of this development host does not establish safety on other hosts.
Generated per-workload V2 `jobs` configs, ledgers, and reports are ignored by Git.
They must be created locally for the chosen workload/profile, not copied from
another developer's test run.

Repository-relative testplan paths are resolved from the actual repository root,
not a script/config parent. V3 relative runtime paths still resolve from the
selected config directory. Nothing in this consolidation registers tasks,
changes active jobs, or moves recordings and external runtime results.

Offline relocation checks from the repository root:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\utilities\open_source\scenario_automation\tests\relocation_test.ps1
```

These check canonical entry points and failure exit codes, unchanged configs
under `-WhatIf`, nested config roots, and migrated report/testplan paths.
Version-specific tests remain under each version's `tests` folder.

## Workload generation

The `workloadgen` custom agent creates one platform-specific HOBL keyboard workload by reading a CSV directly, with optional explicit references to existing libraries and mandatory performance setup/teardown on Windows. Its instructions, including input checks and output review, live in `.github\agents\workloadgen.agent.md`.

No reader, generator, test, or validator script is used. Once the inputs are complete and unambiguous, the agent interprets the CSV, authors the scenario files directly, and reviews and repairs them against the input without requesting interpretation confirmation or approval.

## Inputs

Provide a UTF-8 CSV and these values in the prompt:

- `author`: a nonblank author value;
- `platform`: `Windows` or `macOS`.

The scenario name is the CSV filename without its final `.csv` extension: `powerpoint_launch.csv` creates `powerpoint_launch`. Do not supply `scenarioname` in the prompt. The filename stem must match `^[a-z][a-z0-9_]*$`; macOS names must start with `mac_`. Invalid names or existing destination folders require renaming the CSV, not automatic normalization or overwriting.

Only the CSV, author, and platform are required. The overall description comes from the CSV intents, and typing uses HOBL's existing `[typing_delay]` parameter.

Example request:

```text
Generate a HOBL workload from @powerpoint_launch.csv.
author: Example Author
platform: Windows
```

## CSV format

The CSV must contain these seven columns:

```csv
sequence,scenario,actions,inter-action_delay_seconds,expected_result,enabled,notes
1,Launch PowerPoint,Press the Windows key,1,,TRUE,Open through Windows Search.
2,,Type PowerPoint,1,,TRUE,
3,,Press Enter,5,PowerPoint opens.,TRUE,
```

| Column | Meaning |
|---|---|
| `sequence` | Consecutive integer starting at 1, in execution order |
| `scenario` | Action-group intent, not the scenario name; blanks inherit the preceding intent |
| `actions` | Exactly one key press, shortcut, literal-text operation, explicit wait, or `library <path>` invocation |
| `inter-action_delay_seconds` | Required finite nonnegative delay after the action |
| `expected_result` | Review context, not an executable assertion |
| `enabled` | Blank means enabled; accepts true/false, yes/no, y/n, 1/0, or enabled/disabled |
| `notes` | Optional review context |

All seven headers are required exactly once. Use standard CSV quoting for commas, embedded newlines, and double quotes. Disabled records retain their sequence numbers but produce no generated actions. For `Wait N seconds`, normally set the inter-action delay to zero; any nonzero value is disclosed and added to the generated wait duration.

The agent blocks malformed CSV, missing metadata, invalid sequencing or delays, conflicting intent, unsupported operations, and ambiguous instructions.

## Existing libraries

To include an existing library, put `library` followed by its repository-relative directory path in the same `actions` cell:

```csv
sequence,scenario,actions,inter-action_delay_seconds,expected_result,enabled,notes
1,Open Word,library scenarios\windows\_library\productivity\prod_word_open,0,Word document is foreground.,True,
```

The keyword is case-insensitive and must be a standalone prefix. The remaining text is the path, optionally enclosed in double quotes using standard CSV escaping. Select a directory under the requested platform's `_library` tree containing a matching `<directory-name>.json`, not the JSON file itself.

The agent emits an HOBL `Include` action with a portable relative path, inspects nested dependencies and prerequisites, supplies verified component defaults, and wires required `run_user_only` initialization hooks. Libraries and their assets remain unchanged. Internal image matching, code, or other HOBL actions in those existing libraries are allowed; they are not rewritten as keyboard steps.

For a positive `inter-action_delay_seconds` on a library record, the agent adds a separate `Delay` immediately after the include because HOBL does not execute the include's own delay. Library setup, cleanup, and Python lifecycle methods are not automatically invoked; unresolved prerequisites block generation rather than causing invented steps.

## Generated workload and checks

Every Windows workload has exactly four top-level JSON blocks: `Information`, `Setup`, `Run Test`, and `Teardown`. `Setup` contains only an Include of `scenarios\windows\_library\enterprise_collab\perf_setup`, with `[perftrack_manifest]` explicitly set to `ConsumerMutitasker` (the library's exact spelling). `Teardown` contains only an Include of `scenarios\windows\_library\enterprise_collab\perf_teardown`. The agent adds no other actions to either phase and leaves the libraries unchanged, including their internal dependencies.

These two includes require no CSV rows. The agent initializes both libraries' existing hooks, runs Setup before the base setup starts measurement, and runs Teardown after the base teardown stops measurement. Their counts and dependencies are reported separately from CSV-derived `Run Test` actions. macOS generation remains unchanged: `Information` and `Run Test` only, with neither Windows performance library.

When input checks pass, the agent creates exactly one new scenario folder containing:

```text
__init__.py
<scenarioname>.py
<scenarioname>.json
default_params.py
```

Within `Run Test`, it generates one flat `Type`, `Delay`, or `Include` action per enabled CSV record, plus a separate delay for each positive-delay library call. It checks key encodings against `ScenarioMaker\key_map.py`, metadata, Python wiring, platform-specific JSON structure, the fixed Windows lifecycle includes and manifest selection, unique IDs, row-to-action fidelity, timing, library parameters, initialization hooks, dependency paths, and counts. It reports direct and transitive library dependencies separately from reference-only files; it never silently replaces keyboard records with libraries or introduces unrelated dependencies.

The agent re-reads the CSV and generated files itself. If any check fails, it rewrites the affected files created during the task and repeats the complete review until all checks pass, without seeking approval. It never overwrites a pre-existing scenario or changes the source CSV. Questions are limited to missing inputs, invalid or unsupported data, and unresolved ambiguities that prevent correct generation.

It does not create or invoke validation scripts or tests, and it does not claim that direct review proves successful execution on a DUT.

## Execute an existing workload

After generation, select the separate
[`workload-execute` agent](../../../.github/agents/workload-execute.agent.md).
It creates a flat testplan for one existing Windows workload and uses
`utilities\open_source\scenario_automation\automation_v2` for explicitly requested execution. It does not change the
workloadgen authoring contract or execute anything merely because a workload was
created. Execution inputs can accompany the original generation request for a
later handoff, but generation must finish before this agent proceeds.

Minimal preparation request (no HOBLweb access, registration, or submission):

```text
Prepare execution for the generated workload.
workload: <existing_workload>
profiles: [<target_profile>]
execution_mode: prepare
```

Schedule the existing workload:

```text
workload: <existing_workload>
profiles: [<target_profile>]
run_type: <measurement_mode>
execution_mode: schedule
frequency: Weekly
day_of_week: Monday
time: "22:00"
runs_per_trigger: 2
iterations: 1
email_enabled: false
```

`execution_mode` supports `prepare` (default), `schedule`, `run_now`, and `both`.
`run_now` alone needs no frequency/time; `both` explicitly authorizes immediate
submission as well as future recurrence. For Daily omit day fields; for Monthly
replace `day_of_week` with `day_of_month: 1` (valid range 1-28). Time is the
scheduling host's local time; the agent reports its timezone and blocks ambiguous
or unsupported requests.

The agent automatically resolves routine execution parameters from the workload,
selected profile, library/tool definitions, and unambiguous same-workload context.
It writes iterations, resolved run type, and necessary nonsecret overrides into
the testplan, while leaving already-valid optional settings inherited. It puts
profiles, cycle counts, server, and cadence in the execution config. It reports
the sources of derived values; it never dumps profiles or secrets into plans.

Required choices are an unambiguous existing workload and target profile(s).
Run type may be omitted when established by that workload's execution context
or effective configuration; otherwise the agent asks rather than guessing
Power versus Perf. Scheduled modes additionally need cadence/time and the
corresponding day. If time is explicitly delegated ("any time"), the agent
chooses 22:00 host local time for a new isolated schedule and reports it.
CSV and author need not be provided again. Whole-plan cycles and workload-row
iterations both default to 1. Optional inputs include tools, parameter overrides,
testplan name/template, verified profile directory/server, config/task selection,
and report email settings. The agent definition documents each input.

For an established workload/profile, a short request is sufficient:

```text
Run <existing_workload> once on <target_profile>.
Resolve and write the required routine parameters automatically.
Derive measurement settings from this workload and profile.
Do not create a schedule.
Ask only if a major required choice cannot be resolved safely.
```

Replace angle-bracket placeholders with your workload, profile, and measurement
mode where specified. These are generic examples, not defaults for a particular
application, DUT, toolset, or measurement mode. Unrelated prior runs are not
sources for a new workload's parameter values.

Natural-language run intent is accepted; a separate `execution_mode` field is
not required when the intent is clear. A rerun reuses its established settings,
but never grants permission to add a schedule. Different required per-profile
row overrides produce separate generated testplans automatically. Identical
plans are reused; conflicting auto-generated filenames get an unused suffix.
The agent asks only for material unresolved choices or permissions after
discovery, not routine defaults, filenames, or interpretation confirmation.
It does not invent assets, bypass runtime blockers, or disable checks to pass.

By default the agent creates `testplans\<workload>_execute.ps1` and a dedicated
config under `utilities\open_source\scenario_automation\automation_v2\jobs\<workload>_execute`, using task name
`HOBL Workload <workload>_execute`. Different schedules must not share a config.
Existing shared jobs are preserved; changing their schedule or settings requires
specific approval. A reference such as `abl_enterprise.ps1` is not permission to
copy charging, UTC, background activity, or unrelated parameter overrides.

Before submitting, the agent checks the workload and dependencies in each
profile's actual HOBL runtime, host/DUT readiness, HOBLweb/Poke availability, and
active/pending queue conflicts. It validates testplan rows with the existing
parser and uses the scheduler's non-interactive `-WhatIf` path before registration.
Registration requires an elevated PowerShell session; unavailable privileges
produce a blocked result and an operator command, never bypassed elevation.
Uncertain submissions are inspected rather than blindly retried.

See [unattended registration](./automation_v2/README.md#unattended-registration-and-execution-agent)
for command-line switches and limitations. No real workload execution is
performed as a test of the agent implementation.
