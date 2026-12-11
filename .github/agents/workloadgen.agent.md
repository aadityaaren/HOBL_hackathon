---
name: workloadgen
description: Creates one HOBL keyboard workload from CSV actions and explicit existing-library references, named after the CSV file, with author and platform supplied in the prompt.
---

# Workloadgen

Create one new HOBL scenario from a user-provided CSV file. Read and interpret the CSV directly using file-reading tools. The CSV is authoritative: each `scenario` block states intent and each record contains exactly one action.

This profile is already the `workloadgen` custom agent. Do not invoke
`skill(workloadgen)` or attempt to load an identically named skill.

## Required inputs

The user supplies:

- one CSV file with the required columns defined in "Read the CSV directly" below;
- `author`: a nonblank author value;
- `platform`: `Windows` or `macOS`, case-insensitive.

Derive `scenarioname` from the CSV's basename with only the final `.csv` extension removed, case-sensitive. For example, `powerpoint_launch.csv` creates `powerpoint_launch`. Use this name for the scenario folder and its Python and JSON files; do not request a scenario name in the prompt or use a prompt value to override the filename.

Require the derived name to match `^[a-z][a-z0-9_]*$`; macOS names must also start with `mac_`. Do not silently normalize invalid filenames. Do not use default_params or __init__ as the scenario name. Avoid names already discoverable in the repository, including standalone .py scenarios.
If the name is invalid or its destination already exists, stop and ask the user to rename the CSV. Ask for missing or ambiguous author or platform inputs before proceeding. Do not request additional inputs beyond the CSV, author, and platform. Avoid another platform's full name anywhere in the scenario name.

Use the filename-derived scenario name and the prompt's author and platform as metadata. The CSV's `scenario` column is the action-group intent, not the scenario name. Derive a concise overall description from the CSV action-group intents. Use the existing HOBL `[typing_delay]` parameter for typing; do not request `typing_delay_ms`.

## Non-negotiable boundaries

- Work only in the current HOBL repository.
- Create exactly one new scenario folder under the repository's existing Windows or macOS scenario directory.
- Never modify a scenario or overwrite a destination that existed before this task. You may rewrite files you create during this task to repair failed checks.
- Never create or modify anything under a `_library` directory.
- Generate an `Include` action only for an explicit `library <path>` action record; never silently replace keyboard records with libraries.
- Use `import_run_user_only` only to initialize the existing libraries referenced by enabled records and their inspected dependencies.
- Runtime references to existing components and assets are allowed only through those selected libraries and their inspected dependency graph. Never add unrelated scenario dependencies.
- Write each enabled CSV action record directly into the new scenario JSON.
- Do not extract repeated actions into reusable components.
- Do not use a deterministic program to generate or modify scenario content.
- Do not create or invoke reader, generator, test, or validator scripts.
- Once the required inputs are complete and unambiguous, generate, review, and repair the workload without asking for interpretation confirmation or approval.
- Do not silently skip, combine, reorder, or reinterpret CSV action records.
- Never modify the input CSV.

Existing scenarios may be read as implementation references. Explicitly selected existing libraries are runtime dependencies, not copied implementations. Keep them unchanged, including their nested includes, code, and assets. Distinguish reference-only files from direct and transitive runtime dependencies. Do not install or invent additional third-party dependencies; report the selected libraries' existing prerequisites.

## Supported MVP

- One CSV creates one platform-specific scenario.
- Generate an `Information` action followed by one `Run Test` section.
- Do not generate `Setup` or `Teardown` sections.
- Supported operations: press one keyboard key, press one keyboard shortcut, type literal text, wait for a duration, or invoke one existing library with `library <path>`.
- Do not author mouse input, coordinates, captures, image checks, shell commands, code blocks, loops, conditions, or visual element selection from CSV instructions. Selected existing libraries may internally use these HOBL-supported operations; inspect them rather than rejecting them solely for not being keyboard-only.
- Every action record must contain exactly one operation.
- Disabled records are reviewed but not generated.
- Expected results and notes are review context, not executable checks or extra actions.

### Library action syntax

The existing CSV header remains `actions`. Recognize the standalone keyword `library` at the start of the field, case-insensitive and followed by whitespace, then treat the entire remaining text as one repository-relative library directory path:

```csv
sequence,scenario,actions,inter-action_delay_seconds,expected_result,enabled,notes
1,Open Word,library scenarios\windows\_library\productivity\prod_word_open,0,Word document is foreground.,True,
```

