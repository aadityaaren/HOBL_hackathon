"""Opt-in real Agency ACP probe. --prompt spends model usage, never runs a DUT."""

import argparse
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agency import AgencySession
from server import Factory, build_server

PROMPT = """
This is a DIAGNOSTIC integration self-test, NOT a workload creation request.
Do not edit any file, create any CSV/workload/testplan, run shell commands,
schedule anything, send email, or contact any device/HOBLweb.
1. Use factory-ui stage once with specification, workload-orchestrator, working
and message "DIAGNOSTIC root bridge".
2. Ask the UI via ask_user with exactly one required string field
diagnostic_reply and message "DIAGNOSTIC UI roundtrip".
3. After its answer, invoke the named specgen custom agent for ONLY this read-only
diagnostic (not its ordinary generation workflow): ask it to use the factory-ui
stage tool with specification, specgen, working, message "DIAGNOSTIC child bridge"
if that tool is available; then ask_user with exactly the same diagnostic_reply
string field and message "DIAGNOSTIC child UI roundtrip". Do not ask for a
workload or generate one. Request a brief statement of which tools were available.
If delegation/bridge is unavailable report the precise limitation; do not make
changes or substitute shell commands. If child ask_user is unavailable, the
parent MUST relay its diagnostic question via the parent's ask_user with the
same diagnostic_reply string field, message "DIAGNOSTIC relayed child question".
4. Test the draft UI bridge with review_spec, revision "DIAGNOSTIC rejected draft",
destination utilities\\open_source\\scenario_automation\\specs\\diagnostic_only.csv,
and this complete CSV (the harness deliberately REJECTS it; never save it):
sequence,scenario,actions,inter-action_delay_seconds,expected_result,enabled,notes
1,Diagnostic,Wait 1 seconds,0,Not executed,True,Diagnostic only
Then end with a short diagnostic report. Never create or save any artifact.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", action="store_true")
    parser.add_argument("--manual", action="store_true", help="Verify per-session permission mode without allow-all")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[5]
    with tempfile.TemporaryDirectory(prefix="hobl-agency-probe-") as directory:
        app = Factory(repo, Path(directory))
        server = build_server(app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        run = app.store.create({
            "workload_name": "diagnostic_only", "scenario_author": "Diagnostic",
            "profile": "NO_DEVICE_DIAGNOSTIC", "execution_mode": "prepare",
            "permission_mode": "manual" if args.manual else "allow-all",
        })
        session = AgencySession(app, run["id"])
        app.sessions[run["id"]] = session
        app.bridge_tokens[run["id"]] = secrets.token_urlsafe(32)
        try:
            session.connect()
            print("ACP initialize, session/new and stdio MCP configuration: passed", flush=True)
            print("Effective configuration: " + json.dumps(app.store.get(run["id"])["agents"]), flush=True)
            expected = "off" if args.manual else "on"
            actual = app.store.get(run["id"])["agents"]["workload-orchestrator"].get("allow_all")
            if actual != expected:
                raise AssertionError("Requested permission mode was not effective")
            if args.prompt:
                session.prompt(PROMPT)
                answered, deadline = 0, time.monotonic() + 300
                while time.monotonic() < deadline:
                    for question in app.store.requests(run["id"]):
                        if question["status"] != "pending":
                            continue
                        if question["kind"] == "spec" and question["data"]["revision"] == "DIAGNOSTIC rejected draft":
                            app.answer(question["id"], {"action": "decline", "feedback": "Diagnostic rejection. Do not save. Report the test result."})
                            continue
                        schema = question["data"].get("requestedSchema", {})
                        if question["kind"] != "form" or set(schema.get("properties", {})) != {"diagnostic_reply"}:
                            raise AssertionError("Unexpected question; no automatic answer was sent")
                        app.answer(question["id"], {"action": "accept", "content": {"diagnostic_reply": "ui-roundtrip-ok"}})
                        answered += 1
                    if not session.turn_lock.locked():
                        break
                    time.sleep(0.2)
                else:
                    raise AssertionError("Diagnostic model prompt timed out")
                events, after = [], 0
                while batch := app.store.events(run["id"], after):
                    events.extend(batch)
                    after = batch[-1]["seq"]
                messages = "".join(e["data"].get("content", {}).get("text", "")
                                   for e in events if e["kind"] == "acp.agent_message_chunk")
                stages = [e["data"] for e in events if e["kind"] == "stage"]
                kinds = sorted({e["kind"] for e in events})
                print(json.dumps({"answered_forms": answered, "bridge_stages": stages,
                                  "usage": app.store.get(run["id"])["usage"],
                                  "agents": app.store.get(run["id"])["agents"],
                                  "event_kinds": kinds, "report": messages[-6000:]}, indent=2), flush=True)
                if answered < 2 or not stages:
                    raise AssertionError("Root/relayed child form/MCP roundtrip did not occur")
                drafts = [q for q in app.store.requests(run["id"]) if q["kind"] == "spec"]
                if len(drafts) != 1 or drafts[0]["result"]["action"] != "decline":
                    raise AssertionError("Diagnostic draft rejection did not occur")
                if app.store.get(run["id"])["artifacts"]:
                    raise AssertionError("Diagnostic unexpectedly registered artifacts")
        except Exception:
            diagnostics = [e["data"] for e in app.store.events(run["id"])
                           if e["kind"] in {"log", "runtime.error"}]
            print("Runtime diagnostics: " + json.dumps(diagnostics[-12:]), flush=True)
            raise
        finally:
            session.close()
            print("Final usage available: " + str(app.store.get(run["id"])["usage"] is not None), flush=True)
            server.shutdown()
            thread.join()
            server.server_close()
            time.sleep(0.2)
            app.store.close()


if __name__ == "__main__":
    main()
