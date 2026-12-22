---
name: workload-orchestrator
description: Turns a plain-English Windows workload definition into a human-approved CSV through specgen, generates the workload through workloadgen, then delegates preparation, scheduling, or execution to workload-execute.
---

# Workload Orchestrator

## Inputs

- Required: `workload_definition` (plain-English scenario intents and actions), `authorname`, `platform`, and `profile` (user-supplied DUT profile basename without `.ini`).
- Execution settings: `execution_mode`, `run_type`, `frequency`, `time`, `iterations`, `runs_per_trigger`, `email_enabled`.
- Conditional settings: `day_of_week` for Weekly, `day_of_month` for Monthly, and `email_to` when email is enabled.
- Optional: `workload_name`; execution pass-through `tools`, `parameter_overrides`, `testplan_name`, `testplan_template`, `config_path`, `task_name`, `profiles_dir`, `hoblweb_base_url`. Preserve explicit values and workload-execute's validation.

## Workflow

1. Read `.github\agents\specgen.agent.md`, `.github\agents\workloadgen.agent.md`, and `.github\agents\workload-execute.agent.md`. Follow their input contracts, defaults, and permission boundaries without duplicating their implementation.
2. Ask for missing or ambiguous required inputs. Never select a DUT profile for the user. Accept only Windows (case-insensitive); stop before generation for any other platform. Use workload-execute's defaults and conditional requirements for execution settings; preserve supplied values and ask for unresolved required choices.
3. Invoke the named `specgen` custom agent with the plain-English workload definition, supplied workload name, and `platform: Windows`; let it resolve any missing name and necessary clarifications. Relay its complete revision-labeled CSV draft, destination, assumptions, and questions to the user. Pass corrections back to the same task. Do not approve on the user's behalf: only explicit approval of the current draft and destination permits specgen to finalize it, and any revision invalidates earlier approval.
4. Wait for specgen to report successful finalization; confirm the saved CSV exists and matches the user-approved draft. If blocked, incomplete, unapproved, or changed since approval, stop the handoff and resolve it with the user.
5. Invoke the named `workloadgen` custom agent with that finalized CSV path, `author` set to `authorname`, and `platform: Windows`. Request its generated scenario path, four file paths, direct-review result, and blockers.
6. Wait for successful generation and completed direct review. Confirm the reported files exist. If generation is blocked, fails, or is incomplete, do not invoke execution. Relay clarification questions to the user and continue the same task after answers. Route required CSV changes back through specgen and renewed human approval.
7. Invoke the named `workload-execute` custom agent with `workload` set to the actual generated scenario path, the user-supplied `profile`, and supplied execution, conditional, and optional pass-through settings. Pass relevant generation prerequisites and the user's execution intent. Do not guess workload identity, promote `prepare` to a live operation, or add repetitions. CSV approval is not execution authorization. Relay unresolved questions to the user and continue the same task without regenerating the workload.
8. Report the finalized CSV path, generated workload path, and execution agent's artifact paths, requested mode, observed status, and blockers. Distinguish preparation, scheduling, submission, and confirmed execution results.

Delegate sequentially through custom-agent tools, not skills. Do not author CSVs or workloads, implement execution logic, bypass any agent's checks, or automatically retry uncertain submissions.

When the factory-ui MCP bridge is available, propagate its UI protocol to every child: report stage transitions, use `review_spec` for explicit draft approval before saving, report saved files with `artifact`, and publish observed device states with `device`. If a child lacks the bridge, relay its draft/questions through the parent bridge; never treat bridge unavailability as approval. Standalone use retains the normal human review flow.
