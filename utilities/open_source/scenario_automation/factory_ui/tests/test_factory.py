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


class ReuseTests(Fixture):
    def completed_scenario(self):
        run = self.run_record(execution_mode="run_now")
        approved = self.approved_file(run)
        self.app.bridge(run["id"], "artifact", {"path": str(approved), "kind": "spec"})
        folder = self.repo / "scenarios" / "windows" / "sample_workload"
        folder.mkdir(parents=True)
        for name in ("__init__.py", "sample_workload.py", "sample_workload.json", "default_params.py"):
            path = folder / name
            path.write_text("{}" if name.endswith(".json") else "# Existing generated scenario\n")
            self.app.bridge(run["id"], "artifact", {"path": str(path), "kind": "code"})
        self.app.store.update(run["id"], status="finished", stage_status={"generation": "finished", "execution": "finished"})
        result = {
            "workload": "sample_workload", "profile": "explicit_dut", "plan_id": 41, "scenario_id": 51,
            "iterations": 1, "completed_iterations": 1, "status": "pass", "tools": ["perf_utc"],
            "result_dir": str(self.repo), "source": "Existing completed invocation",
        }
        self.app.bridge(run["id"], "execution_result", result)
        return self.app.store.get(run["id"]), result

    def start_reuse(self, source, transport, **changes):
        self.app.demo_only = False
        self.app.agency = "mock-agency"
        transport.return_value.closed = False
        transport.return_value.turn_lock.locked.return_value = False
        review = self.app.review(source["inputs"] | changes, source_run_id=source["id"])
        return self.app.start(review["review_id"]), review

    def test_only_ui_generated_executed_scenarios_are_listed_and_missing_files_are_explicit(self):
        self.run_record()
        source, _ = self.completed_scenario()
        scenarios = self.app.reusable_scenarios()
        self.assertEqual([item["run_id"] for item in scenarios], [source["id"]])
        self.assertIsNone(scenarios[0]["unavailable_reason"])
        (self.repo / "scenarios" / "windows" / "sample_workload" / "default_params.py").unlink()
        self.assertIn("missing", self.app.reusable_scenarios()[0]["unavailable_reason"])
        with self.assertRaises(ValueError):
            self.app.review(source["inputs"], source_run_id=source["id"])

    def test_reuse_starts_executor_once_with_new_settings_and_isolated_results(self):
        source, _ = self.completed_scenario()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.app.review(source["inputs"])
        with patch("server.AgencySession") as transport:
            run, review = self.start_reuse(source, transport, iterations=3, runs_per_trigger=2, tools="perf_utc")
            self.assertEqual(self.app.start(review["review_id"])["id"], run["id"])
            transport.assert_called_once_with(self.app, run["id"], agent_name="workload-execute")
            for _ in range(50):
                if transport.return_value.prompt.called:
                    break
                time.sleep(0.01)
            prompt = transport.return_value.prompt.call_args.args[0]
            self.assertIn('"workload": "sample_workload"', prompt)
            self.assertIn('"iterations": 3', prompt)
            self.assertIn("Do not invoke specgen, workloadgen", prompt)
            self.assertEqual(run["stage"], "execution")
            self.assertEqual(run["reuse"]["source_run_id"], source["id"])
            self.assertEqual(run["results"], [])
            self.assertEqual(run["device"], {})
            self.assertIsNone(run["analysis"])
            self.assertNotEqual(run["id"], source["id"])
            self.assertIn("_reuse_", run["inputs"]["testplan_name"])
            self.app.bridge(run["id"], "stage", {
                "agent": "workload-execute", "stage": "execution", "status": "working",
            })
            self.assertEqual(self.app.store.get(source["id"])["results"], source["results"])
            self.assertEqual(len(self.app.reusable_scenarios()), 1)
            session = transport.return_value
        session.closed = True
        with patch("server.AgencySession") as transport:
            repeated, _ = self.start_reuse(source, transport, iterations=2)
            self.assertNotEqual(repeated["id"], run["id"])
            self.assertEqual(repeated["inputs"]["workload_name"], run["inputs"]["workload_name"])
            self.assertNotEqual(repeated["inputs"]["testplan_name"], run["inputs"]["testplan_name"])
            self.assertEqual(repeated["results"], [])

    def test_reuse_rejects_identity_changes_and_files_changed_after_review(self):
        source, _ = self.completed_scenario()
        self.app.demo_only = False
        with self.assertRaisesRegex(ValueError, "cannot change"):
            self.app.review(source["inputs"] | {"workload_name": "other"}, source_run_id=source["id"])
        with self.assertRaisesRegex(ValueError, "profile does not exist"):
            self.app.review(source["inputs"] | {"profile": "missing"}, source_run_id=source["id"])
        review = self.app.review(source["inputs"], source_run_id=source["id"])
        path = self.repo / "scenarios" / "windows" / "sample_workload" / "sample_workload.py"
        path.write_text("# Changed after review\n")
        self.app.demo_only = False
        self.app.agency = "mock-agency"
        with patch("server.AgencySession") as transport, self.assertRaisesRegex(ValueError, "changed after selection"):
            self.app.start(review["review_id"])
        transport.assert_not_called()
        self.assertEqual(len(self.app.store.runs()), 1)

    def test_completed_idle_source_session_is_retired_but_active_turn_is_not(self):
        source, _ = self.completed_scenario()
        self.app.demo_only = False
        self.app.agency = "mock-agency"
        previous = AgencySession(self.app, source["id"], agent_name="workload-execute")
        self.app.sessions[source["id"]] = previous
        previous.turn_lock.acquire()
        review = self.app.review(source["inputs"], source_run_id=source["id"])
        with patch("server.AgencySession") as transport:
            with self.assertRaisesRegex(ValueError, "session is already open"):
                self.app.start(review["review_id"])
            transport.assert_not_called()
        self.assertFalse(previous.closed)
        previous.turn_lock.release()
        with patch("server.AgencySession") as transport:
            transport.return_value.closed = False
            run = self.app.start(review["review_id"])
        self.assertTrue(previous.closed)
        self.assertEqual(run["reuse"]["source_run_id"], source["id"])

    def test_reuse_blocks_regeneration_old_invocations_and_late_source_changes(self):
        source, previous = self.completed_scenario()
        with patch("server.AgencySession") as transport:
            run, _ = self.start_reuse(source, transport)
            for tool, args in (
                ("review_spec", {}),
                ("stage", {"stage": "generation", "agent": "workloadgen", "status": "working"}),
                ("stage", {"stage": "specification", "agent": "specgen", "status": "working"}),
            ):
                with self.subTest(tool=tool, args=args), self.assertRaisesRegex(ValueError, "execution and results only"):
                    self.app.bridge(run["id"], tool, args)
            with self.assertRaisesRegex(ValueError, "new invocation"):
                self.app.bridge(run["id"], "execution_result", previous)
            path = self.repo / "scenarios" / "windows" / "sample_workload" / "sample_workload.py"
            path.write_text("# Changed after startup\n")
            with self.assertRaisesRegex(ValueError, "files changed"):
                self.app.bridge(run["id"], "stage", {
                    "stage": "execution", "agent": "workload-execute", "status": "working",
                })

    def test_reuse_requires_original_approval_and_never_accepts_demo_or_unexecuted_sources(self):
        source, _ = self.completed_scenario()
        for change in ({"demo": True}, {"results": []}, {"approved_spec": None}):
            original = {key: source[key] for key in change}
            self.app.store.update(source["id"], **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.app.review(source["inputs"], source_run_id=source["id"])
            self.app.store.update(source["id"], **original)
        Path(source["approved_spec"]["destination"]).write_text("Changed specification")
        with self.assertRaisesRegex(ValueError, "specification changed"):
            self.app.review(source["inputs"], source_run_id=source["id"])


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
    def test_run_history_includes_more_than_200_runs(self):
        run = self.run_record()
        with self.app.store.lock:
            for index in range(201):
                copy = dict(run, id=f"history-{index}")
                self.app.store.db.execute("INSERT INTO runs VALUES (?,?)", (copy["id"], json.dumps(copy)))
            self.app.store.db.commit()
        self.assertEqual(len(self.app.store.runs()), 202)

    def test_analysis_json_is_not_a_duration_csv(self):
        content = json.dumps({"schemaVersion": 1, "kind": "analysis", "metrics": []}, indent=2)
        with self.assertRaisesRegex(ValueError, "report, not a duration CSV"):
            parse_metrics(content)
        run = self.run_record()
        path = self.repo / "analysis.json"
        path.write_text(content)
        with self.assertRaisesRegex(ValueError, "duration CSV"):
            self.app.bridge(run["id"], "artifact", {"path": str(path), "kind": "metrics"})
        self.assertEqual(self.app.store.get(run["id"])["artifacts"], [])
        self.assertEqual(self.app.bridge(run["id"], "artifact", {
            "path": str(path), "kind": "report",
        })["kind"], "report")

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
    def test_completed_analysis_session_shutdown_preserves_workload_status(self):
        for action in ("stop", "disconnect"):
            with self.subTest(action=action):
                run = self.run_record()
                self.app.store.update(run["id"], status="finished")
                session = AgencySession(self.app, run["id"], agent_name="dataanalysis")
                self.assertIsNone(session.analysis_request)
                if action == "stop":
                    session.close()
                else:
                    class Process:
                        stdout = io.StringIO("")
                    session.process = Process()
                    session.read_stdout()
                current = self.app.store.get(run["id"])
                self.assertEqual(current["status"], "finished")
                self.assertEqual(current["attention"], {})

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
        self.finish_stages(run)
        current = self.app.store.get(run["id"])
        for changes, reason in (
            ({"completed_iterations": 5}, "Not all"),
            ({"status": "running"}, "Not all"),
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

    def test_completed_results_are_analysed_despite_blocked_reporting(self):
        run, result = self.executed_result()
        self.app.bridge(run["id"], "stage", {
            "agent": "workload-execute", "stage": "execution", "status": "finished",
        })
        self.app.bridge(run["id"], "stage", {
            "agent": "workload-execute", "stage": "results", "status": "blocked",
            "message": "Reporting is blocked even though results were collected.",
        })
        self.app.agency = "mock-agency"
        with patch("server.AgencySession") as transport:
            session = transport.return_value
            session.closed = False
            session.turn_lock.locked.return_value = False
            analysis = self.app.analyse(run["id"])
            report = self.report(result)
            self.app.bridge(run["id"], "analysis_report", {
                "request_id": analysis["request_id"], "manifest": report["manifest"],
            })
        current = self.app.store.get(run["id"])
        self.assertEqual(current["analysis"]["status"], "pass")
        self.assertEqual(current["stage_status"]["results"], "blocked")
        self.assertEqual(current["attention"]["workload-execute:results"]["status"], "blocked")

    def test_completed_results_do_not_depend_on_execution_stage_reporting(self):
        run, result = self.executed_result()
        self.app.store.update(run["id"], stage_status={"execution": "working"})
        self.assertIsNone(self.app.analysis_eligibility(self.app.store.get(run["id"]), result))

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
            self.assertIn(json.dumps(self.app.python), prompt)
            self.assertIn("--check-dependencies", prompt)
            self.assertIn("Do not install into or modify that environment", prompt)
            self.assertEqual(self.app.store.get(run["id"])["stage_status"]["execution"], "finished")

    def test_all_reported_triggers_are_required_and_validated_as_one_report(self):
        run, first = self.executed_result()
        self.finish_stages(run)
        self.app.agency = "mock-agency"
        self.app.store.update(run["id"], inputs=dict(run["inputs"], execution_mode="run_now",
                                                      iterations=6, runs_per_trigger=2))
        with self.assertRaisesRegex(ValueError, "Expected 2 reported trigger results"):
            self.app.analyse(run["id"])
        root = Path(first["result_dir"])
        for number in range(12):
            directory = root / f"sample_workload_{number:03d}"
            if number >= 6:
                directory.mkdir()
                (directory / "hobl.log").write_text(
                    "Override - global : dashboard_plan_id = 42\n"
                    "Override - global : dashboard_scenario_id = 52\n"
                    "Override - global : iterations = 6\n"
                    "Override - global : tools = perf_utc\n", encoding="utf-8")
                (directory / "run_info.csv").write_text("Scenario,sample_workload\n", encoding="utf-8")
                (directory / ".PASS").touch()
            perf = directory / "perf_utc"
            perf.mkdir()
            (perf / "sample_PerfUtcMetrics.csv").write_text(
                f"Duration,Metric\n{number + 1},launch\n", encoding="utf-8")
        second = self.app.bridge(run["id"], "execution_result", {
            key: value for key, value in (first | {"plan_id": 42, "scenario_id": 52}).items()
            if key not in {"id", "at"}
        })
        results = [first, second]
        with patch("server.AgencySession") as transport:
            session = transport.return_value
            session.closed = False
            session.turn_lock.locked.return_value = False
            analysis = self.app.analyse(run["id"])
            self.assertEqual(analysis["result_ids"], [first["id"], second["id"]])
            self.assertEqual(self.app.analyse(run["id"])["request_id"], analysis["request_id"])
            for _ in range(50):
                if session.prompt.called:
                    break
                time.sleep(0.01)
            self.assertIn("--invocations-json", session.prompt.call_args.args[0])

        identities = [{key: item[key] for key in
                       ("result_dir", "workload", "profile", "plan_id", "scenario_id", "iterations")}
                      for item in results]
        report = load_helper().analyze(root, first["workload"], 41, 51, 12,
                                       profile=first["profile"], invocations=identities)
        self.app.bridge(run["id"], "analysis_report", {
            "request_id": analysis["request_id"], "manifest": report["manifest"],
        })
        displayed = self.app.store.get(run["id"])["analysis"]["report"]
        metric = next(item for item in displayed["metrics"] if item["name"] == "launch")
        self.assertEqual(metric["values"], list(range(1, 13)))
        self.assertEqual(metric["P50"], 6.5)
        self.assertEqual(metric["P70"], 8.7)
        self.assertEqual(metric["P90"], 10.9)
        self.assertEqual(len(displayed["charts"]), 1)
        with self.assertRaisesRegex(ValueError, "trigger identities"):
            read_report(report["manifest"], [first, second | {"plan_id": 43}],
                        lambda p: self.app.safe_file(run["id"], p))

    def test_report_identity_hashes_and_collected_percentiles(self):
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
        metrics = current["analysis"]["report"]["metrics"]
        self.assertEqual(next(m for m in metrics if m["name"] == "Office-Word-Boot v2")["P90"], 5.5)
        self.assertNotIn("Office-Outlook-Boot v2", [m["name"] for m in metrics])
        self.assertEqual(next(m for m in metrics if m["name"] == "Teams FPS")["unit"], "fps")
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
                selected = next(m for m in presented["metrics"] if m["name"] == "Office-Word-Boot v2")
                self.assertEqual(selected["values"], list(range(1, count + 1)))
                self.assertEqual(len(presented["charts"]), 1 if count >= 5 else 0)

    def test_presentation_includes_all_measured_groups_and_preserves_partial_coverage(self):
        helper = load_helper()
        for count in (1, 4, 5, 6):
            with self.subTest(count=count):
                measured = [
                    helper.metric_record(helper.Metric("Power rails", "pm_emi_gpu", "W", [0] * count)),
                    helper.metric_record(helper.Metric("Power calculations", "Total Power", "W", [4] * count)),
                    helper.metric_record(helper.Metric("Performance metrics", "Custom launch [1]", "ms", [12] * count)),
                    helper.metric_record(helper.Metric("Performance metrics", "Custom launch [2]", "ms", [18] + [None] * (count - 1))),
                ]
                missing = helper.metric_record(helper.Metric("Power rails", "missing_rail", "W", [None] * count))
                report = {
                    "metrics": [*measured, missing], "counts": {"requested": count}, "status": "partial",
                    "workloadStatus": "pass", "tools": ["perf_utc", "power_light"], "issues": ["Partial coverage"],
                }
                presented = present_report(report)
                self.assertEqual(presented["metrics"], measured)
                self.assertEqual(presented["issues"], ["Partial coverage"])
                self.assertEqual([m["name"] for m in presented["charts"]],
                                 [m["name"] for m in measured] if count >= 5 else [])
                if count >= 5:
                    self.assertEqual(presented["charts"][0]["curve"][50], [50, 0])
                    self.assertEqual(len(presented["charts"][-1]["observations"]), 1)

    def test_saved_report_refresh_restores_all_metrics_and_repairs_manifest_kind(self):
        run, result = self.executed_result()
        report = self.report(result)
        artifacts = [self.app.bridge(run["id"], "artifact", {"path": report[key], "kind": "report"})
                     for key in ("excel", "powerpoint", "manifest")]
        legacy = {"majorMetrics": [{"label": "Office-Outlook-Boot v2", "available": False}], "charts": []}
        self.app.store.update(run["id"], analysis={
            "request_id": "saved", "result_id": result["id"], "status": "pass",
            "message": "Previously validated", "report": legacy, "artifacts": artifacts,
        }, artifacts=[dict(a, kind="metrics") if a["path"] == report["manifest"] else a for a in artifacts])
        with patch("server.AgencySession") as transport:
            self.app.refresh_saved_analysis(run["id"])
            transport.assert_not_called()
        restored = self.app.store.get(run["id"])
        self.assertEqual(restored["analysis"]["report"]["metrics"], report["metrics"])
        self.assertTrue(all(a["kind"] == "report" for a in restored["artifacts"]))
        self.assertEqual(restored["analysis"]["status"], "pass")
        with patch("server.read_report") as read:
            self.app.refresh_saved_analysis(run["id"])
            read.assert_not_called()
        self.app.store.update(run["id"], analysis=dict(restored["analysis"], report=legacy))
        Path(report["excel"]).write_bytes(b"Tampered report")
        self.app.refresh_saved_analysis(run["id"])
        failed = self.app.store.get(run["id"])["analysis"]
        self.assertEqual(failed["status"], "blocked")
        self.assertIsNone(failed["report"])
        self.assertIn("hash mismatch", failed["message"])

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


class ProgressTests(Fixture):
    def observation(self, **overrides):
        return {
            "profile": "explicit_dut", "scenario": "sample_workload", "plan_id": 41,
            "scenario_id": 51, "status": "running", "cycle": "1/2",
            "source": "Canonical monitor and per-iteration hobl.log",
            "iteration_statuses": [{"iteration": 1, "status": "pass"}, {"iteration": 2, "status": "running"}],
        } | overrides

    def test_iteration_history_merges_per_invocation_and_survives_reload(self):
        run = self.run_record(execution_mode="run_now", iterations=3)
        self.app.bridge(run["id"], "stage", {
            "agent": "workload-execute", "stage": "results", "status": "blocked",
            "message": "Report callback failed while execution continues.",
        })
        self.app.bridge(run["id"], "device", self.observation())
        self.app.bridge(run["id"], "device", self.observation(iteration_statuses=[
            {"iteration": 2, "status": "pass"}, {"iteration": 3, "status": "running"},
        ]))
        current = self.app.store.get(run["id"])
        observed = current["execution_progress"][0]
        self.assertEqual([(i["iteration"], i["status"]) for i in observed["iteration_statuses"]],
                         [(1, "pass"), (2, "pass"), (3, "running")])
        self.assertTrue(all(i["source"] for i in observed["iteration_statuses"]))
        self.assertEqual(current["results"], [])
        self.assertTrue(current["attention"])
        self.app.bridge(run["id"], "device", self.observation(
            plan_id=42, scenario_id=52, cycle="2/2",
            iteration_statuses=[{"iteration": 1, "status": "running"}],
        ))
        restored = Store(self.app.data / "factory.sqlite3")
        self.addCleanup(restored.close)
        self.assertEqual(len(restored.get(run["id"])["execution_progress"]), 2)
        self.assertEqual(self.app.sessions, {})
        folder = self.repo / "completed"
        folder.mkdir()
        self.app.bridge(run["id"], "execution_result", {
            "workload": "sample_workload", "profile": "explicit_dut", "plan_id": 41,
            "scenario_id": 51, "iterations": 3, "completed_iterations": 3,
            "status": "pass", "tools": ["perf_utc"], "result_dir": str(folder), "source": "Final canonical report",
        })
        self.assertEqual(self.app.store.get(run["id"])["execution_progress"][0]["status"], "pass")
        with self.assertRaisesRegex(ValueError, "terminal execution result"):
            self.app.bridge(run["id"], "device", self.observation())

    def test_progress_does_not_confuse_cycles_with_core_iterations_or_overwrite_terminal_states(self):
        run = self.run_record(execution_mode="run_now", iterations=1, runs_per_trigger=10)
        observation = self.observation(iteration_statuses=[{"iteration": 1, "status": "running"}])
        for changes in (
            {"profile": "other"}, {"scenario": "other"}, {"plan_id": True}, {"scenario_id": None},
            {"iteration_statuses": [{"iteration": 2, "status": "running"}]},
            {"iteration_statuses": [{"iteration": True, "status": "running"}]},
            {"iteration_statuses": [{"iteration": 1, "status": "invented"}]},
            {"iteration_statuses": [{"iteration": 1, "status": {}}]},
            {"iteration_statuses": [{"iteration": 1, "status": "pass"}, {"iteration": 1, "status": "running"}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.app.bridge(run["id"], "device", observation | changes)
        self.assertEqual(self.app.store.get(run["id"])["execution_progress"], [])
        self.app.bridge(run["id"], "device", observation | {
            "status": "pass", "iteration_statuses": [{"iteration": 1, "status": "pass"}],
        })
        with self.assertRaisesRegex(ValueError, "terminal iteration"):
            self.app.bridge(run["id"], "device", observation)
        self.assertEqual(self.app.store.get(run["id"])["execution_progress"][0]["iteration_statuses"][0]["status"], "pass")
        legacy = self.observation(status="pass", iterations="1/1 completed", cycle="1/10")
        del legacy["iteration_statuses"]
        del legacy["scenario_id"]
        self.app.bridge(run["id"], "device", legacy)
        self.assertEqual(self.app.store.get(run["id"])["device"]["cycle"], "1/10")


class RecoveryTests(Fixture):
    def completed_run(self):
        run = self.run_record(execution_mode="run_now")
        self.app.store.update(run["id"], status="disconnected")
        self.app.bridge(run["id"], "stage", {
            "agent": "workload-execute", "stage": "execution", "status": "finished",
        })
        self.app.bridge(run["id"], "stage", {
            "agent": "workload-execute", "stage": "results", "status": "blocked",
            "message": "Existing result folder requires approval.",
        })
        folder = self.root / "external-results"
        folder.mkdir(exist_ok=True)
        result = {
            "workload": "sample_workload", "profile": "explicit_dut", "plan_id": 41,
            "scenario_id": 51, "iterations": 1, "completed_iterations": 1,
            "status": "pass", "tools": ["power_light"], "result_dir": str(folder),
            "source": "Saved canonical report and verified iteration log",
        }
        return run, result

    def test_explicit_folder_approval_then_reporting_only_publication(self):
        run, result = self.completed_run()
        with self.assertRaisesRegex(ValueError, "outside approved"):
            self.app.publish_completed_result(run["id"], result, True)
        with patch("server.AgencySession") as transport:
            for _ in range(2):
                self.app.approve_result_root(run["id"], result["result_dir"], True)
                self.app.publish_completed_result(run["id"], result, True)
            transport.assert_not_called()
        current = self.app.store.get(run["id"])
        self.assertEqual(current["inputs"]["artifact_roots"], [result["result_dir"]])
        self.assertEqual(len(current["results"]), 1)
        self.assertEqual(current["results"][0]["plan_id"], 41)
        self.assertEqual(current["stage_status"]["results"], "finished")
        self.assertEqual(current["attention"], {})
        self.assertEqual(current["status"], "disconnected")
        self.assertEqual(self.app.sessions, {})
        restored = Store(self.app.data / "factory.sqlite3")
        self.addCleanup(restored.close)
        self.assertEqual(restored.get(run["id"])["results"], current["results"])
        self.assertEqual(restored.get(run["id"])["inputs"], current["inputs"])

    def test_approval_and_publication_reject_invalid_scope_and_unfinished_runs(self):
        run, result = self.completed_run()
        for directory in (str(Path(self.root.anchor)), str(Path.home()), str(self.root / "missing"),
                          "relative-results", "", None):
            with self.subTest(directory=directory), self.assertRaises(ValueError):
                self.app.approve_result_root(run["id"], directory, True)
        for confirmed in (False, None, "true", 1):
            with self.subTest(confirmed=confirmed), self.assertRaises(ValueError):
                self.app.approve_result_root(run["id"], result["result_dir"], confirmed)
            with self.subTest(confirmed=confirmed), self.assertRaises(ValueError):
                self.app.publish_completed_result(run["id"], result, confirmed)
        self.app.approve_result_root(run["id"], result["result_dir"], True)
        for changes in ({"workload": "other"}, {"profile": "other"}, {"iterations": 2},
                        {"completed_iterations": 0}, {"plan_id": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.app.publish_completed_result(run["id"], result | changes, True)
        self.assertEqual(self.app.store.get(run["id"])["results"], [])
        self.app.publish_completed_result(run["id"], result, True)
        with self.assertRaisesRegex(ValueError, "another plan"):
            self.app.publish_completed_result(run["id"], result | {"plan_id": 42}, True)
        for changes in ({"demo": True}, {"inputs": self.inputs | {"execution_mode": "prepare"}},
                        {"stage_status": {"execution": "working"}}, {"status": "working"}):
            saved = self.app.store.get(run["id"])
            self.app.store.update(run["id"], **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.app.approve_result_root(run["id"], result["result_dir"], True)
            self.app.store.update(run["id"], **saved)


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

    def test_metrics_endpoint_rejects_reports_instead_of_emitting_csv_row_errors(self):
        self.auth()
        content = json.dumps({"schemaVersion": 1, "kind": "analysis", "metrics": []}, indent=2)
        for name in ("analysis.json", "misnamed.csv"):
            status, response = self.request("/api/metrics", {"content": content, "name": name})
            self.assertEqual(status, 400)
            self.assertIn("CSV", response["error"])
            self.assertNotIn("warnings", response)
        run = self.run_record()
        path = self.repo / "analysis.json"
        path.write_text(content)
        self.app.store.update(run["id"], artifacts=[{
            "id": "legacy-json", "path": str(path), "kind": "metrics",
        }])
        status, response = self.request("/api/metrics", {"run_id": run["id"], "artifact_id": "legacy-json"})
        self.assertEqual(status, 400)
        self.assertIn("report, not a duration CSV", response["error"])

    def test_analysis_endpoint_accepts_only_registered_run_selection_and_binary_download(self):
        self.auth()
        with patch.object(self.app, "analyse", return_value={"status": "working"}) as analyse:
            self.assertEqual(self.request("/api/analyse", {"run_id": "selected"})[0], 200)
            analyse.assert_called_once_with("selected", None)
            analyse.reset_mock()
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

    def test_scenario_reuse_endpoints_require_authentication_and_exact_selection(self):
        self.assertEqual(self.request("/api/scenarios")[0], 401)
        self.assertEqual(self.request("/api/reuse-review", {
            "source_run_id": "selected", "inputs": self.inputs,
        })[0], 401)
        self.auth()
        self.assertEqual(self.request("/api/scenarios"), (200, []))
        with patch.object(self.app, "review", return_value={"review_id": "reviewed"}) as review:
            for body in (
                {"source_run_id": None, "inputs": self.inputs},
                {"source_run_id": "selected", "inputs": self.inputs, "workload": "other"},
                {"inputs": self.inputs},
            ):
                self.assertEqual(self.request("/api/reuse-review", body)[0], 400)
            review.assert_not_called()
            self.assertEqual(self.request("/api/reuse-review", {
                "source_run_id": "selected", "inputs": self.inputs,
            })[0], 200)
            review.assert_called_once_with(self.inputs, source_run_id="selected")

    def test_recovery_endpoints_require_authentication_and_exact_reviewed_inputs(self):
        data = {"run_id": "selected", "directory": str(self.root), "confirmed": True}
        self.assertEqual(self.request("/api/result-root", data)[0], 401)
        self.auth()
        with patch.object(self.app, "approve_result_root", return_value={"path": str(self.root)}) as approve:
            self.assertEqual(self.request("/api/result-root", data)[0], 200)
            approve.assert_called_once_with("selected", str(self.root), True)
            self.assertEqual(self.request("/api/result-root", data | {"extra": "not allowed"})[0], 400)
            self.assertEqual(self.request("/api/result-root", data, {"Origin": "http://example.test"})[0], 403)
            self.assertEqual(approve.call_count, 1)
        with patch.object(self.app, "publish_completed_result", return_value={"id": "result"}) as publish:
            self.assertEqual(self.request("/api/recover-result", {
                "run_id": "selected", "result": {"plan_id": 41}, "confirmed": True,
            })[0], 200)
            publish.assert_called_once_with("selected", {"plan_id": 41}, True)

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
