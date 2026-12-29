"""Managed, interactive Agency ACP transport. No terminal scraping."""

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from core import factory_agent


def runtime_agent(params, update=None, default="workload-orchestrator"):
    for source in (params, update or {}):
        agent = source.get("agentId") or source.get("_meta", {}).get("github.com/copilot", {}).get("agentId")
        if isinstance(agent, str) and agent:
            return agent
    return default


class AgencySession:
    def __init__(self, app, run_id, agent_name="workload-orchestrator"):
        self.app, self.run_id = app, run_id
        self.agent_name = agent_name
        self.analysis_request = None
        self.process = None
        self.session_id = None
        self.pending = {}
        self.write_lock = threading.Lock()
        self.turn_lock = threading.Lock()
        self.close_lock = threading.Lock()
        self.rpc_id = 0
        self.closed = False
        self.stopping = False
        self.steering = False
        self.journal_path = None
        self.journal_offset = 0
        self.journal_discarding = False
        self.journal_stop = threading.Event()
        self.journal_thread = None

    def send(self, message):
        with self.write_lock:
            if self.closed or self.process is None or self.process.poll() is not None:
                raise ValueError("Agency is not connected")
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.process.stdin.flush()

    def call(self, method, params, timeout=90):
        with self.write_lock:
            self.rpc_id += 1
            rpc_id = self.rpc_id
            entry = {"event": threading.Event(), "response": None}
            self.pending[rpc_id] = entry
        try:
            self.send({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            if not entry["event"].wait(timeout):
                raise ValueError(f"{method} timed out; do not retry an uncertain operation")
            response = entry["response"]
            if "error" in response:
                raise ValueError(str(response["error"].get("message", response["error"])))
            return response.get("result", {})
        finally:
            self.pending.pop(rpc_id, None)

    def connect(self):
        app = self.app
        run = app.store.get(self.run_id)
        directory = app.data / self.run_id
        directory.mkdir(parents=True, exist_ok=True)
        launch_id = str(uuid.uuid4())
        home = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
        self.journal_path = home / "session-state" / launch_id / "events.jsonl"
        command = [
            app.agency, "copilot", "--acp", "--agent", self.agent_name, "--source", "repo",
            "--session-id", launch_id,
        ]
        if run["inputs"]["permission_mode"] == "allow-all":
            command.append("--allow-all")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = subprocess.Popen(
            command, cwd=app.repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=flags,
        )
        threading.Thread(target=self.read_stdout, daemon=True).start()
        threading.Thread(target=self.read_stderr, daemon=True).start()
        init = self.call("initialize", {
            "protocolVersion": 1,
            "clientInfo": {"name": "hobl-factory-ui", "version": "0.1.0"},
            "clientCapabilities": {
                "elicitation": {"form": {}},
                "_meta": {"github.com/copilot": {
                    "interactive": True,
                    "events": ["assistant.turn_start", "assistant.idle", "session.idle"],
                }},
            },
        })
        self.steering = init.get("_meta", {}).get("steering", {}).get("supported", False)
        # A local, per-run MCP bridge supplies explicit draft/approval/artifact events.
        mcp = {
            "name": "factory-ui", "command": app.python,
            "args": [str(app.home / "bridge.py")],
            "env": [
                {"name": "HOBL_FACTORY_URL", "value": app.url},
                {"name": "HOBL_FACTORY_TOKEN", "value": app.bridge_tokens[self.run_id]},
                {"name": "HOBL_FACTORY_RUN", "value": self.run_id},
            ],
        }
        result = self.call("session/new", {"cwd": str(app.repo), "mcpServers": [mcp]})
        self.session_id = result["sessionId"]
        options = result.get("configOptions", [])
        policy = next((o for o in options if o.get("id") == "allow_all"), {})
        expected_policy = "on" if run["inputs"]["permission_mode"] == "allow-all" else "off"
        if policy and policy.get("currentValue") != expected_policy:
            configured = self.call("session/set_config_option", {
                "sessionId": self.session_id, "configId": "allow_all", "value": expected_policy,
            })
            options = configured.get("configOptions", options)
        model = run["inputs"].get("model")
        if model:
            setting = next((o for o in options if o.get("id") == "model"), {})
            if model not in {o["value"] for o in setting.get("options", [])}:
                raise ValueError("Selected model is not available in this Agency session")
            configured = self.call("session/set_config_option", {
                "sessionId": self.session_id, "configId": "model", "value": model,
            })
            options = configured.get("configOptions", options)
        app.store.update(self.run_id, session_id=self.session_id)
        if not self.analysis_request:
            app.store.update(self.run_id, status="working")
        app.store.event(self.run_id, "runtime.ready", {
            "agentInfo": init.get("agentInfo"), "configOptions": options,
            "agentCapabilities": init.get("agentCapabilities"),
            "cwd": str(app.repo), "requested_permission": run["inputs"]["permission_mode"],
        }, self.agent_name)
        self.options(options, self.agent_name)
        self.journal_thread = threading.Thread(target=self.watch_journal, daemon=True)
        self.journal_thread.start()

    def watch_journal(self):
        while not self.closed:
            self.read_journal()
            if self.journal_stop.wait(1):
                break
        self.read_journal()

    def read_journal(self):
        if self.journal_path is None:
            return
        try:
            with self.journal_path.open("rb") as stream:
                stream.seek(self.journal_offset)
                for _ in range(2000):
                    line = stream.readline(16 * 1024 * 1024 + 1)
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        if len(line) > 16 * 1024 * 1024:
                            self.journal_discarding = True
                            self.journal_offset = stream.tell()
                            continue
                        break
                    self.journal_offset = stream.tell()
                    if self.journal_discarding:
                        self.journal_discarding = False
                        continue
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if isinstance(event, dict):
                        self.subagent_event(event)
        except OSError:
            # The journal can appear after ACP connects or be unavailable on this runtime.
            pass

    def subagent_event(self, event):
        kind = event.get("type")
        if kind not in {"subagent.started", "subagent.configured", "subagent.completed"}:
            return
        agent, data = event.get("agentId"), event.get("data")
        if not isinstance(agent, str) or not agent or not isinstance(data, dict):
            return
        name, model = data.get("agentName"), data.get("model")
        values = {}
        if isinstance(name, str) and name:
            values["name"] = name
        if isinstance(model, str) and model:
            values.update(model=model, model_source="Runtime session journal")
        if kind != "subagent.configured":
            values["status"] = "finished" if kind == "subagent.completed" else "working"
        with self.app.lock:
            self.app.agent_update(self.run_id, agent, **values)
            agents = self.app.store.get(self.run_id)["agents"]
            current = agents[agent]
            name = current.get("name")
            if name and name != agent:
                named = agents.get(name, {})
                if kind == "subagent.started" or named.get("runtime_agent_id") in {None, agent}:
                    self.app.agent_update(
                        self.run_id, name, runtime_agent_id=agent,
                        model=current.get("model"), model_source=current.get("model_source"),
                    )
        self.app.store.event(self.run_id, "runtime.subagent", {"type": kind, **values}, agent)

    def options(self, options, agent="workload-orchestrator"):
        values = {o["id"]: o.get("currentValue") for o in options if "id" in o}
        self.app.store.event(self.run_id, "runtime.configuration", values, agent)
        if values.get("model"):
            self.app.agent_update(self.run_id, agent, model=values["model"])
        if "allow_all" in values:
            self.app.agent_update(self.run_id, agent, allow_all=values["allow_all"])

    def read_stdout(self):
        try:
            for line in self.process.stdout:
                if len(line) > 16 * 1024 * 1024:
                    self.app.store.event(self.run_id, "log", {"message": "Oversized runtime event omitted"})
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    self.app.store.event(self.run_id, "log", {"source": "agency", "message": line[:16000]})
                    continue
                if "method" in obj:
                    if "id" in obj:
                        threading.Thread(target=self.incoming, args=(obj,), daemon=True).start()
                    else:
                        self.notification(obj)
                elif (entry := self.pending.get(obj.get("id"))) is not None:
                    entry["response"] = obj
                    entry["event"].set()
        except (OSError, ValueError) as error:
            if not self.closed:
                self.app.store.event(self.run_id, "analysis.error" if self.analysis_request or self.agent_name == "dataanalysis" else "runtime.error",
                                     {"message": str(error)})
        finally:
            for entry in list(self.pending.values()):
                entry["response"] = {"error": {"message": "Agency connection closed"}}
                entry["event"].set()
            self.app.store.expire(self.run_id, "Agency connection closed")
            if not self.closed:
                self.closed = True
                self.journal_stop.set()
                if self.analysis_request:
                    self.app.analysis_failed(self.run_id, self.analysis_request, "Agency connection closed during analysis.")
                elif self.agent_name != "dataanalysis":
                    self.app.store.update(self.run_id, status="disconnected")

    def read_stderr(self):
        for line in self.process.stderr:
            self.app.store.event(self.run_id, "log", {"source": "agency.stderr", "message": line[:16000]})

    def notification(self, obj):
        params = obj.get("params", {})
        if obj["method"] == "session/update":
            update = params.get("update", {})
            kind = update.get("sessionUpdate", "update")
            if kind == "agent_thought_chunk":
                return
            agent = runtime_agent(params, update, self.agent_name)
            self.app.store.event(self.run_id, "acp." + kind, update, agent)
            if kind == "config_option_update":
                self.options(update.get("configOptions", []), agent)
            if kind == "usage_update":
                with self.app.lock:
                    usage = self.app.store.get(self.run_id)["usage"] or {"source": "ACP usage_update", "agents": {}}
                    usage["agents"][agent] = update
                    self.app.store.update(self.run_id, usage=usage)
            if kind == "agent_message_chunk":
                self.app.agent_update(self.run_id, agent, status="working")
        elif obj["method"] == "github.com/copilot/sessionEvent":
            agent = runtime_agent(params, default=self.agent_name)
            kind = params.get("type", "event")
            self.app.store.event(self.run_id, kind, params.get("data", {}), agent)
            status = "working" if kind == "assistant.turn_start" else "idle"
            self.app.agent_update(self.run_id, agent, status=status)
        else:
            self.app.store.event(self.run_id, "acp.notification", obj)

    def incoming(self, obj):
        try:
            method, params = obj["method"], obj.get("params", {})
            params = dict(params, agentId=runtime_agent(params, default=self.agent_name))
            name = factory_agent(self.app.store.get(self.run_id)["agents"], params["agentId"])
            if name:
                params["factoryAgent"] = name
            if method == "elicitation/create":
                request = self.app.store.request(self.run_id, "form", params)
                result = self.app.wait_answer(request["id"])
                response = {"action": result.get("action", "cancel")}
                if response["action"] == "accept":
                    response["content"] = result.get("content", {})
            elif method == "session/request_permission":
                request = self.app.store.request(self.run_id, "permission", params)
                result = self.app.wait_answer(request["id"])
                if result.get("optionId"):
                    response = {"outcome": {"outcome": "selected", "optionId": result["optionId"]}}
                else:
                    response = {"outcome": {"outcome": "cancelled"}}
            else:
                self.send({"jsonrpc": "2.0", "id": obj["id"], "error": {
                    "code": -32601, "message": "Unsupported client method: " + method,
                }})
                return
            self.send({"jsonrpc": "2.0", "id": obj["id"], "result": response})
        except (ValueError, OSError):
            pass

    def prompt(self, text):
        if not self.turn_lock.acquire(blocking=False):
            if not self.steering:
                raise ValueError("An agent turn is outstanding; answer its pending question first")
            result = self.call("_session/steering", {
                "sessionId": self.session_id, "prompt": [{"type": "text", "text": text}],
            })
            if result.get("outcome") != "injected":
                raise ValueError("Turn changed; review its current state before sending again")
            self.app.store.event(self.run_id, "user.message", {"text": text})
            return
        threading.Thread(target=self._prompt, args=(text,), daemon=True).start()

    def _prompt(self, text):
        analysis_request = self.analysis_request
        try:
            if not analysis_request:
                self.app.store.update(self.run_id, status="working")
            self.app.store.event(self.run_id, "user.message", {"text": text})
            result = self.call("session/prompt", {
                "sessionId": self.session_id, "prompt": [{"type": "text", "text": text}],
            }, timeout=7 * 24 * 3600)
            self.app.store.event(self.run_id, "prompt.completed", result)
            if analysis_request:
                self.app.finish_analysis(self.run_id, analysis_request)
            elif not self.closed and not any(r["status"] == "pending" for r in self.app.store.requests(self.run_id)):
                self.app.store.update(self.run_id, status="idle")
        except (ValueError, OSError) as error:
            kind = "analysis.error" if analysis_request else "runtime.cancelled" if self.stopping else "runtime.error"
            self.app.store.event(self.run_id, kind, {"message": str(error)})
            if analysis_request:
                self.app.analysis_failed(self.run_id, analysis_request, str(error))
            elif not self.closed:
                self.app.store.update(self.run_id, status="failed")
        finally:
            self.analysis_request = None
            self.turn_lock.release()

    def close(self):
        with self.close_lock:
            stopped = self.closed and (self.process is None or self.process.poll() is not None)
            self.stopping = True
            self.closed = True
            self.journal_stop.set()
        if self.journal_thread:
            self.journal_thread.join()
        if stopped:
            return
        if self.process and self.process.poll() is None:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=5)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        self.app.store.expire(self.run_id, "Agent session stopped; remote work was NOT cancelled")
        if self.process and self.process.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                )
            else:
                self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if self.analysis_request:
            self.app.analysis_failed(self.run_id, self.analysis_request, "Analysis session stopped; remote work was not cancelled.")
        elif self.agent_name != "dataanalysis":
            self.app.store.update(self.run_id, status="interrupted")
