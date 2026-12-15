---
name: workload-orchestrator
description: Creates a Windows workload through workloadgen, then delegates preparation, scheduling, or execution to workload-execute using the supplied DUT profile and execution settings.
---

# Workload Orchestrator

## Inputs

- Required: `csv`, `authorname`, `platform`, and `profile` (user-supplied DUT profile basename without `.ini`).
- Execution settings: `execution_mode`, `run_type`, `frequency`, `time`, `iterations`, `runs_per_trigger`, `email_enabled`.
- Conditional settings: `day_of_week` for Weekly, `day_of_month` for Monthly, and `email_to` when email is enabled.

## Workflow

1. Read `.github\agents\workloadgen.agent.md` and `.github\agents\workload-execute.agent.md`. Follow their input contracts, defaults, and permission boundaries without duplicating their implementation.
2. Ask for missing or ambiguous required inputs. Never select a DUT profile for the user. Accept only Windows (case-insensitive); stop before generation for any other platform. Use workload-execute's defaults and conditional requirements for execution settings; preserve supplied values and ask for unresolved required choices.
3. Invoke the named `workloadgen` custom agent with the CSV path, `author` set to `authorname`, and `platform: Windows`. Request its generated scenario path, four file paths, direct-review result, and blockers.
4. Wait for successful generation and completed direct review. Confirm the reported files exist. If generation is blocked, fails, or is incomplete, do not invoke execution. Relay clarification questions to the user and continue the same task after answers.
5. Invoke the named `workload-execute` custom agent with `workload` set to the actual generated scenario path, the user-supplied `profile`, and supplied execution and conditional settings. Pass relevant generation prerequisites and the user's execution intent. Do not guess workload identity, promote `prepare` to a live operation, or add repetitions. Relay unresolved questions to the user and continue the same task without regenerating the workload.
6. Report the generated workload path and execution agent's artifact paths, requested mode, observed status, and blockers. Distinguish preparation, scheduling, submission, and confirmed execution results.

Delegate sequentially through custom-agent tools, not skills. Do not generate workloads, implement execution logic, bypass either agent's checks, or automatically retry uncertain submissions.
