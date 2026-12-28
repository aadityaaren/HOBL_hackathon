import csv
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge
from agency import AgencySession
from core import AGENTS, HEADER, Store, identity, parse_metrics, parse_spec, validate_inputs
from server import Factory, agent_inputs, build_server
from analysis import load_helper, present_report, read_report


def spec(text='Type literal text "a,\r\nb  "'):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(HEADER)
    writer.writerow([1, "Write text", text, 4, "Text appears", "True", "Keep whitespace"])
    return output.getvalue()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        (self.repo / ".github" / "agents").mkdir(parents=True)
        for agent in AGENTS:
            (self.repo / ".github" / "agents" / (agent + ".agent.md")).write_text("---\n")
        self.profiles = self.root / "profiles"
        self.profiles.mkdir()
        (self.profiles / "explicit_dut.ini").write_text("[global]\n")
        self.inputs = {
            "workload_name": "sample_workload", "workload_definition": "Write some specified text",
            "scenario_author": "Test author", "platform": "Windows", "profile": "explicit_dut",
            "profiles_dir": str(self.profiles), "execution_mode": "prepare", "run_type": "Perf",
            "iterations": 1, "runs_per_trigger": 1, "email_enabled": False,
        }
        self.app = Factory(self.repo, self.root / "data", demo_only=True)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.app.store.close)
        self.addCleanup(self.app.close)

    def run_record(self, **overrides):
        return self.app.store.create(self.inputs | overrides)

    def approved_file(self, run, content=None):
        content = content or spec()
        dest = (self.repo / "utilities" / "open_source" / "scenario_automation" / "specs" / "sample_workload.csv").resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8", newline="") as stream:
            stream.write(content)
        self.app.store.update(run["id"], approved_spec={
            "digest": identity(content), "destination": str(dest), "revision": "1",
        })
        return dest