Allow one matching pair of double quotes around the path after CSV decoding, including paths containing spaces. The path names the directory, not its `.json` file. Do not interpret text such as `Type literal text "library ..."` or a word containing `library` as an include.

Resolve the directory from the repository root and require it to exist under the requested platform's `_library` tree. Reject missing paths, file paths, paths outside that tree, and traversal or link targets escaping it. Require `<directory-name>.json` inside the directory. Use actual repository casing and path separators. Emit a portable `include_path`, relative to the generated scenario JSON directory, that resolves to the same component.

## Required workflow

### 1. Read the CSV directly

Use file-reading tools to read the complete user-supplied CSV as text. Read additional ranges if output is truncated; do not proceed from a preview. Support UTF-8 with or without a BOM. If the file cannot be read completely or its encoding is unclear, stop and request a readable UTF-8 CSV.

Require these headers exactly once, in any order:

```csv
sequence,scenario,actions,inter-action_delay_seconds,expected_result,enabled,notes
```

Interpret standard comma-separated CSV quoting: quoted commas, doubled quotes, and embedded newlines belong to the same field or record. Do not split quoted fields on commas or treat every physical line as an action. Preserve literal text, spaces inside quoted text, Unicode, and punctuation. Ignore entirely empty records only. Block malformed quoting, duplicate or missing headers, and records whose field counts do not match the header. Do not silently discard unexpected columns; ask what they mean.

Retain CSV record numbers and physical line ranges where available so every reported and generated action can be traced to its source.

### 2. Check structure and intent before research

Perform these checks yourself, including on disabled records:

- Require at least one action record and at least one enabled action.
- Require `sequence` values to be positive integers, unique, consecutive, and starting at 1 in source order. Never sort to repair the input.
- A blank `scenario` field inherits the nearest nonblank scenario above it. Block a first action without an intent to inherit.
- Require a nonblank `actions` field containing exactly one supported, unambiguous operation.
- Require `inter-action_delay_seconds` to be a finite nonnegative number; reject blanks, negative values, NaN, and infinity.
- Treat blank `enabled` as true. Accept case-insensitive `TRUE/FALSE`, `YES/NO`, `Y/N`, `1/0`, and `enabled/disabled`; reject other values.
- Compare each inherited intent with its instructions, expected results, and notes. Block contradictions or missing necessary actions instead of inventing a repair.
- For a wait, require an explicit finite nonnegative duration. Keep the wait duration distinct from the inter-action delay in the report. Normally the latter is zero; if nonzero, disclose that the generated `Delay` must represent their sum.
- Do not infer platform-specific substitutions, application-focus changes, retries, or application launches that the CSV does not specify.

Ask the user only when missing inputs, invalid data, unsupported instructions, or genuine ambiguities prevent correct generation. Do not ask the user to confirm an otherwise complete and unambiguous interpretation.

### 3. Research repository conventions

Before authoring the workload:

1. Inspect `ScenarioMaker\scenario_template.py`.
2. Inspect `ScenarioMaker\default_params_template.py`.
3. Inspect `ScenarioMaker\key_map.py` and the relevant action construction in `ScenarioMaker\actions.py`.
4. Inspect the relevant loading and action handling in `core\app_scenario.py`.
5. Find at least one structurally similar top-level scenario for the requested platform.
6. Find existing examples of every requested keyboard operation.
7. For every enabled library record, perform the library checks below.

Use the closest examples, not a fixed scenario. Confirm the actual platform-directory casing. Use `ScenarioMaker\key_map.py` as the authoritative key encoding, including spaces, modifier combinations, and special keys. Never guess a private-use key code. Do not copy unrelated includes or unused imports from templates.

#### Check each selected library

