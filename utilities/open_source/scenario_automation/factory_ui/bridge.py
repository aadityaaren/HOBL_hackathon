"""Per-run stdio MCP bridge. All state belongs to the local UI host."""

import json
import os
import sys
import urllib.error
import urllib.request

TOOLS = [
    ("stage", "Report a factory stage and agent status. For blocked/failed include the actual reason in message. "
     "Ask user decisions via ask_user (or parent relay), not just this message. "
     "Report working/finished for the same agent/stage to resolve a prior issue, only after recovery. "
     "Never infer device success.", {
        "stage": {"type": "string", "enum": ["specification", "generation", "execution", "results"]},
        "agent": {"type": "string"},
        "status": {"type": "string", "enum": ["working", "finished", "blocked", "failed"]},
        "message": {"type": "string", "description": "Concise actionable reason for blocked/failed; include known next step, no secrets or raw logs."},
    }, ["stage", "agent", "status"]),
    ("review_spec", "Present complete CSV for explicit human approval. Blocks until a decision; do not save until approved.", {
        "csv": {"type": "string"}, "destination": {"type": "string"},
        "revision": {"type": "string"}, "summary": {"type": "string"},
    }, ["csv", "destination", "revision"]),
    ("artifact", "Report an existing file for the UI. A finalized CSV must match the approved draft. "
     "Use metrics only for raw duration CSV files in milliseconds, never JSON, Excel, PowerPoint or power rails. "
     "Publish analysis manifests with analysis_report; generated JSON/Excel/PowerPoint files are reports.", {
        "path": {"type": "string"}, "kind": {"type": "string", "enum": [
            "spec", "code", "testplan", "config", "log", "report", "metrics",
        ]},
    }, ["path", "kind"]),
    ("device", "Publish observed device/plan progress during monitoring, not just at completion. "
     "Keep cycles separate from core iterations. Supply scenario_id and iteration_statuses "
     "with explicit one-based core iteration numbers when observed; never guess the next running iteration. "
     "Reported observations are not independently verified.", {
        "profile": {"type": "string"}, "plan_id": {"type": ["integer", "string"]},
        "status": {"type": "string"}, "scenario": {"type": "string"},
        "cycle": {"type": "string"}, "iterations": {"type": "string"},
        "scenario_id": {"type": "integer"},
        "iteration_statuses": {"type": "array", "items": {
            "type": "object", "properties": {
                "iteration": {"type": "integer", "minimum": 1},
                "status": {"type": "string", "enum": ["queued", "running", "pass", "fail", "terminated", "skipped"]},
            }, "required": ["iteration", "status"], "additionalProperties": False,
        }},
        "source": {"type": "string"}, "results_dir": {"type": "string"},
    }, ["profile", "status", "source"]),
    ("execution_result", "Report one actual completed workload invocation, never pooled cycles or inferred success. "
     "result_dir is the parent folder containing this invocation's iterations; completed_iterations must be observed.", {
        "workload": {"type": "string"}, "profile": {"type": "string"},
        "plan_id": {"type": "integer"}, "scenario_id": {"type": "integer"},
        "iterations": {"type": "integer"}, "completed_iterations": {"type": "integer"},
        "tools": {"type": "array", "items": {"type": "string"}},
        "status": {"type": "string", "enum": ["pass", "fail", "terminated", "skipped"]},
        "result_dir": {"type": "string"}, "source": {"type": "string"},
    }, ["workload", "profile", "plan_id", "scenario_id", "iterations",
        "completed_iterations", "tools", "status", "result_dir", "source"]),
    ("analysis_report", "Report the existing shared-helper JSON manifest for the active Analyse request. "
     "The host validates invocation identity, source/output hashes, Excel and PowerPoint locations before display.", {
        "request_id": {"type": "string"}, "manifest": {"type": "string"},
    }, ["request_id", "manifest"]),
]


def handle(obj):
    method = obj.get("method")
    if method == "initialize":
        return {"protocolVersion": obj.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hobl-factory-ui", "version": "0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [
            {"name": name, "description": desc, "inputSchema": {
                "type": "object", "properties": props, "required": required,
            }} for name, desc, props, required in TOOLS
        ]}
    if method == "tools/call":
        params = obj.get("params", {})
        body = json.dumps({
            "run_id": os.environ["HOBL_FACTORY_RUN"],
            "tool": params["name"], "arguments": params.get("arguments", {}),
        }).encode("utf-8")
        request = urllib.request.Request(
            os.environ["HOBL_FACTORY_URL"] + "/api/bridge", data=body,
            headers={"Authorization": "Bearer " + os.environ["HOBL_FACTORY_TOKEN"],
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=7 * 24 * 3600) as response:
                result = response.read().decode("utf-8")
            return {"content": [{"type": "text", "text": result}]}
        except urllib.error.HTTPError as error:
            return {"isError": True, "content": [{"type": "text", "text": error.read().decode("utf-8", errors="replace")}]}
        except (urllib.error.URLError, OSError) as error:
            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
    raise ValueError("Unsupported MCP method")


def main():
    for line in sys.stdin:
        obj = {}
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError("JSON-RPC request must be an object")
            if "id" not in obj:
                continue
            result = handle(obj)
            response = {"jsonrpc": "2.0", "id": obj["id"], "result": result}
        except (ValueError, KeyError, TypeError) as error:
            response = {"jsonrpc": "2.0", "id": obj.get("id") if isinstance(obj, dict) else None, "error": {
                "code": -32602, "message": str(error),
            }}
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
