"""Local factory state, input contracts, and artifact validation."""

import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

AGENTS = ("workload-orchestrator", "specgen", "workloadgen", "workload-execute", "dataanalysis")
STAGES = ("inputs", "specification", "generation", "execution", "results")
HEADER = [
    "sequence", "scenario", "actions", "inter-action_delay_seconds",
    "expected_result", "enabled", "notes",
]
TERMINAL = {"finished", "failed", "interrupted", "disconnected"}
MAX_FILE = 8 * 1024 * 1024
MAX_ATTENTION_MESSAGE = 4000
csv.field_size_limit(MAX_FILE)


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def within(path, root):
    return path == root or root in path.parents


def clean(value):
    """Redact structured credentials without altering saved spec payloads."""
    if isinstance(value, dict):
        return {
            k: "[redacted]" if re.search(
                r"password|secret|access.?token|api.?key|authorization|cookie",
                k, re.I,
            ) else clean(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def factory_agent(agents, agent):
    if not isinstance(agent, str) or not agent:
        return None
    if agent in AGENTS:
        return agent
    name = agents.get(agent, {}).get("name")
    if name in AGENTS:
        return name
    return next((name for name in AGENTS
                 if agents.get(name, {}).get("runtime_agent_id") == agent), None)


def apply_attention(issues, kind, data, agent, stage, at, run_id):
    if not isinstance(data, dict):
        return
    if kind == "stage":
        agent, stage = data.get("agent") or agent, data.get("stage")
        if agent not in AGENTS or stage not in STAGES:
            return
        key, status = f"{agent}:{stage}", data.get("status")
        if status in {"working", "finished"}:
            issues.pop(key, None)
            return
        if status not in {"blocked", "failed"}:
            return
    elif kind == "runtime.error":
        key, status, agent = "session", "failed", "workload-orchestrator"
    else:
        return
    message = data.get("message")
    if not isinstance(message, str) or not message.strip():
        message = (f"The agent reported {status} without providing a reason."
                   if kind == "stage" else "The Agency session reported an error without a reason.")
    previous = issues.get(key, {})
    issues[key] = {
        "id": f"{run_id}:{key}", "agent": agent, "stage": stage,
        "status": status, "message": message[:MAX_ATTENTION_MESSAGE],
        "truncated": len(message) > MAX_ATTENTION_MESSAGE,
        "source": kind, "created": previous.get("created", at), "at": at,
    }


def validate_artifact_root(root):
    if not isinstance(root, str) or not root.strip():
        raise ValueError("Artifact roots must contain directory paths")
    path = Path(root).resolve()
    if not path.is_dir() or path == Path(path.anchor) or path == Path.home().resolve():
        raise ValueError("Artifact roots must be specific existing directories, not drive/home roots")
    return path


def validate_inputs(data, repo, check_profile=True, allow_existing=False):
    if not isinstance(data, dict):
        raise ValueError("Inputs must be an object")
    allowed = {
        "workload_name", "workload_definition", "scenario_author", "platform",
        "profile", "execution_mode", "run_type", "iterations", "runs_per_trigger",
        "email_enabled", "email_to", "frequency", "time", "day_of_week",
        "day_of_month", "tools", "parameter_overrides", "testplan_name",
        "testplan_template", "config_path", "task_name", "profiles_dir",
        "hoblweb_base_url", "model", "permission_mode", "artifact_roots",
    }
    unknown = set(data) - allowed
    if unknown:
        raise ValueError("Unknown input fields: " + ", ".join(sorted(unknown)))
    result = dict(data)
    for field in allowed - {"iterations", "runs_per_trigger", "day_of_month", "email_enabled",
                            "parameter_overrides", "artifact_roots"}:
        if field in result and not isinstance(result[field], str):
            raise ValueError(f"{field} must be text")
    for field in ("workload_name", "workload_definition", "scenario_author", "profile"):
        if not isinstance(result.get(field), str) or not result[field].strip():
            raise ValueError(f"{field} is required")
    name = result["workload_name"]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or name in {
        "default_params", "__init__",
    } or "macos" in name or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", name):
        raise ValueError("Choose a lowercase workload identifier, not a reserved name")
    if not allow_existing and any((repo / "scenarios").rglob(name + ".py")):
        raise ValueError("That scenario name already exists; choose an unused name")
    if not allow_existing and (repo / "utilities/open_source/scenario_automation/specs" / (name + ".csv")).exists():
        raise ValueError("That spec already exists; choose an unused name")
    if result.get("platform") != "Windows":
        raise ValueError("The end-to-end factory currently supports Windows only")
    profile = result["profile"]
    if any(c in profile for c in "/\\:\r\n") or profile in {".", ".."} or profile.lower().endswith(".ini"):
        raise ValueError("Profile must be an existing basename without .ini")
    profiles_dir = result.get("profiles_dir", "")
    if check_profile:
        if not profiles_dir or not Path(profiles_dir).is_dir():
            raise ValueError("Select the verified profile directory")
        if not (Path(profiles_dir) / (profile + ".ini")).is_file():
            raise ValueError("The selected DUT profile does not exist")
    if result.get("execution_mode") not in {"prepare", "run_now", "schedule", "both"}:
        raise ValueError("Select an execution mode")
    if result.get("run_type") not in {"Perf", "Power"}:
        raise ValueError("Select Perf or Power")
    for key in ("iterations", "runs_per_trigger"):
        n = result.setdefault(key, 1)
        if type(n) is not int or n < 1:
            raise ValueError(f"{key} must be a positive integer")
    if type(result.setdefault("email_enabled", False)) is not bool:
        raise ValueError("email_enabled must be true or false")
    if result["email_enabled"] and not re.fullmatch(
        r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+(?:[;,]\s*[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+)*",
        result.get("email_to", ""),
    ):
        raise ValueError("Enter email recipient addresses separated by semicolons or commas")
    if not result["email_enabled"]:
        result.pop("email_to", None)
    schedule = ("frequency", "time", "day_of_week", "day_of_month")
    if result["execution_mode"] in {"schedule", "both"}:
        frequency = result.get("frequency")
        if frequency not in {"Daily", "Weekly", "Monthly"}:
            raise ValueError("Select a scheduling frequency")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", result.get("time", "")):
            raise ValueError("Schedule time must be HH:mm in the scheduling host's local timezone")
        if frequency == "Weekly" and result.get("day_of_week") not in {
            "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
        }:
            raise ValueError("Select a weekday")
        if frequency == "Monthly":
            day = result.get("day_of_month")
            if type(day) is not int or not 1 <= day <= 28:
                raise ValueError("Monthly day must be 1-28")
        if frequency != "Weekly":
            result.pop("day_of_week", None)
        if frequency != "Monthly":
            result.pop("day_of_month", None)
    else:
        for key in schedule:
            result.pop(key, None)
    if result.setdefault("permission_mode", "allow-all") not in {"allow-all", "manual"}:
        raise ValueError("Unsupported permission mode")
    if not isinstance(result.setdefault("parameter_overrides", []), list):
        raise ValueError("Parameter overrides must be a list of section:key=value entries")
    for override in result["parameter_overrides"]:
        if not isinstance(override, str) or not re.match(r"^[^:=\s]+:[^=\s]+=", override):
            raise ValueError("Overrides must use section:key=value")
        if re.search(r"password|secret|token|credential", override.split("=", 1)[0], re.I):
            raise ValueError("Keep credentials in existing approved configuration, not the dashboard")
    if not isinstance(result.setdefault("artifact_roots", []), list):
        raise ValueError("Artifact roots must be a list of existing directories")
    for root in result["artifact_roots"]:
        validate_artifact_root(root)
    return result


def parse_spec(content):
    rows = list(csv.reader(io.StringIO(content, newline=""), strict=True))
    if not rows or rows[0] != HEADER or len(rows) < 2:
        raise ValueError("Spec must use the exact seven-column header and contain actions")
    intent = ""
    for index, row in enumerate(rows[1:], 1):
        if len(row) != 7 or row[0] != str(index):
            raise ValueError("Spec records need seven fields and consecutive sequences from 1")
        intent = row[1] or intent
        if not intent or not row[2]:
            raise ValueError("Every record needs an action and an inherited scenario intent")
        if not re.fullmatch(r"\d+", row[3]):
            raise ValueError("Action delays must be nonnegative whole-second numerals")
        if row[5].lower() not in {"true", "false"}:
            raise ValueError("Generated enabled values must be True or False")
    if not any(row[5].lower() == "true" for row in rows[1:]):
        raise ValueError("At least one action must be enabled")
    return rows


def parse_metrics(content):
    if content.lstrip().startswith(("{", "[")):
        try:
            document = json.loads(content)
        except json.JSONDecodeError:
            document = None
        if isinstance(document, dict) and document.get("kind") in {"analysis", "comparison", "dependencies"}:
            raise ValueError("Analysis JSON is a report, not a duration CSV. Use the validated Results Analysis report.")
    metrics, warnings, counts = [], [], {}
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error:
            warnings.append(f"Line {reader.line_num}: malformed or incomplete CSV")
            break
        i = reader.line_num
        try:
            if len(row) != 2 or not row[0].strip():
                raise ValueError()
            duration = float(row[1])
            if not math.isfinite(duration) or duration < 0:
                raise ValueError()
        except ValueError:
            warnings.append(f"Row {i}: expected a metric and finite nonnegative duration in ms")
            continue
        name = row[0]
        counts[name] = counts.get(name, 0) + 1
        metrics.append({"metric": name, "occurrence": counts[name], "duration": duration, "row": i})
    return {"metrics": metrics, "warnings": warnings, "unit": "ms"}


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, doc TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                at TEXT NOT NULL, kind TEXT NOT NULL, agent TEXT, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS event_run ON events(run_id, seq);
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL, doc TEXT NOT NULL);
        """)
        self.db.commit()

    def create(self, inputs, demo=False):
        run = {
            "id": str(uuid.uuid4()), "created": now(), "updated": now(),
            "inputs": inputs, "demo": demo, "status": "starting", "stage": "inputs",
            "agents": {}, "artifacts": [], "device": {}, "usage": None,
            "session_id": None, "approved_spec": None,
            "attention": {},
            "stage_status": {}, "results": [], "execution_progress": [], "analysis": None,
        }
        with self.lock:
            self.db.execute("INSERT INTO runs VALUES (?,?)", (run["id"], json.dumps(run)))
            self.db.commit()
        self.event(run["id"], "inputs.confirmed", inputs)
        return run

    def get(self, run_id):
        with self.lock:
            row = self.db.execute("SELECT doc FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("Run not found")
            return self.decode_run(row[0])

    def decode_run(self, doc):
        run = json.loads(doc)
        if "stage_status" not in run:
            run["stage_status"] = {}
            for row in self.db.execute(
                "SELECT data FROM events WHERE run_id=? AND kind='stage' ORDER BY seq", (run["id"],),
            ):
                data = json.loads(row[0])
                if data.get("stage") in STAGES:
                    run["stage_status"][data["stage"]] = data.get("status")
        run.setdefault("results", [])
        run.setdefault("execution_progress", [])
        run.setdefault("analysis", None)
        if "attention" not in run:
            run["attention"] = {}
            stage = "inputs"
            for row in self.db.execute(
                "SELECT kind,data,agent,at FROM events WHERE run_id=? "
                "AND kind IN ('stage','runtime.error') ORDER BY seq", (run["id"],),
            ):
                data = json.loads(row["data"])
                if row["kind"] == "stage" and data.get("stage") in STAGES:
                    stage = data["stage"]
                apply_attention(run["attention"], row["kind"], data, row["agent"],
                                stage, row["at"], run["id"])
        return run

    def update(self, run_id, **changes):
        with self.lock:
            run = self.get(run_id)
            run.update(changes, updated=now())
            self.db.execute("UPDATE runs SET doc=? WHERE id=?", (json.dumps(run), run_id))
            self.db.commit()
        return run

    def runs(self):
        with self.lock:
            return [self.decode_run(r[0]) for r in self.db.execute(
                "SELECT doc FROM runs ORDER BY rowid DESC"
            )]

    def event(self, run_id, kind, data, agent=None):
        with self.lock:
            at, payload = now(), clean(data)
            run = self.get(run_id) if kind in {"stage", "runtime.error"} else None
            cursor = self.db.execute(
                "INSERT INTO events(run_id,at,kind,agent,data) VALUES (?,?,?,?,?)",
                (run_id, at, kind, agent, json.dumps(payload)),
            )
            sequence = cursor.lastrowid
            if run is not None:
                if kind == "stage" and payload.get("stage") in STAGES:
                    run["stage_status"][payload["stage"]] = payload.get("status")
                apply_attention(run["attention"], kind, payload, agent,
                                run["stage"], at, run_id)
                self.db.execute("UPDATE runs SET doc=? WHERE id=?", (json.dumps(run), run_id))
            self.db.commit()
            return sequence

    def events(self, run_id, after=0):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 200",
                (run_id, after),
            ).fetchall()
        return [dict(row) | {"data": json.loads(row["data"])} for row in rows]

    def request(self, run_id, kind, data):
        request = {"id": str(uuid.uuid4()), "run_id": run_id, "kind": kind,
                   "created": now(), "status": "pending", "data": data, "result": None,
                   "origin": data.get("agentId") or ("factory-ui bridge" if kind == "spec" else "workload-orchestrator")}
        with self.lock:
            if kind == "spec":
                for old in self.requests(run_id):
                    if old["kind"] == "spec" and old["status"] == "pending":
                        self.answer(old["id"], {"action": "cancel", "reason": "Superseded"})
                self.update(run_id, approved_spec=None)
            self.db.execute("INSERT INTO requests VALUES (?,?,?,?,?)", (
                request["id"], run_id, kind, "pending", json.dumps(request),
            ))
            self.db.commit()
        self.update(run_id, status="awaiting_approval" if kind == "spec" else "needs_input")
        self.event(run_id, "request.created", {"id": request["id"], "kind": kind})
        return request

    def requests(self, run_id):
        with self.lock:
            rows = self.db.execute("SELECT doc FROM requests WHERE run_id=? ORDER BY rowid", (run_id,))
            return [json.loads(row[0]) for row in rows]

    def get_request(self, request_id):
        with self.lock:
            row = self.db.execute("SELECT doc FROM requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise ValueError("Request not found")
        return json.loads(row[0])

    def answer(self, request_id, result):
        with self.lock:
            request = self.get_request(request_id)
            if request["status"] != "pending":
                raise ValueError("This question is no longer pending")
            request.update(status="answered", result=result)
            self.db.execute("UPDATE requests SET status=?,doc=? WHERE id=?", (
                request["status"], json.dumps(request), request_id,
            ))
            self.db.commit()
        self.event(request["run_id"], "request.answered", {"id": request_id, "result": result})
        return request

    def expire(self, run_id, reason):
        with self.lock:
            for request in self.requests(run_id):
                if request["status"] == "pending":
                    self.answer(request["id"], {"action": "cancel", "reason": reason})

    def close(self):
        self.db.close()