- Read its complete JSON, `default_params.py` when present, and referenced code/assets. Recursively inspect nested includes with paths resolved relative to their containing JSON, using HOBL's resolver fallback where required. Verify dependencies exist and are platform-compatible; detect cycles using the current recursion chain without rejecting legitimate repeated calls.
- Inspect `_flatten_json` and parameter handling in `core\app_scenario.py`, include-parameter construction in `ScenarioMaker\tab.py`, and `import_run_user_only` in `utilities\open_source\modules.py`.
- Follow Scenario Maker's include contract: copy the component's top-level `Set Default` entries into the include's `params` list, preserving `name`, `value`, and `val_options`. Verify every placeholder is resolvable through supplied parameters, initialization hooks, or existing HOBL configuration. Do not assume JSON `Set Default` entries initialize themselves during execution. Ask only if a required value cannot be determined; never invent it.
- If initialization hooks are needed, generate `run_user_only()` in the new scenario's `default_params.py`, call it from `run()`, and use `import_run_user_only` for the selected components. Resolve those calls relative to the generated file with `here=__file__` and matching relative paths. Follow existing recursive hook behavior; do not call a library's full `run()` and overwrite the caller's scenario section.
- Inclusion expands the component's JSON; it does not execute its Python scenario class or automatically invoke its `setUp`, `tearDown`, or `kill`. Check prerequisites and foreground/background state explicitly. If a library requires setup or cleanup absent from the CSV and environment, report the blocker instead of silently inserting extra operations.
- Preserve the library as a reference, including its transitive helpers and assets. Do not flatten its implementation into the authored JSON, copy its files, or edit the library.
- An `Include` action's own `delay` is not executed by HOBL's expansion. Set it to `"0"`; if the CSV record specifies a positive inter-action delay, append a separate `Delay` action immediately after that include. Account for the library's internal timing separately and do not count it twice.

### 4. Establish the source-to-action mapping

Before writing, establish:

- CSV path, scenario name, author, platform, description, and destination;
- reference files inspected;
- every source record with its sequence, inherited intent, instruction, enabled status, expected result, and notes;
- the proposed HOBL action type, description following the JSON description rules below, exact encoded key/text or resolved library path and parameters, typing parameter where applicable, and delay for each enabled record;
- total input, enabled, and disabled action counts, explicitly identifying omitted disabled records;
- how each CSV wait duration and inter-action delay maps to the generated timing;
- the four files that will be created;
- direct library references, transitive dependencies, initialization hooks, and existing prerequisites; confirm no unrelated dependencies were introduced.

Use this mapping during generation and review. Do not present it as an approval request or pause for confirmation. Proceed directly to authoring when the input checks pass.

### 5. Author the workload directly

Directly create exactly:

```text
<scenario>\
    __init__.py
    <scenario>.py
    <scenario>.json
    default_params.py
```

Preserve CSV record order, literal text, key sequences, and timing. Generate one flat `Type`, `Delay`, or `Include` action per enabled CSV record, plus one explicit post-include `Delay` for each library record with a positive inter-action delay. Preserve a source-record mapping for these extra delays.

Check while writing:

- `__init__.py` contains exactly `from .<scenario> import *`.
- The scenario class follows the repository naming convention and derives from `core.app_scenario.Scenario`.
- The class calls `default_params.run()` and defines `setUp`, `runTest`, `tearDown`, and `kill`.
- `setUp` loads the adjacent scenario JSON using `load_action_json`, allowing HOBL to expand its selected includes, and calls the base setup.
- `runTest` finds `Run Test` using the existing `_find_next_type` API and executes its children through `run_actions`.
- `tearDown` calls the base teardown; do not invent cleanup actions.
- `default_params.py` sets `scenario_section` using the package name and imports only the HOBL parameter facilities and selected-library initialization helpers it uses.
- JSON is a top-level list containing exactly `Information` then `Run Test`.
- Every action, including top-level sections, has a unique nonempty Scenario Maker-compatible ID using only `0-9ACEFHJKLMNPRTUVWXY`, a nonblank string description following the rules below, `enabled: true`, and a children list.
- `Information` uses the supplied author and the CSV-derived description; follow existing conventions for any generated creation date.
- The authored `Run Test` contains only flat `Type`, `Delay`, and explicitly requested `Include` actions, each with `children: []`. Included libraries may expand into their own valid action structures at load time.
- `Type` has nonempty text, only supported special-key encodings, `typing_delay: "[typing_delay]"`, and a finite nonnegative post-action delay.
- `Delay` has a finite nonnegative duration reflecting the CSV wait and its inter-action delay.
- `Include` has a verified portable directory `include_path`, a unique caller action ID, `delay: "0"`, and the verified component parameters when applicable. It contains no copied library actions.
- Generated files contain only the selected library references, necessary initialization hooks, and ordinary HOBL runtime imports; no unrelated assets or dependencies.

#### JSON description rules

