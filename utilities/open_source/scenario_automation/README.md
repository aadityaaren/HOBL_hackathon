# HOBL Scenario Automation

This folder contains read-only helpers and the standard workbook template used by the `hobl-scenario-author` Copilot CLI custom agent.

## Scope

The custom agent creates one new, self-contained keyboard scenario from an Excel workbook. It writes every step directly into the scenario JSON and does not create or use reusable `_library` components.

The helper programs do not generate or modify scenario files:

- `workbook_reader.py` extracts and structurally validates workbook contents.
- `scenario_validator.py` validates files authored directly by Copilot.

## Library catalog for SpecGen and WorkloadGen

The CSV agents can reuse libraries only within the current platform's
`scenarios\<platform>\_library`. This is separate from the Excel author below,
which remains self-contained and does not permit Includes.

The generated [Windows library table](catalogs/windows.md) provides searchable
source descriptions and behavior previews. Its [JSON index](catalogs/windows.json)
also records parameter declarations, action types, nested Includes, asset
references and hashes of library files. It is an evidence index, **not a reviewed
capability allowlist**: descriptions and names alone never establish suitability.
Preconditions, resulting focus, side effects, timing and parameter consumption
must be checked in shortlisted implementations and their dependency closure.
Long evidence previews are marked/truncated; inspect source before selection.

Using a verified Python 3 executable (prefer the repository embedded Python,
otherwise `pyenv which python`):

```powershell
<python> utilities\open_source\scenario_automation\library_catalog.py search --platform windows --query "Word launch"
<python> utilities\open_source\scenario_automation\library_catalog.py verify --platform windows --path "scenarios\windows\_library\run_command"
```

`search` is bounded (default eight candidates; refine the query or set `--limit`)
and does not execute/import libraries or write files. `verify` checks the selected
libraries' file inventories/hashes and nested Includes, returning a dependency
manifest. It detects changed/missing/added files, unresolved/cross-platform
Includes and cycles. It does not prove semantic compatibility, validate UI
readiness, or establish that a missing asset will be created by an earlier capture.
Those are agent review requirements. Read-only cataloging never runs library code.

After intentionally changing or adding libraries, maintainers can regenerate and review
the tracked table/index:

```powershell
<python> utilities\open_source\scenario_automation\library_catalog.py build --platform windows
```

Generation is deterministic. Review index issues rather than treating a successful
build as proof all libraries are usable. The same commands support `--platform macos`;
if no saved catalog exists, search/verify build an in-memory index without publishing
files. Only the Windows catalog is pre-generated here. Missing roots and stale or
incompatible automatic matches lead to keyboard fallback in SpecGen, with reasons.
An explicit keyboard-only request skips library reuse. WorkloadGen never silently
changes a finalized CSV when a selected library fails verification.
New libraries do not appear in an existing saved catalog until it is regenerated.

## Start the custom agent

From the repository root:

```text
copilot
/restart
/agent hobl-scenario-author
```

Then provide the workbook:

```text
Generate a HOBL scenario from @C:\path\to\scenario.xlsx
```

`hobl-scenario-author` is a **custom agent**, not a skill. Do not run
`skill(hobl-scenario-author)` or `/skills hobl-scenario-author`.

After adding or changing the agent file, use `/restart` or exit and reopen
Copilot CLI before selecting it. You can also start it directly:

```powershell
copilot --agent hobl-scenario-author --prompt `
    "Generate a HOBL scenario from @C:\path\to\scenario.xlsx"
```

## Workbook

Start with `templates\HOBL_Scenario_Automation_Template.xlsx`.

The `Scenario` sheet uses field/value rows:

| Field | Required |
|---|---|
| `name` | Yes; lowercase `snake_case` |
| `platform` | Yes; `Windows` or `macOS` |
| `description` | Yes |
| `author` | No |
| `capture_device` | No |
| `typing_delay_ms` | Yes; nonnegative |

The `Actions` sheet contains:

| Column | Meaning |
|---|---|
| `sequence` | Consecutive action number, starting at 1 |
| `scenario` | High-level description; enter it on the first row of a block and leave continuation rows blank |
| `actions` | One keyboard or wait operation without numbering |
| `inter-action_delay_seconds` | Nonnegative delay after this action |
| `expected_result` | Review-only expected outcome |
| `enabled` | `TRUE` or `FALSE`; blank means enabled |
| `notes` | Optional author context |

Example:

| sequence | scenario | actions | inter-action_delay_seconds |
|---:|---|---|---:|
| 1 | Launch PowerPoint | Press the Windows key | 1 |
| 2 |  | Type PowerPoint | 1 |
| 3 |  | Press Enter | 5 |

Each row must contain exactly one operation. A blank `scenario` cell inherits the nearest nonblank scenario above it.

## Read a workbook

Use the repository embedded Python when present. Otherwise resolve pyenv Python with `pyenv which python`.

```powershell
<python> utilities\open_source\scenario_automation\workbook_reader.py `
    C:\path\to\scenario.xlsx
```

The command writes normalized JSON to stdout and does not create files.

## Validate an authored scenario

```powershell
<python> utilities\open_source\scenario_automation\scenario_validator.py `
    scenarios\windows\powerpoint_launch `
    --workbook C:\path\to\scenario.xlsx `
    --hobl-runtime-check
```

Validation rejects includes, reusable-library references, external assets, unsupported action types, malformed files, and workbook/action-count mismatches.
