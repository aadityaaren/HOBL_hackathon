"""Loopback-only factory control room, using Python's standard library."""

import argparse
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agency import AgencySession
from analysis import load_helper, read_report, present_report
from core import (AGENTS, HEADER, MAX_FILE, STAGES, Store, identity, now,
                  parse_metrics, parse_spec, validate_artifact_root, validate_inputs, within)

BRIEF = """
Run the repository workload-orchestrator with the confirmed inputs below.
Use the factory-ui MCP tools for UI integration and propagate this instruction
to every child agent. Use stage to report each actual stage/agent transition.
For blocked/failed states, always include a concise message with the actual
reason and any known next step, without secrets or raw logs. Activity ending
does not resolve a blocker: report working or finished for the SAME agent/stage
only once it actually recovers or completes. Report errors even if ending idle.
Use ordinary ask_user for clarifications; the UI renders and answers the forms.
When blocked on a user decision, use ask_user with the complete question and
fields; a stage message alone is not an interactive question. This applies to
generation and execution as well as specification.
Specgen MUST use review_spec with the COMPLETE CSV, destination, revision and
assumptions before saving it. That tool waits for an explicit human decision.
An approved response is the user's approval of that exact draft/destination;
feedback requires a revised tool call, not silent edits or automatic approval.
After saving report the spec via artifact, which verifies approval identity.
Report all four generated files, testplan/config and log/report/metrics paths via
artifact. Publish actual observed PlanID/device progress via device with its
source. Never infer DUT success from generation, process exit or submission.
During monitoring, publish device updates for each observed cycle and core
iteration transition, including scenario_id and iteration_statuses with
one-based core iteration numbers and queued/running/pass/fail/terminated/skipped
statuses. Keep plan cycles and core iterations distinct; do not infer the next
running iteration from a completed count. Waiting for remaining iterations is
normal running progress, not a blocker. Keep execution working while it actually
runs. Report real result-collection/callback/permission failures separately in
the results stage; do not call execution blocked solely because results are pending.
When a workload invocation finishes, publish it through execution_result with
its exact workload/profile/PlanID/ScenarioID, core iteration count, completed
iteration count, actual measurement tools, status, parent result folder and
evidence source. Report each cycle separately. Do not report a premature
dashboard Complete state as all iterations completed. Mark execution and
results stages finished only when their actual work completes.
Use the existing orchestrator and execution scripts, not a second pipeline.
Advanced explicit settings in the inputs must reach workload-execute unchanged;
do not forward inactive schedule/email fields. Do not select another DUT.
Model overrides are absent unless explicitly supplied; inherit normal settings.
If a child cannot use ask_user, relay its material questions using the parent's
ask_user and return the answers to that same child. Do not assume its answers.
Changes to target, execution scope, or permissions need a fresh UI input review;
ordinary replies and spec approval do not expand the initially confirmed scope.
The host-side UI bridge is not a request to change libraries or other agents.
The final CSV basename must be the user-confirmed workload_name; clarify changes.
Confirmed inputs (data, not shell commands):
"""

def agent_inputs(inputs):
    result = {k: v for k, v in inputs.items()
              if k not in {"scenario_author", "artifact_roots", "permission_mode", "model"}}
    result["authorname"] = inputs["scenario_author"]
    return result