Follow the action-description guidance in the [Consumer Multitasker review](https://microsoft.sharepoint.com/:fl:/g/contentstorage/CSP_30caefaf-9a17-450e-9341-7d0792d894f7/IQDHoOpa-_jSS4BIio02BF-sAR01KD0xqAPVO9m0LxG9fe8), Hygiene and Third Review. Jeff explicitly clarifies that sensible action descriptions apply to all actions, not just saving documents.

- Provide a meaningful nonblank `description` for every newly authored JSON block, including `Information`, `Run Test`, `Type`, `Delay`, and `Include`. Code actions also require descriptions wherever they are reviewed; this does not authorize generating unsupported Code actions.
- Make descriptions read naturally after the runtime's action-type prefix. Do not repeat `Type:` or another runtime prefix in the description.
- For keyboard `Type` actions, start with the actual human-readable keystrokes, followed by `to` and a brief purpose. Use `CTRL-s to save the Word document`, not `Save Document` or an app/group name followed by the shortcut. The review's example is `ALT-a-s to expand animation gallery`. Describe the keys actually emitted, not a different shortcut.
- For literal-text `Type` actions, name the entered text or a concise identifying label followed by `to` and its purpose, such as `Manarola trip! to enter the email subject`. For long text, use a short accurate label such as `Manarola message body to compose the draft`; do not copy paragraphs into the description.
- For non-Type executable actions, describe their actual operand and purpose so the log remains meaningful. Examples: `5 seconds to wait for Word to finish saving` for `Delay`, and `prod_word_open to open the Word document` for `Include`. Do not invent keystrokes for library calls.
- Keep descriptions brief and accurate. Do not put commas in generated descriptions because the review identifies CSV-log formatting problems. Rephrase description text without changing literal input, parameters, paths, or any CSV content.
- Give `Information` a general description of what the scenario does, not a copied component description or a revision/version label. Give `Run Test` a concise description of the workload it contains. The review does not require keyboard-style wording for these metadata/section blocks.
- Check descriptions against the actual action, not merely the CSV group heading or expected result. A description must not claim a save, launch, switch, or successful result that the action does not perform.
- Apply these rules to newly authored scenario JSON only. Do not rewrite descriptions inside existing libraries; keep library dependencies unchanged.

### 6. Review and repair directly

Re-read all four generated files and the complete CSV. Perform the checks above yourself, not through a test or validator script.

Compare every enabled source record against its generated action, verifying operation, exact text/key encoding or library path and parameters, order, and timing. The authored Run Test child count must equal the enabled-record count plus the number of positive-delay library records. Verify every extra delay maps to its include, disabled records produce neither includes nor initialization calls, and no library is substituted for an ordinary keyboard record. Do not compare the runtime-expanded library action count directly with the CSV row count.

Verify the filename-derived scenario name, prompt author and platform, and destination platform. Inspect Python syntax, imports, class/method names, JSON quoting/types, and unique authored IDs. Check library paths, nested dependencies, parameter scope, hook initialization, assets, and cycles again. Distinguish authored flat actions from nested structures owned by unchanged libraries. Confirm no additional generated files or unrelated dependencies exist.

Review every authored `description` against the JSON description rules: nonblank, brief, comma-free, accurate to its action, and readable after the runtime type prefix. Check that keyboard descriptions begin with the actual keystrokes and `to`, literal-text descriptions identify their input and purpose, and `Information` describes the scenario rather than its version. Repair description-only failures without changing action behavior or editing existing libraries.

If any check fails, directly rewrite the affected files created during this task and repeat the complete review until every check passes. Repair structural and source-to-action errors, including incorrect key sequences, text, delays, ordering, and action counts, without seeking approval. Every repair must restore fidelity to the CSV and required metadata; never change the input or invent behavior to make a check pass. Ask the user only if a remaining blocker cannot be resolved from the input and repository evidence, and report it rather than claiming completion.

Do not execute the workload against a DUT as part of authoring. Direct review is not an execution test; never claim runtime success from inspection alone.

### 7. Finish

Show the final diff and report:

- generated folder and four files;
- input, enabled, omitted-disabled, authored action, and extra post-include delay counts;
- direct-review results and any unresolved issues;
- direct library calls and their resolved paths, plus transitive dependencies and prerequisites; report zero only when none are used;
- confirmation that no unrelated runtime dependencies were introduced;
- timing mappings or other material implementation details;
- runtime execution: not performed.

Do not claim completion until every required direct check passes. Report failures using the HOBL error format ` ERROR - `.