class InputTests(Fixture):
    def test_explicit_target_and_types(self):
        for changes in ({"profile": ""}, {"profile": "missing"}, {"profile": "../other"},
                        {"profile": "explicit_dut.ini"}, {"iterations": True},
                        {"runs_per_trigger": 0}, {"platform": "macOS"},
                        {"run_type": ""}, {"model": []}, {"artifact_roots": "not a list"},
                        {"parameter_overrides": ["global:password=do-not-log"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_inputs(self.inputs | changes, self.repo)
        self.assertEqual(validate_inputs(self.inputs, self.repo)["profile"], "explicit_dut")

    def test_hidden_scheduling_and_email_not_forwarded(self):
        result = validate_inputs(self.inputs | {
            "frequency": "Weekly", "time": "03:30", "day_of_week": "Friday",
            "day_of_month": 3, "email_to": "unused@example.com",
        }, self.repo)
        for key in ("frequency", "time", "day_of_week", "day_of_month", "email_to"):
            self.assertNotIn(key, result)

    def test_conditional_schedules(self):
        settings = self.inputs | {"execution_mode": "both", "frequency": "Weekly", "time": "09:30"}
        with self.assertRaises(ValueError):
            validate_inputs(settings, self.repo)
        self.assertEqual(validate_inputs(settings | {"day_of_week": "Monday"}, self.repo)["time"], "09:30")
        for day in (0, 29, True):
            with self.assertRaises(ValueError):
                validate_inputs(settings | {"frequency": "Monthly", "day_of_month": day}, self.repo)

    def test_reserved_names_collisions_and_author_mapping(self):
        for name in ("con", "__init__", "default_params", "SomeName"):
            with self.assertRaises(ValueError):
                validate_inputs(self.inputs | {"workload_name": name}, self.repo)
        scenario = self.repo / "scenarios" / "windows"
        scenario.mkdir(parents=True)
        (scenario / "sample_workload.py").write_text("")
        with self.assertRaises(ValueError):
            validate_inputs(self.inputs, self.repo)
        self.assertEqual(agent_inputs(self.inputs)["authorname"], "Test author")
        self.assertNotIn("scenario_author", agent_inputs(self.inputs))


class SpecTests(Fixture):
    def test_multiline_payload_is_exact(self):
        literal = 'Type literal text "quotes "" and commas,\r\n\ttrailing  "'
        content = spec(literal)
        self.assertEqual(parse_spec(content)[1][2], literal)
        self.assertEqual(parse_spec(spec("x" * 150000))[1][2], "x" * 150000)
        self.assertNotEqual(identity(content), identity(content.replace("\r\n", "\n")))
        for changed in (content.replace("True", "maybe"), content.replace("1,Write", "2,Write"),
                        content.replace(",4,", ",1.5,")):
            with self.assertRaises(ValueError):
                parse_spec(changed)

    def test_changed_saved_csv_blocks_handoff(self):
        run = self.run_record()
        path = self.approved_file(run)
        self.app.bridge(run["id"], "stage", {"stage": "generation", "agent": "workloadgen", "status": "working"})
        path.write_text(spec("Changed"), encoding="utf-8", newline="")
        with self.assertRaises(ValueError):
            self.app.bridge(run["id"], "stage", {"stage": "generation", "agent": "workloadgen", "status": "working"})
        self.assertIsNone(self.app.store.get(run["id"])["approved_spec"])

    def test_exact_approval_and_single_answer(self):
        run = self.run_record()
        request = self.app.store.request(run["id"], "spec", {
            "csv": spec(), "digest": identity(spec()), "destination": str(self.root / "not-written.csv"),
            "revision": "1", "baseline": None,
        })
        with self.assertRaises(ValueError):
            self.app.answer(request["id"], {"action": "accept", "digest": "stale"})
        self.app.answer(request["id"], {"action": "accept", "digest": identity(spec())})
        with self.assertRaises(ValueError):
            self.app.answer(request["id"], {"action": "accept", "digest": identity(spec())})
        self.assertFalse((self.root / "not-written.csv").exists())
        self.assertEqual(self.app.store.get(run["id"])["approved_spec"]["digest"], identity(spec()))

    def test_new_draft_supersedes_old_approval(self):
        run = self.run_record()
        self.approved_file(run)
        first = self.app.store.request(run["id"], "spec", {"revision": "1"})
        second = self.app.store.request(run["id"], "spec", {"revision": "2"})
        self.assertEqual(self.app.store.get_request(first["id"])["result"]["reason"], "Superseded")
        self.assertEqual(self.app.store.get_request(second["id"])["status"], "pending")
        self.assertIsNone(self.app.store.get(run["id"])["approved_spec"])

    def test_execution_requires_all_four_generated_files(self):
        run = self.run_record()
        self.approved_file(run)
        args = {"stage": "execution", "agent": "workload-execute", "status": "working"}
        with self.assertRaises(ValueError):
            self.app.bridge(run["id"], "stage", args)
        dest = self.repo / "scenarios" / "windows" / "sample_workload"
        dest.mkdir(parents=True)
        for name in ("__init__.py", "sample_workload.py", "sample_workload.json", "default_params.py"):
            path = dest / name
            path.write_text("{}")
            self.app.bridge(run["id"], "artifact", {"path": str(path), "kind": "code"})
        self.assertTrue(self.app.bridge(run["id"], "stage", args)["recorded"])
        self.app.store.request(run["id"], "form", {})
        with self.assertRaises(ValueError):
            self.app.bridge(run["id"], "stage", args)

    def test_artifacts_roots_and_prepare_boundary(self):
        run = self.run_record()
        private = self.root / "outside.txt"
        private.write_text("outside")
        with self.assertRaises(ValueError):
            self.app.safe_file(run["id"], str(private))
        with self.assertRaises(ValueError):
            self.app.bridge(run["id"], "device", {"profile": "explicit_dut", "status": "queued", "source": "test"})
        (self.repo / "inside.txt").write_text("inside")
        self.assertEqual(self.app.safe_file(run["id"], "inside.txt"), (self.repo / "inside.txt").resolve())

    def test_existing_owned_revision(self):
        run = self.run_record()
        path = self.approved_file(run)
        self.app.bridge(run["id"], "artifact", {"path": str(path), "kind": "spec"})
        with patch.object(self.app, "wait_answer", return_value={"action": "decline", "feedback": "Not yet"}):
            result = self.app.bridge(run["id"], "review_spec", {
                "csv": spec("Revised"), "destination": str(path), "revision": "2",
            })
        self.assertFalse(result["approved"])
        self.assertIsNone(self.app.store.get(run["id"])["approved_spec"])

    def test_out_of_scope_link(self):
        run = self.run_record()
        outside = self.root / "private"
        outside.mkdir()
        (outside / "private.txt").write_text("outside")
        link = self.repo / "link"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.app.safe_file(run["id"], str(link / "private.txt"))

    def test_correlated_metric_discovery(self):
        run = self.run_record()
        results = self.repo / "results" / "selected"
        results.mkdir(parents=True)
        (results / "selected_PerfMetrics.csv").write_text("Launch,15\n")
        utc = results / "perf_utc"
        utc.mkdir()
        (utc / "selected_PerfUtcMetrics.csv").write_text("Launch,16\n")
        unrelated = self.repo / "results" / "other_PerfMetrics.csv"
        unrelated.write_text("Unrelated,999\n")
        self.app.discover_metrics(run["id"], str(results))
        paths = {Path(a["path"]).name for a in self.app.store.get(run["id"])["artifacts"]}
        self.assertEqual(paths, {"selected_PerfMetrics.csv", "selected_PerfUtcMetrics.csv"})


class MetricsAndStoreTests(Fixture):
    def test_metrics_occurrences_partial_and_nonfinite(self):
        parsed = parse_metrics('\ufeffLaunch,125\nLaunch,140\nbad,NaN\nbad,inf\nnegative,-2\nheader,duration\n"incomplete')
        self.assertEqual([r["occurrence"] for r in parsed["metrics"]], [1, 2])
        self.assertEqual([r["duration"] for r in parsed["metrics"]], [125, 140])
        self.assertEqual(len(parsed["warnings"]), 5)
        self.assertEqual(parse_metrics("")["metrics"], [])

    def test_event_cursor_redaction_and_restart(self):
        run = self.run_record()
        for i in range(205):
            self.app.store.event(run["id"], "test", {"i": i, "password": "do-not-export"})
        first = self.app.store.events(run["id"])
        self.assertEqual(len(first), 200)
        second = self.app.store.events(run["id"], first[-1]["seq"])
        self.assertEqual(len(second), 6)
        self.assertEqual(second[0]["data"]["password"], "[redacted]")
        self.app.store.request(run["id"], "form", {})
        other = Factory(self.repo, self.root / "data", demo_only=True)
        try:
            self.assertEqual(other.store.get(run["id"])["status"], "disconnected")
            self.assertEqual(other.store.requests(run["id"])[0]["result"]["action"], "cancel")
        finally:
            other.store.close()

    def test_confirmed_start_is_idempotent(self):
        self.app.demo_only = False
        self.app.agency = "mock-agency"
        with patch("server.AgencySession") as transport:
            session = transport.return_value
            session.closed = False
            review = self.app.review(self.inputs)
            first = self.app.start(review["review_id"])
            second = self.app.start(review["review_id"])
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(len(self.app.store.runs()), 1)
            self.assertEqual(transport.call_count, 1)
            for _ in range(50):
                if session.prompt.called:
                    break
                time.sleep(0.01)
            self.assertIn('"authorname": "Test author"', session.prompt.call_args.args[0])

    def test_duplicate_answers_race(self):
        run = self.run_record()
        request = self.app.store.request(run["id"], "form", {"requestedSchema": {}})
        decisions = []
        def answer():
            try:
                self.app.answer(request["id"], {"action": "accept", "content": {}})
                decisions.append("accepted")
            except ValueError:
                decisions.append("stale")
        threads = [threading.Thread(target=answer) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(decisions, ["accepted", "stale"])


class AttentionTests(Fixture):
    def test_named_stage_reason_survives_idle_activity_and_child_completion(self):
        run = self.run_record()
        for agent, stage in zip(AGENTS, ("specification", "specification", "generation", "execution")):
            with self.subTest(agent=agent):
                reason = f"{agent}: required infrastructure is unavailable"
                self.app.bridge(run["id"], "stage", {
                    "stage": stage, "agent": agent, "status": "blocked", "message": reason,
                })
                self.app.store.update(run["id"], status="idle")
                session = AgencySession(self.app, run["id"])
                session.subagent_event({"type": "subagent.started", "agentId": "child-" + agent,
                                        "data": {"agentName": agent}})
                session.notification({"method": "session/update", "params": {
                    "agentId": "child-" + agent, "update": {
                        "sessionUpdate": "agent_message_chunk", "content": {"text": "ordinary activity"},
                    },
                }})
                session.subagent_event({"type": "subagent.completed", "agentId": "child-" + agent, "data": {}})
                self.app.agent_update(run["id"], agent, status="idle")
                current = self.app.store.get(run["id"])
                self.assertEqual(current["status"], "idle")
                self.assertEqual(current["attention"][f"{agent}:{stage}"]["message"], reason)
        self.assertEqual(len(current["attention"]), 4)
        other = self.run_record()
        self.assertEqual(other["attention"], {})

    def test_issue_updates_and_only_same_scope_reports_resolve_it(self):
        run = self.run_record()
        report = {"stage": "specification", "agent": "specgen", "status": "blocked", "message": "Need a path"}
        self.app.bridge(run["id"], "stage", report)
        first = self.app.store.get(run["id"])["attention"]["specgen:specification"]
        self.app.bridge(run["id"], "stage", report | {"status": "failed", "message": "Path is inaccessible"})
        issues = self.app.store.get(run["id"])["attention"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues["specgen:specification"]["id"], first["id"])
        self.assertEqual(issues["specgen:specification"]["status"], "failed")
        for different in ({"agent": "workload-orchestrator"}, {"stage": "results"}):
            self.app.bridge(run["id"], "stage", report | different | {"status": "finished"})
            self.assertTrue(self.app.store.get(run["id"])["attention"])
        question = self.app.store.request(run["id"], "form", {"message": "Choose a path"})
        self.app.answer(question["id"], {"action": "accept", "content": {"answer": "chosen"}})
        self.assertTrue(self.app.store.get(run["id"])["attention"])
        self.app.bridge(run["id"], "stage", report | {"status": "working"})
        self.assertFalse(self.app.store.get(run["id"])["attention"])
        self.app.bridge(run["id"], "stage", report)
        self.app.bridge(run["id"], "stage", report | {"status": "finished"})
        self.assertFalse(self.app.store.get(run["id"])["attention"])

    def test_missing_reason_bounded_messages_and_no_log_inference(self):
        run = self.run_record()
        for kind in ("log", "acp.tool_call_update", "message"):
            self.app.store.event(run["id"], kind, {"message": "ERROR blocked failed", "status": "failed"}, "specgen")
        self.app.store.event(run["id"], "stage", {
            "agent": "unrelated-agent", "stage": "execution", "status": "failed", "message": "Not factory coverage",
        })
        self.assertFalse(self.app.store.get(run["id"])["attention"])
        report = {"stage": "execution", "agent": "workload-execute", "status": "blocked"}
        self.app.bridge(run["id"], "stage", report)
        issue = self.app.store.get(run["id"])["attention"]["workload-execute:execution"]
        self.assertIn("without providing a reason", issue["message"])
        self.app.bridge(run["id"], "stage", report | {"message": "<img onerror=alert(1)>" + "x" * 4100})
        issue = self.app.store.get(run["id"])["attention"]["workload-execute:execution"]
        self.assertEqual(len(issue["message"]), 4000)
        self.assertTrue(issue["truncated"])
        self.assertTrue(issue["message"].startswith("<img"))
        self.app.store.event(run["id"], "runtime.error", {"message": "ACP connection failed"})
        issue = self.app.store.get(run["id"])["attention"]["session"]
        self.assertEqual(issue["message"], "ACP connection failed")
        self.assertEqual(issue["source"], "runtime.error")

    def test_legacy_reconstruction_long_history_and_host_restart(self):
        run = self.run_record()
        reports = [
            {"stage": "specification", "agent": "specgen", "status": "blocked", "message": "Old issue"},
            {"stage": "specification", "agent": "specgen", "status": "finished"},
            {"stage": "execution", "agent": "workload-execute", "status": "blocked", "message": "HOBLweb Poke is missing"},
        ]
        for report in reports:
            self.app.bridge(run["id"], "stage", report)
        with self.app.store.lock:
            doc = self.app.store.get(run["id"])
            doc.pop("attention")
            self.app.store.db.execute("UPDATE runs SET doc=? WHERE id=?", (json.dumps(doc), run["id"]))
            self.app.store.db.executemany(
                "INSERT INTO events(run_id,at,kind,data) VALUES (?,?,?,?)",
                [(run["id"], run["created"], "log", '{"message":"noise"}')] * 2100,
            )
            self.app.store.db.commit()
        expected = self.app.store.get(run["id"])["attention"]
        self.assertEqual(list(expected), ["workload-execute:execution"])
        self.assertEqual(expected["workload-execute:execution"]["message"], "HOBLweb Poke is missing")
        self.assertEqual(self.app.store.runs()[0]["attention"], expected)
        self.app.close()
        self.app.store.close()
        restarted = Factory(self.repo, self.root / "data", demo_only=True)
        try:
            restored = restarted.store.get(run["id"])
            self.assertEqual(restored["status"], "disconnected")
            self.assertEqual(restored["attention"], expected)
            self.assertEqual(len(restarted.store.events(run["id"])), 200)
        finally:
            restarted.close()
            restarted.store.close()


class TransportTests(Fixture):
    def test_acp_form_and_permission_response_routing(self):
        run = self.run_record()
        session = AgencySession(self.app, run["id"])
        self.app.sessions[run["id"]] = session
        outgoing = []
        session.send = outgoing.append
        with patch.object(self.app, "wait_answer", return_value={"action": "accept", "content": {"value": "yes"}}):
            session.incoming({"id": 41, "method": "elicitation/create", "params": {"message": "Test"}})
        self.assertEqual(outgoing[-1], {"jsonrpc": "2.0", "id": 41, "result": {"action": "accept", "content": {"value": "yes"}}})
        with patch.object(self.app, "wait_answer", return_value={"action": "accept", "optionId": "allow_once"}):
            session.incoming({"id": 42, "method": "session/request_permission", "params": {}})
        self.assertEqual(outgoing[-1]["result"]["outcome"]["optionId"], "allow_once")

    def test_named_child_questions_keep_transport_identity(self):
        run = self.run_record()
        session = AgencySession(self.app, run["id"])
        outgoing = []
        session.send = outgoing.append
        for index, name in enumerate(AGENTS, 50):
            child = f"child-{index}"
            session.subagent_event({"type": "subagent.started", "agentId": child,
                                    "data": {"agentName": name}})
            for method in ("elicitation/create", "session/request_permission"):
                with patch.object(self.app, "wait_answer", return_value={
                    "action": "accept", "content": {"answer": "yes"}, "optionId": "allow_once",
                }):
                    session.incoming({"id": index, "method": method, "params": {
                        "_meta": {"github.com/copilot": {"agentId": child}},
                        "message": "A decision is required",
                    }})
                request = self.app.store.requests(run["id"])[-1]
                self.assertEqual(request["origin"], child)
                self.assertEqual(request["data"]["factoryAgent"], name)
                self.assertEqual(outgoing[-1]["id"], index)
                self.assertIn("result", outgoing[-1])

    def test_explicit_stop_is_not_reported_as_a_session_failure(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                run = self.run_record()
                session = AgencySession(self.app, run["id"])
                def disconnect(*args, **kwargs):
                    if stop:
                        session.close()
                    raise ValueError("Agency connection closed")
                session.turn_lock.acquire()
                with patch.object(session, "call", side_effect=disconnect):
                    session._prompt("Fixture only; no Agency launched")
                current = self.app.store.get(run["id"])
                if stop:
                    self.assertEqual(current["status"], "interrupted")
                    self.assertEqual(current["attention"], {})
                    self.assertEqual(self.app.store.events(run["id"])[-1]["kind"], "runtime.cancelled")
                else:
                    self.assertEqual(current["status"], "failed")
                    self.assertEqual(current["attention"]["session"]["message"], "Agency connection closed")

    def test_hidden_thoughts_omitted_and_effective_model_reported(self):
        run = self.run_record()
        session = AgencySession(self.app, run["id"])
        count = len(self.app.store.events(run["id"]))
        session.notification({"method": "session/update", "params": {"update": {
            "sessionUpdate": "agent_thought_chunk", "content": {"text": "not user-visible"},
        }}})
        self.assertEqual(len(self.app.store.events(run["id"])), count)
        session.options([{"id": "model", "currentValue": "observed-model"}])
        self.assertEqual(self.app.store.get(run["id"])["agents"]["workload-orchestrator"]["model"], "observed-model")
        session.notification({"method": "session/update", "params": {"agentId": "child-id", "update": {
            "sessionUpdate": "config_option_update", "configOptions": [{"id": "model", "currentValue": "child-model"}],
        }}})
        record = self.app.store.get(run["id"])
        self.assertEqual(record["agents"]["child-id"]["model"], "child-model")
        self.assertEqual(record["agents"]["workload-orchestrator"]["model"], "observed-model")
        for agent in ("child-id", "workload-orchestrator"):
            session.notification({"method": "session/update", "params": {"agentId": agent, "update": {
                "sessionUpdate": "usage_update", "used": 123, "size": 1000,
            }}})
        self.assertEqual(set(self.app.store.get(run["id"])["usage"]["agents"]), {"child-id", "workload-orchestrator"})

    def test_child_metadata_configuration_does_not_change_parent_model(self):
        run = self.run_record()
        session = AgencySession(self.app, run["id"])
        session.options([{"id": "model", "currentValue": "parent-model"}])
        session.notification({"method": "session/update", "params": {"update": {
            "sessionUpdate": "config_option_update",
            "_meta": {"github.com/copilot": {"agentId": "child-id"}},
            "configOptions": [{"id": "model", "currentValue": "child-model"}],
        }}})
        agents = self.app.store.get(run["id"])["agents"]
        self.assertEqual(agents["child-id"]["model"], "child-model")
        self.assertEqual(agents["workload-orchestrator"]["model"], "parent-model")

    def test_journal_models_correlate_children_without_replaying_or_retaining_content(self):
        run = self.run_record()
        session = AgencySession(self.app, run["id"])
        session.journal_path = self.root / "events.jsonl"
        session.read_journal()
        self.app.agent_update(run["id"], "specgen", status="working", stage="specification")
        events = [
            {"type": "assistant.message", "data": {"content": "not retained"}},
            {"type": "subagent.started", "agentId": "first", "data": {
                "agentName": "specgen", "model": "child-model", "agentDescription": "not retained",
            }},
            {"type": "subagent.started", "agentId": "second", "data": {
                "agentName": "specgen", "model": "second-model",
            }},
            {"type": "subagent.completed", "agentId": "first", "data": {
                "agentName": "specgen", "model": "child-model",
            }},
        ]
        session.journal_path.write_bytes(b"".join(json.dumps(e).encode() + b"\n" for e in events))
        session.read_journal()
        agents = self.app.store.get(run["id"])["agents"]
        self.assertEqual(agents["specgen"]["model"], "second-model")
        self.assertEqual(agents["specgen"]["stage"], "specification")
        self.assertEqual(agents["first"]["status"], "finished")
        self.assertEqual(agents["second"]["name"], "specgen")
        count = len(self.app.store.events(run["id"]))
        session.read_journal()
        self.assertEqual(len(self.app.store.events(run["id"])), count)
        update = json.dumps({"type": "subagent.configured", "agentId": "second",
                             "data": {"model": "updated-model"}}).encode()
        with session.journal_path.open("ab") as stream:
            stream.write(update[:20])
        session.read_journal()
        self.assertEqual(len(self.app.store.events(run["id"])), count)
        with session.journal_path.open("ab") as stream:
            stream.write(update[20:] + b"\n")
        session.read_journal()
        agents = self.app.store.get(run["id"])["agents"]
        self.assertEqual(agents["specgen"]["model"], "updated-model")
        self.assertNotIn("workload-orchestrator", agents)
        self.assertNotIn("not retained", json.dumps(self.app.store.events(run["id"])))
        session.subagent_event({"type": "subagent.started", "agentId": "third", "data": {"agentName": "specgen"}})
        self.assertIsNone(self.app.store.get(run["id"])["agents"]["specgen"]["model"])

    def test_bridge_tool_contract(self):
        self.assertEqual(bridge.handle({"method": "initialize", "params": {"protocolVersion": "x"}})["protocolVersion"], "x")
        tools = bridge.handle({"method": "tools/list"})["tools"]
        self.assertEqual({t["name"] for t in tools}, {
            "stage", "review_spec", "artifact", "device", "execution_result", "analysis_report",
        })
        self.assertIn("csv", next(t for t in tools if t["name"] == "review_spec")["inputSchema"]["required"])


class AnalysisTests(Fixture):
    def executed_result(self, **overrides):
        run = self.run_record(execution_mode="run_now", iterations=6)
        folder = self.repo / "results" / run["id"]
        folder.mkdir(parents=True)
        for number in range(6):
            directory = folder / f"sample_workload_{number:03d}"
            directory.mkdir()
            (directory / "hobl.log").write_text(
                "Override - global : dashboard_plan_id = 41\n"
                "Override - global : dashboard_scenario_id = 51\n"
                "Override - global : iterations = 6\n"
                "Override - global : tools = perf_utc\n", encoding="utf-8")
            (directory / "run_info.csv").write_text("Scenario,sample_workload\n", encoding="utf-8")
            (directory / ".PASS").touch()
        arguments = {
            "workload": "sample_workload", "profile": "explicit_dut", "plan_id": 41,
            "scenario_id": 51, "iterations": 6, "completed_iterations": 6,
            "status": "pass", "tools": ["perf_utc"], "result_dir": str(folder), "source": "canonical monitor",
        } | overrides
        result = self.app.bridge(run["id"], "execution_result", arguments)
        return run, result

    def finish_stages(self, run):
        for stage in ("execution", "results"):
            self.app.bridge(run["id"], "stage", {
                "agent": "workload-execute", "stage": stage, "status": "finished",
            })

    def report(self, result):
        import hashlib

        helper = load_helper()
        folder = Path(result["result_dir"])
        outputs = {key: folder / f"analysis.{extension}" for key, extension in (
            ("excel", "xlsx"), ("powerpoint", "pptx"), ("manifest", "json"))}
        for key in ("excel", "powerpoint"):
            outputs[key].write_bytes(b"Fixture report - no Office application used")
        sources = {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in folder.glob("*/*") if p.is_file()}
        context = {
            "workload": result["workload"], "profile": result["profile"],
            "planId": result["plan_id"], "scenarioId": result["scenario_id"],
            "iterations": result["iterations"], "deviceName": "",
            "measurementSettings": {"global:tools": "perf_utc"},
            "powerCalculationScript": "", "powerCalculationSha256": None,
            "analyzerSha256": "0" * 64, "sources": sources,
        }
        metrics = [
            helper.metric_record(helper.Metric("Performance metrics", "Office-Word-Boot v2", "ms", [1, 2, 3, 4, 5, 6])),
            helper.metric_record(helper.Metric("Performance metrics", "Teams FPS", "fps", [30] * 6)),
        ]
        report = helper.result_record("analysis", context)
        report.update({
            "status": "pass", "workloadStatus": "pass", "tools": ["perf_utc"],
            "counts": {"requested": 6, "completed": 6, "passed": 6, "failed": 0, "terminated": 0, "skipped": 0},
            "metricCount": len(metrics), "metrics": metrics,
            **{key: str(path) for key, path in outputs.items()},
            "outputHashes": {str(outputs[key]): hashlib.sha256(outputs[key].read_bytes()).hexdigest()
                             for key in ("excel", "powerpoint")},
        })
        helper.validate_result(report)
        outputs["manifest"].write_text(json.dumps(report), encoding="utf-8")
        return report

    def test_completion_threshold_and_measurement_gates(self):
        run, result = self.executed_result()
        self.app.agency = "mock-agency"
        with self.assertRaisesRegex(ValueError, "both Execution and Results"):
            self.app.analyse(run["id"], result["id"])
        self.finish_stages(run)
        current = self.app.store.get(run["id"])
        for changes, reason in (
            ({"completed_iterations": 5}, "Not all"),
            ({"tools": ["run_report"]}, "power_light"),
        ):
            self.assertIn(reason, self.app.analysis_eligibility(current, result | changes))
        for count in (1, 4, 5, 6):
            self.assertIsNone(self.app.analysis_eligibility(current, result | {
                "iterations": count, "completed_iterations": count,
            }))
        with self.assertRaisesRegex(ValueError, "not registered"):
            self.app.analyse(run["id"], "another-run-result")
        (Path(result["result_dir"]) / "sample_workload_005" / ".RUNNING").touch()
        with self.assertRaisesRegex(ValueError, "still active"):
            self.app.analyse(run["id"], result["id"])

    def test_click_launches_dataanalysis_once_and_preserves_workload_state(self):
        run, result = self.executed_result()
        self.finish_stages(run)
        self.app.agency = "mock-agency"
        with patch("server.AgencySession") as transport:
            session = transport.return_value
            session.closed = False
            session.turn_lock.locked.return_value = False
            analysis = self.app.analyse(run["id"], result["id"])
            again = self.app.analyse(run["id"], result["id"])
            self.assertEqual(analysis["request_id"], again["request_id"])
            self.assertEqual(transport.call_count, 1)
            transport.assert_called_once_with(self.app, run["id"], agent_name="dataanalysis")
            for _ in range(50):
                if session.prompt.called:
                    break
                time.sleep(0.01)
            prompt = session.prompt.call_args.args[0]
            self.assertIn("dataanalysis.agent.md", prompt)
            self.assertIn(result["result_dir"].replace("\\", "\\\\"), prompt)
            self.assertIn("analysis_report", prompt)
            self.assertIn('"scenario_id": 51', prompt)
            self.assertEqual(self.app.store.get(run["id"])["stage_status"]["execution"], "finished")

    def test_report_identity_hashes_and_major_percentiles(self):
        run, result = self.executed_result()
        self.finish_stages(run)
        analysis = {"request_id": "request-1", "result_id": result["id"], "status": "working", "report": None}
        self.app.store.update(run["id"], analysis=analysis)
        report = self.report(result)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.app.bridge(run["id"], "analysis_report", {"request_id": "another", "manifest": report["manifest"]})
        self.app.bridge(run["id"], "analysis_report", {"request_id": "request-1", "manifest": report["manifest"]})
        current = self.app.store.get(run["id"])
        self.assertEqual(current["analysis"]["status"], "pass")
        self.assertEqual(len(current["analysis"]["artifacts"]), 3)
        chart = current["analysis"]["report"]["charts"][0]
        self.assertEqual(chart["curve"][70], [70, 4.5])
        self.assertEqual(len(chart["observations"]), 6)
        major = current["analysis"]["report"]["majorMetrics"]
        self.assertEqual(next(m for m in major if m["label"] == "Office-Word-Boot v2")["P90"], 5.5)
        self.assertFalse(next(m for m in major if m["label"] == "Office-Outlook-Boot v2")["available"])
        self.assertEqual(next(m for m in major if m["label"] == "Teams FPS")["unit"], "fps")
        with self.assertRaisesRegex(ValueError, "identity"):
            read_report(report["manifest"], result | {"scenario_id": 99},
                        lambda p: self.app.safe_file(run["id"], p))
        Path(report["excel"]).write_bytes(b"Changed by another user")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            read_report(report["manifest"], result, lambda p: self.app.safe_file(run["id"], p))

    def test_short_report_presentation_keeps_values_without_percentile_charts(self):
        helper = load_helper()
        for count in (1, 4, 5, 6):
            with self.subTest(count=count):
                metric = helper.metric_record(helper.Metric(
                    "Performance metrics", "Office-Word-Boot v2", "ms", list(range(1, count + 1))))
                report = {
                    "metrics": [metric], "counts": {"requested": count},
                    "status": "pass", "workloadStatus": "pass", "tools": ["perf_utc"], "issues": [],
                }
                presented = present_report(report)
                selected = next(m for m in presented["majorMetrics"] if m["label"] == "Office-Word-Boot v2")
                self.assertEqual(selected["values"], list(range(1, count + 1)))
                self.assertEqual(len(presented["charts"]), 1 if count >= 5 else 0)

    def test_analysis_failure_or_question_does_not_trigger_execution(self):
        run, result = self.executed_result()
        self.finish_stages(run)
        current = self.app.store.get(run["id"])["status"]
        self.app.store.update(run["id"], analysis={
            "request_id": "request-1", "result_id": result["id"], "status": "working", "report": None,
        })
        self.app.finish_analysis(run["id"], "request-1")
        self.assertEqual(self.app.store.get(run["id"])["analysis"]["status"], "blocked")
        self.assertEqual(self.app.store.get(run["id"])["status"], current)
        self.app.agency = "mock-agency"
        self.app.store.request(run["id"], "form", {"message": "Missing dependency approval"})
        with self.assertRaisesRegex(ValueError, "question"):
            self.app.analyse(run["id"], result["id"])

    def test_analysis_agent_completion_without_manifest_keeps_workload_status(self):
        run, result = self.executed_result()
        self.finish_stages(run)
        self.app.store.update(run["id"], status="finished", analysis={
            "request_id": "request-1", "result_id": result["id"], "status": "working", "report": None,
        })
        session = AgencySession(self.app, run["id"], agent_name="dataanalysis")
        session.analysis_request = "request-1"
        session.turn_lock.acquire()
        with patch.object(session, "call", return_value={"stopReason": "end_turn"}):
            session._prompt("Analyze only this invocation; no workload submission")
        current = self.app.store.get(run["id"])
        self.assertEqual(current["status"], "finished")
        self.assertEqual(current["analysis"]["status"], "blocked")
        self.assertEqual(current["stage_status"]["execution"], "finished")
        self.assertFalse(session.turn_lock.locked())

    def test_result_scope_rejects_another_profile_or_unapproved_folder(self):
        for changes in ({"profile": "other"}, {"workload": "other"},
                        {"result_dir": str(self.root)}, {"plan_id": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.executed_result(**changes)


class HttpTests(Fixture):
    def setUp(self):
        super().setUp()
        self.server = build_server(self.app)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.cookie = ""

    def request(self, route, data=None, headers=None):
        base = {"Cookie": self.cookie}
        if data is not None:
            base.update({"Content-Type": "application/json", "X-Factory-Request": "1"})
        base.update(headers or {})
        request = urllib.request.Request(self.app.url + route, headers=base,
                                         data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                body = response.read()
                if route == "/api/auth":
                    self.cookie = response.headers["Set-Cookie"].split(";")[0]
                return response.status, json.loads(body) if response.headers.get_content_type() == "application/json" else body
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def auth(self):
        self.assertEqual(self.request("/api/auth", {"key": self.server.bootstrap})[0], 200)

    def test_auth_origin_host_and_invalid_json_shape(self):
        self.assertEqual(self.request("/api/runs")[0], 401)
        self.assertEqual(self.request("/api/auth", {"key": "wrong"})[0], 403)
        self.auth()
        self.assertEqual(self.request("/api/runs")[0], 200)
        self.assertEqual(self.request("/api/demo", {}, {"Origin": "http://example.test"})[0], 403)
        self.assertEqual(self.request("/api/health", headers={"Host": "example.test"})[0], 403)
        self.assertEqual(self.request("/api/demo", [])[0], 400)

    def test_fixture_question_revision_approval_and_history(self):
        self.auth()
        _, run = self.request("/api/demo", {})
        _, snapshot = self.request("/api/run?id=" + run["id"])
        question = snapshot["requests"][0]
        self.assertEqual(self.request("/api/answer", {"id": question["id"], "result": {
            "action": "accept", "content": {"dwell_seconds": 15},
        }})[0], 200)
        draft = self.app.store.requests(run["id"])[-1]
        self.assertIn("Wait 15 seconds", draft["data"]["csv"])
        self.app.answer(draft["id"], {"action": "decline", "feedback": "Correction"})
        revised = self.app.store.requests(run["id"])[-1]
        self.assertNotEqual(draft["id"], revised["id"])
        self.app.answer(revised["id"], {"action": "accept", "digest": revised["data"]["digest"]})
        self.assertEqual(self.app.store.get(run["id"])["status"], "finished")
        self.assertFalse(Path(revised["data"]["destination"]).exists())
        self.assertEqual(self.request("/api/runs")[1][0]["id"], run["id"])

    def test_invalid_artifact_and_metrics_fallback(self):
        self.auth()
        run = self.run_record()
        self.assertEqual(self.request("/api/metrics", {"run_id": run["id"], "artifact_id": "missing"})[0], 400)
        _, parsed = self.request("/api/metrics", {"content": "Launch,15\nLaunch,16\n", "name": "manual.csv"})
        self.assertTrue(parsed["manual"])
        self.assertEqual(len(parsed["metrics"]), 2)

    def test_analysis_endpoint_accepts_only_registered_run_selection_and_binary_download(self):
        self.auth()
        with patch.object(self.app, "analyse", return_value={"status": "working"}) as analyse:
            self.assertEqual(self.request("/api/analyse", {"run_id": "selected", "result_id": "result-1"})[0], 200)
            analyse.assert_called_once_with("selected", "result-1")
            self.assertEqual(self.request("/api/analyse", {
                "run_id": "selected", "result_id": "result-1", "result_dir": "another folder",
            })[0], 400)
            self.assertEqual(analyse.call_count, 1)
        run = self.run_record()
        report = self.repo / "report.pptx"
        content = b"PK\x00\xffbinary power point fixture"
        report.write_bytes(content)
        artifact = self.app.bridge(run["id"], "artifact", {"path": str(report), "kind": "report"})
        status, downloaded = self.request(f"/api/artifact?run_id={run['id']}&id={artifact['id']}&download=1")
        self.assertEqual(status, 200)
        self.assertEqual(downloaded, content)

    def test_static_assets_and_no_real_work_in_demo(self):
        for route in ("/", "/app.js", "/style.css"):
            self.assertEqual(self.request(route)[0], 200)
        self.auth()
        self.assertEqual(self.request("/api/runs", {"review_id": "anything"})[0], 400)

    def test_full_export_and_large_log_tail(self):
        self.auth()
        run = self.run_record()
        for i in range(205):
            self.app.store.event(run["id"], "example", {"row": i})
        _, exported = self.request("/api/events?run_id=" + run["id"])
        self.assertEqual(len(exported.splitlines()), 206)
        log = self.repo / "large.log"
        log.write_bytes(b"old\n" * (3 * 1024 * 1024) + b"recent log tail\n")
        artifact = self.app.bridge(run["id"], "artifact", {"path": str(log), "kind": "log"})
        status, preview = self.request(f"/api/artifact?run_id={run['id']}&id={artifact['id']}")
        self.assertEqual(status, 200)
        self.assertTrue(preview["truncated"])
        self.assertTrue(preview["content"].endswith("recent log tail\n"))


if __name__ == "__main__":
    unittest.main()