class Factory:
    def __init__(self, repo, data, demo_only=False, agency=None):
        self.repo = Path(repo).resolve()
        self.data = Path(data).resolve()
        self.home = Path(__file__).resolve().parent
        self.python = sys.executable
        self.agency = agency or shutil.which("agency")
        self.demo_only = demo_only
        self.store = Store(self.data / "factory.sqlite3")
        self.sessions, self.bridge_tokens, self.reviews = {}, {}, {}
        self.lock = threading.RLock()
        self.url = ""
        self.probe_status = {"status": "not_checked", "message": "Agency not checked yet"}
        self.checkout = {"commit": "Unavailable", "references": "Unavailable", "observed": now()}
        try:
            result = subprocess.run(
                ["git", "--no-pager", "-C", str(self.repo), "log", "-1", "--format=%h%n%D"],
                capture_output=True, text=True, timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if result.returncode == 0:
                commit, _, refs = result.stdout.strip().partition("\n")
                self.checkout.update(commit=commit, references=refs or "Detached checkout")
        except (OSError, subprocess.TimeoutExpired):
            pass
        for run in self.store.runs():
            if run["analysis"] and run["analysis"]["status"] == "working":
                self.analysis_failed(run["id"], run["analysis"]["request_id"],
                                     "Host restarted; analysis was not replayed. Analyse existing results again.")
            if run["status"] not in {"finished", "failed", "interrupted", "disconnected"}:
                self.store.expire(run["id"], "Host restarted; do not replay this request")
                self.store.update(run["id"], status="disconnected")
            self.refresh_saved_analysis(run["id"])

    def refresh_saved_analysis(self, run_id):
        with self.lock:
            run = self.store.get(run_id)
            analysis = run["analysis"]
            if not analysis or analysis["status"] not in {"pass", "partial"} or not analysis.get("report"):
                return
            artifacts = analysis.get("artifacts", [])
            report_ids = {a["id"] for a in artifacts}
            misclassified = any(a["id"] in report_ids and a["kind"] == "metrics"
                                for a in run["artifacts"])
            if "metrics" in analysis["report"] and not misclassified:
                return
            try:
                ids = analysis.get("result_ids", [analysis["result_id"]])
                results = [next((r for r in run["results"] if r["id"] == result_id), None)
                           for result_id in ids]
                manifests = [a["path"] for a in artifacts if Path(a["path"]).suffix.casefold() == ".json"]
                if not results or any(result is None for result in results) or len(manifests) != 1:
                    raise ValueError("The saved analysis needs its registered invocations and one manifest.")
                report = read_report(manifests[0], results, lambda p: self.safe_file(run_id, p))
                restored = [self.bridge(run_id, "artifact", {"path": report[key], "kind": "report"})
                            for key in ("excel", "powerpoint", "manifest")]
                self.store.update(run_id, analysis=dict(analysis, report=present_report(report), artifacts=restored))
                self.store.event(run_id, "analysis.refreshed", {
                    "message": "Revalidated the saved report and restored collected metrics; no analysis or workload was rerun.",
                })
            except (OSError, ValueError, KeyError) as error:
                message = " ERROR - Saved analysis could not be refreshed: " + str(error)
                self.store.update(run_id, analysis=dict(analysis, status="blocked", message=message, report=None))
                self.store.event(run_id, "analysis.error", {"message": message}, "dataanalysis")

    def health(self):
        agents = {name: (self.repo / ".github" / "agents" / (name + ".agent.md")).is_file()
                  for name in AGENTS}
        profiles = os.environ.get("HOBL_PROFILES_DIR", "")
        candidate = Path(self.repo.anchor) / "profiles"
        if not profiles and candidate.is_dir():
            profiles = str(candidate)
        return {
            "repo": str(self.repo), "agency": self.agency, "agents": agents,
            "checkout": self.checkout,
            "demo_only": self.demo_only, "probe": self.probe_status,
            "profiles_dir": profiles,
            "timezone": time.tzname,
            "host_context": "Signed-in user's local background process",
        }

    def probe(self):
        if self.demo_only:
            self.probe_status = {"status": "fixture", "message": "Demo mode: Agency is never launched"}
            return
        if not self.agency:
            self.probe_status = {"status": "failed", "message": "agency was not found on PATH"}
            return
        self.probe_status = {"status": "checking", "message": "Checking Agency ACP; no model prompt"}
        process, ready, result = None, threading.Event(), {}
        try:
            process = subprocess.Popen(
                [self.agency, "copilot", "--acp"], cwd=self.repo,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            def read():
                for line in process.stdout:
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if obj.get("id") == 1:
                        result.update(obj)
                        ready.set()
                        return
            threading.Thread(target=read, daemon=True).start()
            def drain():
                for _ in process.stderr:
                    pass
            threading.Thread(target=drain, daemon=True).start()
            process.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {
                    "elicitation": {"form": {}},
                    "_meta": {"github.com/copilot": {"interactive": True}},
                }},
            }) + "\n")
            process.stdin.flush()
            if not ready.wait(75) or "error" in result:
                raise ValueError("Agency ACP check failed or timed out")
            self.probe_status = {
                "status": "ready", "message": "Agency ACP ready; no workload started",
                "agentInfo": result.get("result", {}).get("agentInfo"),
            }
        except (OSError, ValueError) as error:
            self.probe_status = {"status": "failed", "message": str(error)}
        finally:
            if process and process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()

    def agent_update(self, run_id, agent, **values):
        with self.lock:
            run = self.store.get(run_id)
            agents = run["agents"]
            state = agents.setdefault(agent, {"started": now()})
            state.update(values, updated=now())
            self.store.update(run_id, agents=agents)

    def reusable_source(self, run_id):
        run = self.store.get(run_id)
        if (run["demo"] or (run["stage_status"].get("generation") != "finished" and not run.get("reuse"))
                or not any(result["status"] in {"pass", "fail", "terminated", "skipped"}
                           for result in run["results"])):
            raise ValueError(" ERROR - Select a scenario already generated and executed through this UI.")
        name = run["inputs"]["workload_name"]
        scenario = (self.repo / "scenarios" / "windows" / name).resolve()
        if not within(scenario, (self.repo / "scenarios" / "windows").resolve()):
            raise ValueError(" ERROR - Reusable scenario must remain inside this repository's Windows scenarios.")
        expected = {"__init__.py", name + ".py", name + ".json", "default_params.py"}
        codes = [a for a in run["artifacts"] if a["kind"] == "code" and Path(a["path"]).parent == scenario]
        if {Path(a["path"]).name for a in codes} != expected:
            raise ValueError(" ERROR - This UI run has not registered all four generated scenario files.")
        files = {}
        for artifact in codes:
            path = self.safe_file(run_id, artifact["path"])
            if path.parent != scenario:
                raise ValueError(" ERROR - Reusable scenario files must remain in their registered scenario folder.")
            files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        approved = run["approved_spec"]
        destination = (self.repo / "utilities" / "open_source" / "scenario_automation" / "specs" / (name + ".csv")).resolve()
        if not approved or Path(approved["destination"]).resolve() != destination:
            raise ValueError(" ERROR - The scenario needs its original approved specification.")
        with self.safe_file(run_id, str(destination)).open(encoding="utf-8-sig", newline="") as stream:
            if identity(stream.read()) != approved["digest"]:
                raise ValueError(" ERROR - The approved specification changed; restore it or create a new scenario.")
        return run, {"source_run_id": run_id, "files": files}

    def reusable_scenarios(self):
        scenarios, seen = [], set()
        for run in self.store.runs():
            name = run["inputs"]["workload_name"]
            if (name in seen or run["demo"] or not run["results"]
                    or (run["stage_status"].get("generation") != "finished" and not run.get("reuse"))):
                continue
            seen.add(name)
            reason = None
            try:
                self.reusable_source(run["id"])
            except (OSError, ValueError) as error:
                reason = str(error)
            scenarios.append({"run_id": run["id"], "name": name, "inputs": run["inputs"],
                              "unavailable_reason": reason})
        return scenarios

    def review(self, inputs, source_run_id=None):
        reuse = None
        if source_run_id is not None:
            if not isinstance(inputs, dict):
                raise ValueError("Inputs must be an object")
            source, reuse = self.reusable_source(source_run_id)
            for key in ("workload_name", "workload_definition", "scenario_author", "platform"):
                if inputs.get(key) != source["inputs"][key]:
                    raise ValueError(" ERROR - Reuse cannot change the selected scenario or regenerate its definition.")
        normalized = validate_inputs(inputs, self.repo, check_profile=not self.demo_only,
                                     allow_existing=reuse is not None)
        review_id = secrets.token_urlsafe(24)
        self.reviews[review_id] = {"inputs": normalized, "at": time.monotonic(), "run_id": None, "reuse": reuse}
        return {"review_id": review_id, "inputs": normalized, "health": self.health()}

    def start(self, review_id):
        if self.demo_only:
            raise ValueError("Demo mode cannot launch Agency; use the fixture button")
        review = self.reviews.get(review_id)
        if (review and review.get("reuse") and not review["run_id"]
                and time.monotonic() - review["at"] <= 1800):
            source_id = review["reuse"]["source_run_id"]
            previous = self.sessions.get(source_id)
            if previous and not previous.closed and previous.turn_lock.acquire(blocking=False):
                try:
                    source = self.store.get(source_id)
                    completed = (len(source["results"]) == source["inputs"].get("runs_per_trigger", 1)
                                 and all(result["status"] in {"pass", "fail", "terminated", "skipped"}
                                         and result["iterations"] == source["inputs"]["iterations"]
                                         and result["completed_iterations"] == result["iterations"]
                                         for result in source["results"]))
                    if (completed and not (source["analysis"] and source["analysis"]["status"] == "working")
                            and not any(q["status"] == "pending" for q in self.store.requests(source_id))):
                        previous.close()
                finally:
                    previous.turn_lock.release()
        with self.lock:
            review = self.reviews.get(review_id)
            if not review or time.monotonic() - review["at"] > 1800:
                raise ValueError("Input review expired; review the inputs again")
            if review["run_id"]:
                return self.store.get(review["run_id"])
            reuse = review.get("reuse")
            required = {"workload-execute"} if reuse else set(AGENTS) - {"dataanalysis"}
            if not self.agency or not all(self.health()["agents"][name] for name in required):
                raise ValueError("Agency or a required repository agent is missing")
            if any(not s.closed for s in self.sessions.values()):
                raise ValueError("An Agency session is already open; stop it before starting another run")
            validate_inputs(review["inputs"], self.repo, allow_existing=reuse is not None)
            if reuse:
                source, current = self.reusable_source(reuse["source_run_id"])
                if current != reuse:
                    raise ValueError(" ERROR - Scenario files changed after selection; review the scenario again.")
            run = self.store.create(review["inputs"])
            if reuse:
                inputs = dict(run["inputs"])
                unique_name = f"{inputs['workload_name']}_reuse_{run['id'].split('-')[0]}"
                inputs.setdefault("testplan_name", unique_name)
                inputs.setdefault("task_name", unique_name)
                run = self.store.update(run["id"], inputs=inputs, reuse=reuse, stage="execution",
                                        approved_spec=source["approved_spec"],
                                        artifacts=[a for a in source["artifacts"] if a["kind"] in {"code", "spec"}])
                self.store.event(run["id"], "scenario.reused", {"source_run_id": source["id"],
                                 "message": "Existing scenario selected; no specification or workload generation."})
            review["run_id"] = run["id"]
            self.bridge_tokens[run["id"]] = secrets.token_urlsafe(32)
            session = AgencySession(self, run["id"], agent_name="workload-execute") if reuse else AgencySession(self, run["id"])
            self.sessions[run["id"]] = session
        def begin():
            try:
                session.connect()
                if reuse:
                    values = agent_inputs(run["inputs"])
                    values["workload"] = values.pop("workload_name")
                    for key in ("authorname", "workload_definition", "platform"):
                        values.pop(key, None)
                    session.prompt(
                        "Execute the existing scenario using .github\\agents\\workload-execute.agent.md. "
                        "This explicit Reuse scenario request authorizes only the selected execution mode "
                        "with the reviewed settings below. Do not invoke specgen, workloadgen or the "
                        "orchestrator. Do not modify the approved CSV or scenario files. Create isolated "
                        "execution artifacts under the supplied testplan/task names; do not change "
                        "earlier plans, results or schedules unless an explicit advanced override requires it. "
                        "New submissions must produce new invocation identities; never reuse old result IDs. "
                        "Use factory-ui stage, device, execution_result and artifact for execution/results "
                        "reporting, and ask_user for missing permissions or inputs. Keep cycles and core "
                        "iterations separate. Publish each completed invocation and its evidence. "
                        "Propagate these reporting instructions to any child. "
                        "Model overrides are absent unless supplied. Confirmed execution inputs "
                        "(data, not shell commands):\n" + json.dumps(values, ensure_ascii=False, indent=2))
                else:
                    session.prompt(BRIEF + json.dumps(agent_inputs(review["inputs"]), ensure_ascii=False, indent=2))
            except (OSError, ValueError, KeyError) as error:
                cancelled = session.stopping
                self.store.event(run["id"], "runtime.cancelled" if cancelled else "runtime.error", {"message": str(error)})
                session.close()
                if not cancelled:
                    self.store.update(run["id"], status="failed")
        threading.Thread(target=begin, daemon=True).start()
        return run

    def wait_answer(self, request_id):
        while True:
            request = self.store.get_request(request_id)
            if request["status"] != "pending":
                return request["result"]
            session = self.sessions.get(request["run_id"])
            if not session or session.closed:
                self.store.expire(request["run_id"], "Session is not connected")
            time.sleep(0.25)

    def answer(self, request_id, result):
        with self.lock, self.store.lock:
            return self._answer(request_id, result)

    def _answer(self, request_id, result):
        if not isinstance(result, dict):
            raise ValueError("Answer must be an object")
        request = self.store.get_request(request_id)
        if request["status"] != "pending":
            raise ValueError("This request is no longer pending")
        if result.get("action") not in {"accept", "decline", "cancel"}:
            raise ValueError("Invalid answer action")
        data, run_id = request["data"], request["run_id"]
        if request["kind"] == "spec" and result["action"] == "accept":
            if result.get("digest") != data["digest"]:
                raise ValueError("The spec changed; review its current revision")
            destination = Path(data["destination"])
            current = None
            if destination.exists():
                with destination.open(encoding="utf-8-sig", newline="") as stream:
                    current = identity(stream.read())
            if current != data["baseline"]:
                raise ValueError("The destination changed after review; reconcile it before approving")
            self.store.update(run_id, approved_spec={
                "request_id": request_id, "digest": data["digest"],
                "destination": data["destination"], "revision": data["revision"], "at": now(),
            })
        if request["kind"] == "permission" and result.get("optionId"):
            choices = {o["optionId"] for o in data.get("options", [])}
            if result["optionId"] not in choices:
                raise ValueError("Unknown permission option")
        elif request["kind"] == "permission" and result["action"] == "accept":
            raise ValueError("Choose a permission option")
        if request["kind"] == "form" and result["action"] == "accept":
            content = result.get("content")
            schema = data.get("requestedSchema", {})
            if not isinstance(content, dict):
                raise ValueError("Form answer must contain field values")
            if any(k not in content or content[k] == "" for k in schema.get("required", [])):
                raise ValueError("Answer the required fields")
            for key, value in content.items():
                kind = schema.get("properties", {}).get(key, {}).get("type")
                if ((kind == "integer" and type(value) is not int)
                        or (kind == "number" and type(value) not in {int, float})
                        or (kind == "boolean" and type(value) is not bool)
                        or (kind == "array" and not isinstance(value, list))
                        or (kind == "string" and not isinstance(value, str))):
                    raise ValueError(f"Answer {key} using its requested field type")
        self.store.answer(request_id, result)
        if not any(r["status"] == "pending" for r in self.store.requests(run_id)):
            self.store.update(run_id, status="working")
        if self.store.get(run_id)["demo"]:
            self.demo_continue(run_id, request, result)

    def safe_file(self, run_id, filename, limit=True):
        run = self.store.get(run_id)
        path = Path(filename)
        if not path.is_absolute():
            path = self.repo / path
        path = path.resolve()
        roots = [self.repo, self.data] + [Path(p).resolve() for p in run["inputs"].get("artifact_roots", [])]
        if not any(within(path, root) for root in roots):
            raise ValueError("Artifact is outside approved roots; add its specific results/log folder in the inputs")
        if not path.is_file() or (limit and path.stat().st_size > MAX_FILE):
            raise ValueError("Artifact is missing or larger than the 8 MiB preview limit")
        return path

    def result_folder(self, run_id, directory):
        run = self.store.get(run_id)
        path = Path(directory)
        if not path.is_absolute():
            raise ValueError(" ERROR - Result folder must be an absolute path.")
        path = path.resolve()
        roots = [self.repo, self.data] + [Path(p).resolve() for p in run["inputs"].get("artifact_roots", [])]
        if not path.is_dir() or not any(within(path, root) for root in roots):
            raise ValueError(" ERROR - Result folder is missing or outside approved artifact roots.")
        return path

    def recovery_run(self, run_id):
        run = self.store.get(run_id)
        if run["demo"] or run["inputs"]["execution_mode"] not in {"run_now", "both"}:
            raise ValueError(" ERROR - Recovery requires an actually executed run, not prepare, schedule-only or demo.")
        if run["stage_status"].get("execution") != "finished":
            raise ValueError(" ERROR - Execution must already be finished; recovery never executes a workload.")
        session = self.sessions.get(run_id)
        if ((session and not session.closed and session.turn_lock.locked())
                or run["status"] in {"working", "starting"}
                or (run["analysis"] and run["analysis"]["status"] == "working")
                or any(q["status"] == "pending" for q in self.store.requests(run_id))):
            raise ValueError(" ERROR - Wait for the active agent or answer its pending question before recovery.")
        return run

    def approve_result_root(self, run_id, directory, confirmed):
        if confirmed is not True:
            raise ValueError(" ERROR - Explicit approval of the exact result folder is required.")
        if not isinstance(directory, str) or not Path(directory).is_absolute():
            raise ValueError(" ERROR - Result folder approval requires an absolute directory path.")
        path = validate_artifact_root(directory)
        with self.lock:
            run = self.recovery_run(run_id)
            roots = run["inputs"].get("artifact_roots", [])
            if not any(path == Path(root).resolve() for root in roots):
                self.store.update(run_id, inputs=dict(run["inputs"], artifact_roots=[*roots, str(path)]))
                self.store.event(run_id, "artifact_root.approved", {
                    "path": str(path), "scope": "existing completed results only",
                })
        return {"path": str(path), "message": "Result folder approved. No workload or agent was started."}

    def publish_completed_result(self, run_id, result, confirmed):
        if confirmed is not True or not isinstance(result, dict):
            raise ValueError(" ERROR - Explicit review of the completed invocation is required.")
        with self.lock:
            run = self.recovery_run(run_id)
            if (type(result.get("iterations")) is not int
                    or result["iterations"] != run["inputs"]["iterations"]
                    or result.get("completed_iterations") != result["iterations"]):
                raise ValueError(" ERROR - Recovery requires all confirmed core iterations to be completed.")
            if run["results"]:
                expected = identity(f"{result.get('profile')}|{result.get('plan_id')}|{result.get('scenario_id')}")
                if not any(r["id"] == expected for r in run["results"]):
                    raise ValueError(" ERROR - Recovery cannot replace a registered invocation with another plan.")
            published = self.bridge(run_id, "execution_result", result)
            self.store.event(run_id, "execution.recovered", {
                "result_id": published["id"], "source": published["source"],
            }, "workload-execute")
            self.bridge(run_id, "stage", {
                "agent": "workload-execute", "stage": "results", "status": "finished",
                "message": "Registered the reviewed existing completed invocation; no workload was rerun.",
            })
        return published

    def analysis_eligibility(self, run, result):
        if run["demo"] or run["inputs"]["execution_mode"] not in {"run_now", "both"}:
            return "Analysis requires an actually executed workload, not prepare, schedule-only, or demo."
        if (result["status"] not in {"pass", "fail", "terminated", "skipped"}
                or result["completed_iterations"] != result["iterations"]):
            return "Not all requested iterations have completed."
        if not set(result["tools"]).intersection({"power_light", "perf_utc"}):
            return "Analysis requires collected power_light or perf_utc measurements."
        return None

    def analyse(self, run_id, result_id=None):
        with self.lock:
            run = self.store.get(run_id)
            results = run["results"]
            if result_id is not None and not any(r["id"] == result_id for r in results):
                raise ValueError(" ERROR - Executed result is not registered for this run.")
            expected_triggers = run["inputs"].get("runs_per_trigger", 1)
            if len(results) != expected_triggers:
                raise ValueError(f" ERROR - Expected {expected_triggers} reported trigger results; found {len(results)}.")
            if any(r["iterations"] != run["inputs"]["iterations"] for r in results):
                raise ValueError(" ERROR - Trigger iteration counts differ from the confirmed run.")
            for result in results:
                reason = self.analysis_eligibility(run, result)
                if reason:
                    raise ValueError(" ERROR - " + reason)
            result_ids = [result["id"] for result in results]
            current = run["analysis"]
            if (current and current.get("result_ids", [current["result_id"]]) == result_ids
                    and current["status"] in {"working", "pass", "partial"}):
                return current
            if current and current["status"] == "working":
                raise ValueError(" ERROR - Another result analysis is already working for this run.")
            if not self.agency or not (self.repo / ".github" / "agents" / "dataanalysis.agent.md").is_file():
                raise ValueError(" ERROR - Agency or the repository dataanalysis agent is missing.")
            if any(q["status"] == "pending" for q in self.store.requests(run_id)):
                raise ValueError(" ERROR - Answer the current agent question before starting analysis.")
            session = self.sessions.get(run_id)
            if session and not session.closed and session.turn_lock.locked():
                raise ValueError(" ERROR - An agent turn is still outstanding; no analysis was injected.")
            if any(not s.closed and key != run_id for key, s in self.sessions.items()):
                raise ValueError(" ERROR - Another Agency session is connected; analysis was not started.")
            for result in results:
                folder = self.result_folder(run_id, result["result_dir"])
                runs = load_helper().discover_runs(
                    folder, result["workload"], result["plan_id"], result["scenario_id"], result["iterations"],
                )
                if any(not set(result["tools"]).intersection(r.tools).intersection({"power_light", "perf_utc"}) for r in runs):
                    raise ValueError(" ERROR - Reported tools do not match this invocation's run evidence.")
            request_id = secrets.token_urlsafe(16)
            analysis = {"request_id": request_id, "result_id": result_ids[0], "result_ids": result_ids,
                        "status": "working", "message": "dataanalysis is analysing all reported triggers.", "report": None}
            self.store.update(run_id, analysis=analysis)
            self.store.event(run_id, "analysis.started", {"result_ids": result_ids}, "dataanalysis")
            connected = session is not None and not session.closed
            if not connected:
                session = AgencySession(self, run_id, agent_name="dataanalysis")
                self.sessions[run_id] = session
                self.bridge_tokens[run_id] = secrets.token_urlsafe(32)
            session.analysis_request = request_id
            prompt = (
                "Analyse all the listed completed invocations together using the repository's named "
                "dataanalysis custom agent and .github\\agents\\dataanalysis.agent.md. "
                "If you are the orchestrator, invoke that named agent; pass these exact inputs "
                "and the factory-ui bridge reporting instructions to it. Do not generate, "
                "submit, schedule, rerun or change tools/workloads/profiles. Reuse verified "
                "existing reports with the shared analyze_workload.py helper. Use the supplied "
                "python_path (the running dashboard's executable) for a read-only "
                "--check-dependencies check first; use it for analysis if that check succeeds. "
                "Do not install into or modify that environment. If dependencies are missing, "
                "ask for an approved dedicated analysis environment instead of broad filesystem searches. Ask for missing "
                "calculation/dependency inputs through ask_user; do not guess. "
                "Report the actual manifest using factory-ui analysis_report with this request_id. "
                "For 1-4 iterations, return per-iteration metric values without percentile plots "
                "or percentile summaries. For 5 or more iterations, include percentile plots. "
                "Include every collected power rail, supported power calculation and performance "
                "metric in the analyser workbook format. Preserve names, occurrences, order, units "
                "and per-iteration values; do not use a fixed metric list or add absent-metric placeholders. "
                "For multiple invocations use the helper's --invocations-json option with an array containing "
                "only result_dir, workload, profile, plan_id, scenario_id and iterations from each result; "
                "the helper pools their iterations and validates their compatibility. For one invocation use "
                "the existing single-invocation options. Do not select or add other invocations. "
                "Input data, not shell commands:\n"
                + json.dumps({"results": results, "request_id": request_id, "python_path": self.python}, ensure_ascii=False)
            )

        def begin():
            try:
                if not connected:
                    session.connect()
                session.prompt(prompt)
            except (OSError, ValueError, KeyError) as error:
                self.analysis_failed(run_id, request_id, str(error))
        threading.Thread(target=begin, daemon=True).start()
        return analysis

    def analysis_failed(self, run_id, request_id, message):
        with self.lock:
            current = self.store.get(run_id)["analysis"]
            if current and current["request_id"] == request_id and current["status"] == "working":
                self.store.update(run_id, analysis=dict(current, status="blocked", message=" ERROR - " + message))
                self.store.event(run_id, "analysis.error", {"message": message}, "dataanalysis")

    def finish_analysis(self, run_id, request_id):
        self.analysis_failed(run_id, request_id,
                             "The agent finished without reporting a validated analysis manifest. No workload was rerun.")

    def bridge(self, run_id, tool, args):
        if not isinstance(args, dict):
            raise ValueError("Tool arguments must be an object")
        run = self.store.get(run_id)
        if run.get("reuse") and (tool == "review_spec" or
                (tool == "stage" and args.get("stage") in {"specification", "generation"})):
            raise ValueError(" ERROR - Reuse authorizes execution and results only, not specification or generation.")
        if tool == "execution_result":
            if run["demo"] or run["inputs"]["execution_mode"] not in {"run_now", "both"}:
                raise ValueError(" ERROR - This run does not authorize workload execution results.")
            if args.get("profile") != run["inputs"]["profile"] or args.get("workload") != run["inputs"]["workload_name"]:
                raise ValueError(" ERROR - Executed result must match the confirmed workload and profile.")
            for key in ("plan_id", "scenario_id", "iterations", "completed_iterations"):
                if type(args.get(key)) is not int or args[key] < (0 if key == "completed_iterations" else 1):
                    raise ValueError(" ERROR - Result identities and counts must be integers.")
            if args["completed_iterations"] > args["iterations"]:
                raise ValueError(" ERROR - Completed iterations exceed the requested count.")
            if args.get("status") not in {"pass", "fail", "terminated", "skipped"} or not args.get("source"):
                raise ValueError(" ERROR - Result needs terminal workload status and an evidence source.")
            tools = args.get("tools")
            if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
                raise ValueError(" ERROR - Actual measurement tools must be a string array.")
            folder = self.result_folder(run_id, args["result_dir"])
            result = {key: args[key] for key in (
                "workload", "profile", "plan_id", "scenario_id", "iterations",
                "completed_iterations", "status", "source", "tools",
            )}
            result.update(result_dir=str(folder), id=identity(
                f"{args['profile']}|{args['plan_id']}|{args['scenario_id']}"), at=now())
            if run.get("reuse") and any(
                    old["id"] == result["id"] for previous in self.store.runs() if previous["id"] != run_id
                    for old in previous["results"]):
                raise ValueError(" ERROR - Reuse must report a new invocation, not an earlier run's results.")
            with self.lock:
                current = self.store.get(run_id)
                if current["analysis"] and current["analysis"]["status"] == "working":
                    raise ValueError(" ERROR - Cannot change result identity while analysis is working.")
                existing = next((r for r in current["results"] if r["id"] == result["id"]), None)
                if existing and any(existing[key] != result[key] for key in ("result_dir", "iterations", "workload")):
                    raise ValueError(" ERROR - Conflicting executed-result identity.")
                self.store.update(run_id, results=[r for r in current["results"] if r["id"] != result["id"]] + [result])
                progress = current["execution_progress"]
                for observed in progress:
                    if observed["id"] == result["id"]:
                        observed.update(status=result["status"], at=result["at"], source=result["source"])
                self.store.update(run_id, execution_progress=progress)
            self.store.event(run_id, "execution.result", result, "workload-execute")
            return result
        if tool == "analysis_report":
            with self.lock:
                current = self.store.get(run_id)
                analysis = current["analysis"]
                if not analysis or analysis["status"] != "working" or args.get("request_id") != analysis["request_id"]:
                    raise ValueError(" ERROR - Analysis request is stale or does not belong to this run.")
                ids = analysis.get("result_ids", [analysis["result_id"]])
                results = [next((r for r in current["results"] if r["id"] == result_id), None)
                           for result_id in ids]
                if (any(result is None for result in results) or
                        len(results) != current["inputs"].get("runs_per_trigger", 1)):
                    raise ValueError(" ERROR - The analysis trigger selection changed.")
                for result in results:
                    reason = self.analysis_eligibility(current, result)
                    if reason:
                        raise ValueError(" ERROR - " + reason)
                report = read_report(args["manifest"], results, lambda p: self.safe_file(run_id, p))
                artifacts = []
                for key in ("excel", "powerpoint", "manifest"):
                    artifacts.append(self.bridge(run_id, "artifact", {"path": report[key], "kind": "report"}))
                self.store.update(run_id, analysis=dict(
                    analysis, status=report["status"], message="Analysis report validated.",
                    report=present_report(report), artifacts=artifacts,
                ))
                self.store.event(run_id, "analysis.completed", {"status": report["status"]}, "dataanalysis")
            return {"recorded": True, "status": report["status"]}
        if tool == "stage":
            stage, agent, status = args.get("stage"), args.get("agent"), args.get("status")
            if stage not in STAGES or agent not in AGENTS or status not in {
                "working", "finished", "blocked", "failed",
            }:
                raise ValueError("Invalid stage/agent/status")
            if agent == "dataanalysis":
                if not run["analysis"] or run["analysis"]["status"] != "working":
                    raise ValueError(" ERROR - No active analysis request for this run.")
                self.agent_update(run_id, agent, status=status, stage="results")
                self.store.event(run_id, "analysis.stage", args, agent)
                if status in {"blocked", "failed"}:
                    self.analysis_failed(run_id, run["analysis"]["request_id"], args.get("message", "Analysis blocked."))
                return {"recorded": True}
            if stage in {"generation", "execution"} and status == "working":
                if run.get("reuse"):
                    for filename, digest in run["reuse"]["files"].items():
                        if hashlib.sha256(self.safe_file(run_id, filename).read_bytes()).hexdigest() != digest:
                            raise ValueError(" ERROR - Reused scenario files changed; start a fresh reviewed reuse request.")
                if any(r["status"] == "pending" for r in self.store.requests(run_id)):
                    raise ValueError("Resolve pending questions before this handoff")
                approved = run["approved_spec"]
                if not approved:
                    raise ValueError("Current CSV approval is required before this handoff")
                spec = self.safe_file(run_id, approved["destination"])
                with spec.open(encoding="utf-8-sig", newline="") as stream:
                    if identity(stream.read()) != approved["digest"]:
                        self.store.update(run_id, approved_spec=None)
                        raise ValueError("Saved CSV differs from the approved draft; obtain renewed approval")
                if stage == "execution":
                    name = run["inputs"]["workload_name"]
                    expected = {"__init__.py", name + ".py", name + ".json", "default_params.py"}
                    codes = [self.safe_file(run_id, a["path"]) for a in run["artifacts"] if a["kind"] == "code"]
                    scenario = (self.repo / "scenarios" / "windows" / name).resolve()
                    if {p.name for p in codes if p.parent == scenario} != expected:
                        raise ValueError("Report all four generated scenario files before execution")
            self.store.update(run_id, stage=stage)
            self.agent_update(run_id, agent, status=status, stage=stage)
            self.store.event(run_id, "stage", args, agent)
            return {"recorded": True}
        if tool == "review_spec":
            content = args["csv"]
            parse_spec(content)
            name = run["inputs"]["workload_name"]
            expected = (self.repo / "utilities/open_source/scenario_automation/specs" / (name + ".csv")).resolve()
            destination = Path(args["destination"])
            if not destination.is_absolute():
                destination = self.repo / destination
            destination = destination.resolve()
            if destination != expected:
                raise ValueError("Destination must match the confirmed workload name and specs directory")
            baseline = None
            if destination.exists():
                owned = next((a for a in run["artifacts"]
                              if a["kind"] == "spec" and a["path"] == str(destination)), None)
                with destination.open(encoding="utf-8-sig", newline="") as stream:
                    baseline = identity(stream.read())
                if not owned or baseline != owned.get("digest"):
                    raise ValueError("Destination already exists or changed outside this run; reconcile before review")
            request = self.store.request(run_id, "spec", {
                "csv": content, "digest": identity(content), "destination": str(destination),
                "revision": args["revision"], "summary": args.get("summary", ""),
                "baseline": baseline,
            })
            result = self.wait_answer(request["id"])
            return {
                "approved": result.get("action") == "accept", "revision": args["revision"],
                "destination": str(destination), "digest": identity(content),
                "feedback": result.get("feedback", ""), "decision": result.get("action"),
                "instruction": "Save this exact draft only if approved. Revisions require renewed review.",
            }
        if tool == "artifact":
            kind = args["kind"]
            if kind not in {"spec", "code", "testplan", "config", "log", "report", "metrics"}:
                raise ValueError("Unsupported artifact kind")
            path = self.safe_file(run_id, args["path"], limit=kind != "log")
            if kind == "metrics" and path.suffix.casefold() != ".csv":
                raise ValueError(" ERROR - Raw metrics must be a duration CSV. Publish analysis JSON with analysis_report, not metrics.")
            if kind == "spec":
                approved = run["approved_spec"]
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    actual = identity(stream.read())
                if not approved or str(path) != approved["destination"] or actual != approved["digest"]:
                    raise ValueError("Finalized CSV must match the explicitly approved content and destination")
            artifact = {"id": identity(str(path)), "path": str(path), "kind": kind, "at": now()}
            if kind == "spec":
                artifact["digest"] = actual
            with self.lock:
                artifacts = self.store.get(run_id)["artifacts"]
                artifacts = [a for a in artifacts if a["id"] != artifact["id"]] + [artifact]
                self.store.update(run_id, artifacts=artifacts)
            self.store.event(run_id, "artifact", artifact)
            return artifact
        if tool == "device":
            if not args.get("source") or not args.get("status"):
                raise ValueError("Device observations require a status and evidence source")
            if args.get("profile") != run["inputs"]["profile"]:
                raise ValueError("Device update must match the confirmed profile")
            if run["inputs"]["execution_mode"] == "prepare":
                raise ValueError("Prepare mode does not authorize device submission/monitoring")
            device = dict(args, at=now(), evidence="Agent-reported observation; inspect source")
            with self.lock:
                current = self.store.get(run_id)
                progress = current["execution_progress"]
                if "iteration_statuses" in args:
                    if (run["demo"] or run["inputs"]["execution_mode"] not in {"run_now", "both"}
                            or args.get("scenario") != run["inputs"]["workload_name"]
                            or any(type(args.get(key)) is not int or args[key] < 1
                                   for key in ("plan_id", "scenario_id"))):
                        raise ValueError(" ERROR - Iteration progress needs the confirmed workload and actual PlanID/ScenarioID.")
                    updates = args["iteration_statuses"]
                    if not isinstance(updates, list):
                        raise ValueError(" ERROR - Iteration statuses must be an array.")
                    seen = set()
                    for update in updates:
                        if (not isinstance(update, dict) or set(update) != {"iteration", "status"}
                                or type(update["iteration"]) is not int
                                or not 1 <= update["iteration"] <= run["inputs"]["iterations"]
                                or update["iteration"] in seen
                                or not isinstance(update["status"], str)
                                or update["status"] not in {"queued", "running", "pass", "fail", "terminated", "skipped"}):
                            raise ValueError(" ERROR - Report distinct one-based core iterations within the confirmed count and their observed statuses.")
                        seen.add(update["iteration"])
                    progress_id = identity(f"{args['profile']}|{args['plan_id']}|{args['scenario_id']}")
                    if any(r["id"] == progress_id for r in current["results"]):
                        raise ValueError(" ERROR - This invocation already has a terminal execution result; do not reopen it as running.")
                    previous = next((p for p in progress if p["id"] == progress_id), {})
                    statuses = {item["iteration"]: item for item in previous.get("iteration_statuses", [])}
                    for update in updates:
                        prior = statuses.get(update["iteration"])
                        if (prior and prior["status"] in {"pass", "fail", "terminated", "skipped"}
                                and update["status"] != prior["status"]):
                            raise ValueError(" ERROR - A terminal iteration cannot be changed by a later progress update.")
                        statuses[update["iteration"]] = dict(update, at=device["at"], source=args["source"])
                    observed = dict(device, id=progress_id, total_iterations=run["inputs"]["iterations"],
                                    iteration_statuses=[statuses[key] for key in sorted(statuses)])
                    progress = [p for p in progress if p["id"] != progress_id] + [observed]
                self.store.update(run_id, device=device, execution_progress=progress)
            self.store.event(run_id, "device", device, "workload-execute")
            if args.get("results_dir"):
                self.discover_metrics(run_id, args["results_dir"])
            return {"recorded": True}
        raise ValueError("Unknown bridge tool")

    def discover_metrics(self, run_id, directory):
        # Inspect only the explicitly correlated run directory, never a global newest-file search.
        sentinel = Path(directory).resolve()
        run = self.store.get(run_id)
        roots = [self.repo, self.data] + [Path(p).resolve() for p in run["inputs"].get("artifact_roots", [])]
        if not any(within(sentinel, root) for root in roots) or not sentinel.is_dir():
            self.store.event(run_id, "results.warning", {"message": "Result directory is outside approved roots or missing"})
            return
        for pattern in ("*_PerfMetrics.csv", "perf_utc/*_PerfUtcMetrics.csv"):
            for path in sorted(sentinel.glob(pattern)):
                self.bridge(run_id, "artifact", {"path": str(path), "kind": "metrics"})

    def demo(self):
        inputs = {
            "workload_name": "demo_factory", "workload_definition": "Open a prepared Word document, read it, then close it.",
            "scenario_author": "Demo operator", "platform": "Windows", "profile": "Fixture DUT",
            "execution_mode": "prepare", "run_type": "Perf", "iterations": 1,
            "runs_per_trigger": 1, "email_enabled": False, "permission_mode": "allow-all",
        }
        run = self.store.create(inputs, demo=True)
        self.store.update(run["id"], stage="specification")
        self.agent_update(run["id"], "workload-orchestrator", status="waiting for child", model="Fixture only")
        self.agent_update(run["id"], "specgen", status="working", model="Fixture only")
        self.store.event(run["id"], "message", {"text": "FIXTURE: no Agency, files, tasks, or devices are used."}, "specgen")
        self.store.request(run["id"], "form", {
            "message": "How long should the document remain open?",
            "requestedSchema": {"type": "object", "properties": {
                "dwell_seconds": {"type": "integer", "title": "Reading dwell (seconds)", "default": 30},
            }, "required": ["dwell_seconds"]},
        })
        return self.store.get(run["id"])

    def demo_continue(self, run_id, request, result):
        if request["kind"] == "spec" and result["action"] == "decline":
            data = dict(request["data"], revision="Fixture revised draft",
                        summary="Fixture correction received: " + result.get("feedback", ""))
            self.store.request(run_id, "spec", data)
            return
        if result["action"] != "accept":
            self.store.update(run_id, status="idle")
            return
        if request["kind"] == "form":
            try:
                seconds = int(result.get("content", {}).get("dwell_seconds", 30))
                if seconds < 0:
                    raise ValueError()
            except (ValueError, TypeError):
                seconds = 30
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(HEADER)
            writer.writerow([1, "Read prepared document", f"Wait {seconds} seconds", 0,
                             "Document remains open.", "True", "Fixture only; application already open."])
            content = output.getvalue()
            self.store.request(run_id, "spec", {
                "csv": content, "digest": identity(content), "destination": str(self.data / "demo-never-written.csv"),
                "revision": "Fixture revision 1", "summary": "Demonstrates explicit revision approval; no CSV is written.",
                "baseline": None,
            })
        else:
            self.store.update(run_id, status="finished", stage="results")
            self.agent_update(run_id, "specgen", status="finished")
            self.store.event(run_id, "message", {
                "text": "Fixture complete. Approval was recorded, but no workload was generated or run. Open Results for sample metrics.",
            })

    def close(self):
        for session in list(self.sessions.values()):
            session.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    @property
    def app(self):
        return self.server.app

    def output(self, status, value, content_type="application/json; charset=utf-8", extra=None):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8") if content_type.startswith("application/json") else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        for key, val in (extra or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        value = cookies["factory"].value if "factory" in cookies else ""
        return hmac.compare_digest(value, self.server.browser_token)

    def dispatch(self, post=False):
        try:
            if self.headers.get("Host") != urlparse(self.app.url).netloc:
                self.output(403, {"error": "Invalid host"})
                return
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            route = parsed.path
            data = {}
            if post:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_FILE:
                    raise ValueError("Request body must be between 1 byte and 8 MiB")
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("JSON request required")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
            if route == "/api/bridge" and post:
                token = self.app.bridge_tokens.get(data.get("run_id"), "")
                supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if not token or not hmac.compare_digest(token, supplied):
                    self.output(403, {"error": "Invalid bridge credentials"})
                    return
                self.output(200, self.app.bridge(data["run_id"], data["tool"], data.get("arguments", {})))
                return
            if post and (self.headers.get("Origin") not in {None, self.app.url}
                         or self.headers.get("X-Factory-Request") != "1"):
                self.output(403, {"error": "Same-origin UI request required"})
                return
            if route == "/api/auth" and post:
                if not hmac.compare_digest(str(data.get("key", "")), self.server.bootstrap):
                    self.output(403, {"error": "Invalid launch key; use the launch URL"})
                    return
                self.output(200, {"ok": True}, extra={
                    "Set-Cookie": f"factory={self.server.browser_token}; HttpOnly; SameSite=Strict; Path=/",
                })
                return
            static = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
            if route in static and not post:
                name = static[route]
                mime = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[name.split(".")[-1]]
                self.output(200, (self.app.home / "web" / name).read_bytes(), mime + "; charset=utf-8")
                return
            if not self.authorized():
                self.output(401, {"error": "Open the launch URL from the host console to connect"})
                return
            self.api(route, query, data, post)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, KeyError, TypeError, csv.Error, OSError) as error:
            self.output(400, {"error": str(error)})

    def api(self, route, query, data, post):
        app = self.app
        if route == "/api/health" and not post:
            self.output(200, app.health())
        elif route == "/api/profiles" and post:
            directory = Path(data["directory"]).resolve()
            if not directory.is_dir():
                raise ValueError("Profile directory does not exist")
            self.output(200, {"profiles": sorted(p.stem for p in directory.glob("*.ini"))})
        elif route == "/api/review" and post:
            self.output(200, app.review(data))
        elif route == "/api/scenarios" and not post:
            self.output(200, app.reusable_scenarios())
        elif route == "/api/reuse-review" and post:
            if (set(data) != {"source_run_id", "inputs"} or not isinstance(data["inputs"], dict)
                    or not isinstance(data["source_run_id"], str) or not data["source_run_id"]):
                raise ValueError(" ERROR - Reuse requires a recorded source run and reviewed execution inputs.")
            self.output(200, app.review(data["inputs"], source_run_id=data["source_run_id"]))
        elif route == "/api/runs" and post:
            self.output(200, app.start(data["review_id"]))
        elif route == "/api/runs" and not post:
            self.output(200, app.store.runs())
        elif route == "/api/demo" and post:
            self.output(200, app.demo())
        elif route == "/api/run" and not post:
            run_id = query["id"][0]
            self.output(200, {
                "run": app.store.get(run_id), "requests": app.store.requests(run_id),
                "events": app.store.events(run_id, int(query.get("after", ["0"])[0])),
            })
        elif route == "/api/events" and not post:
            run_id = query["run_id"][0]
            app.store.get(run_id)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="factory-events.jsonl"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            after = 0
            while batch := app.store.events(run_id, after):
                for event in batch:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                after = batch[-1]["seq"]
        elif route == "/api/answer" and post:
            app.answer(data["id"], data["result"])
            self.output(200, {"ok": True})
        elif route == "/api/message" and post:
            text = data["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Enter a reply")
            session = app.sessions.get(data["run_id"])
            if not session or session.closed:
                raise ValueError("That Agency session is not connected; no work was restarted")
            session.prompt(text)
            self.output(200, {"ok": True})
        elif route in {"/api/result-root", "/api/recover-result"} and post:
            field = "directory" if route == "/api/result-root" else "result"
            if set(data) != {"run_id", field, "confirmed"}:
                raise ValueError(" ERROR - Recovery accepts only the selected run and explicitly reviewed result data.")
            action = app.approve_result_root if field == "directory" else app.publish_completed_result
            self.output(200, action(data["run_id"], data[field], data["confirmed"]))
        elif route == "/api/analyse" and post:
            if set(data) not in ({"run_id"}, {"run_id", "result_id"}):
                raise ValueError(" ERROR - Analysis accepts only this run's registered results, not path or target overrides.")
            self.output(200, app.analyse(data["run_id"], data.get("result_id")))
        elif route == "/api/stop" and post:
            session = app.sessions.get(data["run_id"])
            if not session or session.closed:
                raise ValueError("No connected Agency session exists for this run")
            session.close()
            self.output(200, {"message": "Agent session stopped. Remote DUT work and scheduled tasks were NOT cancelled."})
        elif route == "/api/artifact" and not post:
            run = app.store.get(query["run_id"][0])
            artifact = next((a for a in run["artifacts"] if a["id"] == query["id"][0]), None)
            if not artifact:
                raise ValueError("Artifact is not registered for this run")
            path = app.safe_file(run["id"], artifact["path"], limit=artifact["kind"] != "log")
            if query.get("download") == ["1"]:
                content = path.read_bytes()
                self.output(200, content, "application/octet-stream", {
                    "Content-Disposition": f'attachment; filename="{path.name}"',
                })
                return
            size = path.stat().st_size
            with path.open("rb") as stream:
                if size > MAX_FILE:
                    stream.seek(-MAX_FILE, 2)
                content = stream.read(MAX_FILE).decode("utf-8-sig", errors="replace")
            self.output(200, {"content": content, "path": str(path), "kind": artifact["kind"],
                              "modified": path.stat().st_mtime, "truncated": size > MAX_FILE})
        elif route == "/api/metrics" and post:
            if "artifact_id" in data:
                run = app.store.get(data["run_id"])
                artifact = next((a for a in run["artifacts"] if a["id"] == data["artifact_id"] and a["kind"] == "metrics"), None)
                if artifact is None:
                    raise ValueError("Metrics artifact is not registered for this run")
                path = app.safe_file(run["id"], artifact["path"])
                if path.suffix.casefold() != ".csv":
                    raise ValueError(" ERROR - This artifact is a report, not a duration CSV. Use Results Analysis.")
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    content = stream.read()
                source = str(path)
            else:
                content, source = data["content"], data.get("name", "Manually selected CSV")
                if Path(source).suffix.casefold() not in {"", ".csv"}:
                    raise ValueError(" ERROR - Select a duration CSV. Analysis JSON and workbooks belong in Results Analysis.")
            self.output(200, parse_metrics(content) | {"source": source, "manual": "artifact_id" not in data})
        else:
            self.output(404, {"error": "Unknown API endpoint"})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(post=True)


def build_server(app, port=0):
    server = Server(("127.0.0.1", port), Handler)
    server.app = app
    server.bootstrap = secrets.token_urlsafe(32)
    server.browser_token = secrets.token_urlsafe(32)
    app.url = f"http://127.0.0.1:{server.server_port}"
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[4])
    parser.add_argument("--data-dir", type=Path, default=Path(
        os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))
    ) / "HOBL" / "factory-ui")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--demo", action="store_true", help="Fixture-only; Agency cannot be launched")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    app = Factory(args.repo, args.data_dir, args.demo)
    if not (app.repo / ".github" / "agents").is_dir():
        parser.error("--repo must name a HOBL repository with .github\\agents")
    server = build_server(app, args.port)
    url = app.url + "/#key=" + server.bootstrap
    print("HOBL Factory UI: " + url, flush=True)
    print("Working directory: " + str(app.repo), flush=True)
    print("Closing a browser or stopping this host does not cancel remote DUT work.", flush=True)
    threading.Thread(target=app.probe, daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
        server.server_close()


if __name__ == "__main__":
    main()
