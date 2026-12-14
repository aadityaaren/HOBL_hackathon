# HOBL Workload Generation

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
