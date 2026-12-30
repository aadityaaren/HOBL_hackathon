"""Opt-in Edge/Chromium fixture smoke test; no third-party Python packages."""

import argparse
import base64
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Factory, build_server


class DevTools:
    def __init__(self, url):
        parsed = urlparse(url)
        self.socket = socket.create_connection((parsed.hostname, parsed.port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((
            f"GET {parsed.path} HTTP/1.1\r\nHost: {parsed.netloc}\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        self.reader = self.socket.makefile("rb")
        if b" 101 " not in self.reader.readline():
            raise RuntimeError("Browser refused DevTools connection")
        while self.reader.readline().strip():
            pass
        self.sequence = 0
        self.errors = []

    def call(self, method, params=None):
        self.sequence += 1
        payload = json.dumps({"id": self.sequence, "method": method, "params": params or {}}).encode()
        mask = os.urandom(4)
        n = len(payload)
        header = bytes([0x81, 0x80 | n]) if n < 126 else (
            bytes([0x81, 0xfe]) + struct.pack("!H", n) if n < 65536
            else bytes([0x81, 0xff]) + struct.pack("!Q", n)
        )
        self.socket.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        chunks = bytearray()
        while True:
            frame = self.reader.read(2)
            if len(frame) != 2:
                raise RuntimeError("Browser DevTools disconnected")
            opcode, n = frame[0] & 15, frame[1] & 127
            if n == 126:
                n = struct.unpack("!H", self.reader.read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self.reader.read(8))[0]
            body = self.reader.read(n)
            if opcode == 8:
                raise RuntimeError("Browser closed")
            if opcode not in {0, 1}:
                continue
            chunks.extend(body)
            if not frame[0] & 128:
                continue
            message = json.loads(chunks)
            chunks.clear()
            if message.get("method") == "Runtime.exceptionThrown":
                self.errors.append(message["params"])
            if message.get("id") == self.sequence:
                if "error" in message:
                    raise RuntimeError(str(message["error"]))
                return message.get("result", {})

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True})
        if "exceptionDetails" in result:
            raise AssertionError(str(result["exceptionDetails"]))
        return result.get("result", {}).get("value")

    def close(self):
        self.reader.close()
        self.socket.close()


CHECK = r'''
(async () => {
  const until = async (test, message) => {
    for (let i=0; i<120; i++) {
      if (test()) return;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw new Error(message);
  };
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  await until(() => typeof stageTiming === "function", "Stage timing frontend did not finish loading");
  const stamp = seconds => new Date(Date.UTC(2026, 0, 1) + seconds * 1000).toISOString();
  const event = (seconds, kind, data={}) => ({at:stamp(seconds),kind,data});
  const timedRun = {created:stamp(0),updated:stamp(100),stage:"generation",status:"working"};
  const history = [
    event(10,"stage",{stage:"specification",status:"working"}),
    event(20,"request.created",{id:"a"}),event(30,"request.created",{id:"b"}),
    event(40,"request.answered",{id:"a"}),event(50,"request.answered",{id:"b"}),
    event(70,"stage",{stage:"generation",status:"working"}),
    event(100,"stage",{stage:"generation",status:"finished"}),
  ];
  let times = stageTiming(timedRun,history,[],Date.parse(stamp(120)));
  check(times.inputs.elapsed===10000 && times.specification.elapsed===30000 && times.specification.waiting===30000,"Overlapping waits were not excluded once");
  check(times.specification.status==="ended" && times.generation.status==="finished","Transition invented successful completion");
  check(times.generation.elapsed===30000,"Finished stage timer kept ticking");
  times = stageTiming({...timedRun,stage:"specification"},[...history,
    event(105,"stage",{stage:"specification",status:"working"}),
    event(125,"stage",{stage:"specification",status:"finished"})],[],Date.parse(stamp(150)));
  check(times.specification.elapsed===50000 && times.specification.waiting===30000,"Stage revisit lost earlier timing");
  const spanning = [history[0],history[1],event(40,"stage",{stage:"generation",status:"working"}),event(60,"request.answered",{id:"a"})];
  times = stageTiming(timedRun,spanning,[],Date.parse(stamp(100)));
  check(times.specification.waiting===20000 && times.generation.waiting===20000 && times.generation.elapsed===40000,"Wait crossing stages was misattributed");
  times = stageTiming({...timedRun,stage:"specification"},history.slice(0,2),[{id:"a",created:stamp(20),status:"pending"}],Date.parse(stamp(60)));
  const later = stageTiming({...timedRun,stage:"specification"},history.slice(0,2),[{id:"a",created:stamp(20),status:"pending"}],Date.parse(stamp(65)));
  check(times.specification.elapsed===10000 && later.specification.elapsed===10000 && later.specification.waiting-times.specification.waiting===5000,"Pending approval did not pause active elapsed");
  const revision = [...history.slice(0,4),event(45,"request.answered",{id:"b"}),event(50,"request.created",{id:"revision"}),event(60,"request.answered",{id:"revision"}),history[5]];
  times = stageTiming(timedRun,revision,[],Date.parse(stamp(80)));
  check(times.specification.waiting===35000,"Superseded approval/revision wait was counted incorrectly");
  const failed = [...history.slice(0,-1),event(90,"runtime.error")];
  times = stageTiming({...timedRun,status:"failed"},failed,[],Date.parse(stamp(160)));
  check(times.generation.elapsed===20000,"Failed run kept ticking");
  times = stageTiming({...timedRun,status:"disconnected"},history.slice(0,-1),[],Date.parse(stamp(160)));
  check(times.generation.partial,"Missing terminal timestamp was silently treated as exact");
  times = stageTiming({...timedRun,created:null},[],[],Date.parse(stamp(160)));
  check(!times.generation.visited && times.generation.partial,"Missing stage start was invented");
  check(stageTiming({...timedRun,status:"idle"},[...history.slice(0,-1),event(95,"prompt.completed")],[],Date.parse(stamp(160))).generation.elapsed===25000,"Settled stage kept ticking");
  check(timingEvent(event(1,"acp.agent_message_chunk",{text:"not timing data"}))===null,"Raw activity retained for timing");
  check(duration(3661000)==="1h 01m 01s","Duration formatting failed");
  await until(() => window.document.querySelector("#connection")?.textContent.includes("Fixture"), "Host not ready");
  {
  const analysisRun = {
    id:"analysis-visual-fixture", demo:false, stage:"results", status:"idle",
    inputs:{execution_mode:"run_now",iterations:6,runs_per_trigger:1}, attention:{},
    stage_status:{execution:"finished",results:"finished"},
    results:[{id:"result-one",plan_id:41,scenario_id:51,iterations:6,completed_iterations:6,
      tools:["power_light","perf_utc"],status:"pass",result_dir:"fixture result folder",source:"Synthetic test only"}],
    analysis:null,
  };
  const analysisBox = document.getElementById("result-analysis");
  {
    const saved={run:state.run,requests:state.requests,timingEvents:state.timingEvents,
      historyComplete:state.historyComplete,view:state.view};
    const earlier={agent:"workload-execute",stage:"results",status:"blocked",message:"Earlier artifact-root issue"};
    const finished={...analysisRun,status:"interrupted",agents:{},created:stamp(0),
      attention:{reporting:earlier},stage_status:{execution:"finished",results:"blocked"},
      analysis:{result_id:"result-one",status:"pass",report:{counts:{completed:6,requested:6,passed:6}}}};
    state.run=finished; state.requests=[]; state.timingEvents=[]; state.historyComplete=true;
    state.pipelineKey=""; state.attentionKey="";
    notice("Old failed analysis request");
    setView("workspace");
    renderWorkspace();
    check(runStatus(finished)==="pass" && document.querySelector("#run-status").textContent==="pass",
      "A stopped session still overrides verified passed workload results");
    check(document.querySelector("#run-feedback").hidden && document.querySelector("#issue-section").hidden
      && document.querySelector('[data-stage="results"] .step-state').textContent.includes("finished"),
      "A verified analysis still shows historical reporting/session failures as current");
    check(!document.querySelector("#run-history").hidden && !document.querySelector("#run-history").open
      && document.querySelector("#run-history").textContent.includes(earlier.message),
      "Earlier reporting diagnostics were lost instead of retained in collapsed history");
    check(document.querySelector("#notice").hidden,"Navigating to a run retained an old request error");
    notice("A current request error");
    document.querySelector("#notice button").click();
    check(document.querySelector("#notice").hidden,"A request notice cannot be dismissed");
    const incomplete={...finished,results:[]};
    check(runStatus(incomplete)==="interrupted" && currentRunIssues(incomplete).length===1,
      "An incomplete workload had its stopped session or blocker hidden");
    const mismatched={...finished,analysis:{...finished.analysis,result_id:"another-result"}};
    check(currentRunIssues(mismatched).length===1,"Another trigger selection incorrectly resolved a reporting blocker");
    const failedResult={...finished,attention:{},results:[{...finished.results[0],status:"fail"}]};
    check(runStatus(failedResult)==="fail","Completed but failed iterations were relabelled as passed");
    state.run={...finished,attention:{execution:{...earlier,stage:"execution",status:"failed",message:"Execution failed"}}};
    renderWorkspace();
    check(!document.querySelector("#issue-section").hidden && runStatus(state.run)==="failed",
      "A genuine execution failure was hidden by a successful analysis");
    Object.assign(state,saved); state.pipelineKey=""; state.attentionKey="";
    setView(saved.view);
  }
  renderResultAnalysis(analysisBox, analysisRun);
  check(!analysisBox.querySelector("button").disabled, "Completed six-iteration result cannot be analysed");
  renderResultAnalysis(analysisBox, {...analysisRun,stage_status:{execution:"working",results:"finished"}});
  check(!analysisBox.querySelector("button").disabled, "Completed results were blocked by stale execution reporting");
  renderResultAnalysis(analysisBox, {...analysisRun,stage_status:{execution:"finished",results:"blocked"},
    attention:{"workload-execute:results":{agent:"workload-execute",stage:"results",status:"blocked",message:"Reporting blocked"}}});
  check(!analysisBox.querySelector("button").disabled && analysisBox.textContent.includes("Reporting blocked")
    && ![...analysisBox.querySelectorAll('[role="status"]')].find(item=>item.textContent.includes("Reporting blocked")).closest("details"),
    "Completed results were blocked or the reporting issue disappeared");
  renderResultAnalysis(analysisBox, {...analysisRun,results:[{...analysisRun.results[0],completed_iterations:5}]});
  check(analysisBox.querySelector("button").disabled, "Analysis allowed before all iterations completed");
  renderResultAnalysis(analysisBox, {...analysisRun,inputs:{...analysisRun.inputs,iterations:5},results:[{...analysisRun.results[0],iterations:5,completed_iterations:5}]});
  check(!analysisBox.querySelector("button").disabled, "Five completed iterations cannot be analysed");
  renderResultAnalysis(analysisBox, {...analysisRun,inputs:{...analysisRun.inputs,iterations:4},results:[{...analysisRun.results[0],iterations:4,completed_iterations:4}]});
  check(!analysisBox.querySelector("button").disabled, "Short completed runs cannot show iteration values");
  renderResultAnalysis(analysisBox, {...analysisRun,inputs:{...analysisRun.inputs,runs_per_trigger:2},
    results:[...analysisRun.results,{...analysisRun.results[0],id:"other-cycle",plan_id:42}]});
  check(!analysisBox.querySelector("button").disabled && !analysisBox.querySelector("select"),
    "Completed triggers were not automatically grouped without an invocation selector");
  check(![...analysisBox.childNodes].some(child => child.nodeType===Node.TEXT_NODE && child.textContent==="null"),
    "Completed results rendered a null eligibility message");
  {
    const summary=analysisBox.querySelector('[aria-label="Execution summary"]');
    const plans=analysisBox.querySelector('[aria-label="Plans and iterations"]');
    check(summary.textContent.includes("Completed") && summary.textContent.includes("12/12"),
      "Grouped completion counts are not presented in the summary");
    check(!plans.open && plans.querySelectorAll("tbody tr").length===2
      && plans.querySelector("tbody tr").cells[1].textContent==="41",
      "Plan IDs and trigger mappings are not in a collapsed structured table");
  }
  renderResultAnalysis(analysisBox, {...analysisRun,inputs:{...analysisRun.inputs,runs_per_trigger:2},
    results:[...analysisRun.results,{...analysisRun.results[0],id:"other-cycle",plan_id:42}],
    analysis:{result_id:"result-one",status:"pass",message:"Old single-trigger result",report:{charts:[]}}});
  check(analysisBox.textContent.includes("different trigger selection") && !analysisBox.textContent.includes("Old single-trigger result"),
    "An old single-trigger report was shown as the combined result");
  const values = [1,2,3,4,5,6], curve = Array.from({length:101},(_,p)=>[p,1+p/20]);
  const metric = {name:"Office-Word-Boot v2",group:"Performance metrics",unit:"ms",
    P50:3.5,P70:4.5,P90:5.5,CoV:.2,validSamples:6,requestedSamples:6,values,curve,
    observations:values.map((value,i)=>({value,percentile:i*20,outlier:i===5}))};
  renderResultAnalysis(analysisBox,{...analysisRun,status:"disconnected",
    device:{cycle:"1/1",plan_id:41,status:"pass",iterations:"6/6 completed",source:"Completed evidence",at:stamp(40)},
    attention:{reporting:{agent:"workload-execute",stage:"results",status:"blocked",message:"Earlier artifact reporting issue"}},
    analysis:{result_id:"result-one",status:"pass",
    message:"Verified fixture only",report:{status:"pass",workloadStatus:"pass",counts:{completed:6,requested:6,passed:6},
    tools:["perf_utc"],issues:[],majorMetrics:[{...metric,label:"Office-Word-Boot v2",available:true},
      {label:"Office-Outlook-Boot v2",available:false}],charts:[metric]},artifacts:[]}});
  check(analysisBox.querySelectorAll("svg").length===1,"Percentile chart is missing");
  check(analysisBox.querySelectorAll(".plot-marker").length===3,"P50/P70/P90 markers are missing");
  check(analysisBox.querySelectorAll(".plot-outlier").length===1,"Outlier observation not displayed");
  {
    const earlier=[...analysisBox.querySelectorAll('[role="status"]')].find(item=>item.textContent.includes("Earlier artifact reporting issue"));
    check(earlier?.closest("details") && !earlier.closest("details").open
      && analysisBox.querySelector(".analysis-state").textContent==="Analysis ready",
      "A validated report still presents its earlier reporting blocker as a current failure");
    const evidence=analysisBox.querySelector('[aria-label="Execution progress"]');
    check(evidence?.closest("details") && !evidence.closest("details").open,
      "Completed execution evidence still clutters the primary results summary");
  }
  {
    analysisBox.querySelector(".plot-expand").click();
    const dialog=document.querySelector("#percentile-dialog");
    check(dialog.open && dialog.getAttribute("aria-label").includes(metric.name)
      && dialog.querySelectorAll(".plot-marker").length===3
      && dialog.querySelector(".plot-curve").getAttribute("points")===analysisBox.querySelector(".plot-curve").getAttribute("points"),
      "Enlarged plot lost its metric identity, percentile markers or measured curve");
    dialog.querySelector("button").click();
    await until(()=>!document.querySelector("#percentile-dialog"),"Closing the enlarged plot left a dialog behind");
  }
  check(!analysisBox.textContent.includes("Office-Outlook-Boot v2"),"Absent fixed-list metric still appears");
  check(analysisBox.textContent.includes("20%"),"CoV is not displayed as percentage");
  for (const count of [1,4]) {
    const shortMetric = {...metric,values:values.slice(0,count),requestedSamples:count,validSamples:count};
    renderResultAnalysis(analysisBox,{...analysisRun,inputs:{...analysisRun.inputs,iterations:count},results:[{...analysisRun.results[0],iterations:count,completed_iterations:count}],
      analysis:{result_id:"result-one",status:"pass",message:"Values only",artifacts:[],
      report:{status:"pass",workloadStatus:"pass",counts:{completed:count,requested:count,passed:count},
      tools:["perf_utc"],issues:[],metrics:[shortMetric],
      charts:[shortMetric]}}});
    check(analysisBox.querySelectorAll("svg").length===0,"Short run still shows percentile plots");
    const headers=[...analysisBox.querySelectorAll("th")].map(h=>h.textContent);
    check(headers.includes("it"+count) && !headers.includes("P50") && !headers.includes("CoV"),"Short run is missing iteration columns or showing statistics");
    const cells=[...analysisBox.querySelectorAll("[data-metric-group] tbody tr:first-child td")].map(cell=>cell.textContent);
    check(JSON.stringify(cells.slice(1))===JSON.stringify(values.slice(0,count).map(String)),"Short-run metric values do not match every iteration");
    check(analysisBox.textContent.includes("Office-Word-Boot v2"),"Collected short-run metric disappeared");
  }
  renderResultAnalysis(analysisBox,{...analysisRun,inputs:{...analysisRun.inputs,iterations:5},results:[{...analysisRun.results[0],iterations:5,completed_iterations:5}],
    analysis:{result_id:"result-one",status:"pass",message:"Five-run plot",artifacts:[],
    report:{status:"pass",workloadStatus:"pass",counts:{completed:5,requested:5,passed:5},
    tools:["perf_utc"],issues:[],metrics:[metric],charts:[metric]}}});
  check(analysisBox.querySelectorAll("svg").length===1,"Exactly five iterations must show percentile plots");
  {
    const measured=[
      {...metric,group:"Power rails",name:"pm_emi_gpu",unit:"W",values:[0,0,0,0,0,0]},
      {...metric,group:"Power calculations",name:"Total Power",unit:"W"},
      {...metric,name:"Custom launch [1]"},
      {...metric,name:"Custom launch [2]",values:[null,2,3,4,5,6],validSamples:5},
    ];
    const missing={...metric,group:"Power rails",name:"missing_rail",values:[null,null,null,null,null,null]};
    renderResultAnalysis(analysisBox,{...analysisRun,analysis:{result_id:"result-one",status:"partial",
      message:"Collected metrics",artifacts:[],report:{status:"partial",workloadStatus:"pass",
      counts:{completed:6,requested:6,passed:6},tools:["power_light","perf_utc"],issues:[],
      metrics:[...measured,missing],charts:[...measured,missing]}}});
    const sections=[...analysisBox.querySelectorAll("[data-metric-group]")];
    check(JSON.stringify(sections.map(s=>s.dataset.metricGroup))===JSON.stringify(["Power rails","Power calculations","Performance metrics"]),
      "Collected metric groups do not match analyser order");
    check(analysisBox.querySelectorAll("[data-metric-group] tbody tr").length===4,"Collected rails, power or custom performance rows were omitted");
    check(analysisBox.querySelectorAll("svg").length===4,"Available metric percentile plots are missing");
    const plotSection=analysisBox.querySelector('section[aria-label="Percentile plots"]');
    check(plotSection===analysisBox.lastElementChild && [...analysisBox.querySelectorAll("table")].every(t=>
      t.compareDocumentPosition(plotSection)&Node.DOCUMENT_POSITION_FOLLOWING),
      "Percentile plots are not at the end after all metric tables");
    check(JSON.stringify([...plotSection.querySelectorAll("[data-plot-group]")].map(s=>s.dataset.plotGroup))===
      JSON.stringify(["Power rails","Power calculations","Performance metrics"]),"Final percentile plots lost metric grouping");
    check(!analysisBox.textContent.includes("missing_rail") && !analysisBox.textContent.includes("All other measured metrics"),
      "Absent metric or secondary fixed-list bucket remains");
    check([...sections[0].querySelectorAll("td")].slice(1,7).every(cell=>cell.textContent==="0"),"Zero-valued rail was hidden");
    const partial=sections[2].querySelectorAll("tbody tr")[1];
    check(partial.cells[1].textContent==="" && partial.cells[2].textContent==="2","Missing iteration was zero-filled or shifted");
    const headers=[...sections[0].querySelectorAll("th")].map(h=>h.textContent);
    check(headers.includes("it6") && headers.includes("P50") && headers.includes("CoV"),"Iteration values and statistics are not shown together");
    renderResultAnalysis(analysisBox,{...analysisRun,analysis:{result_id:"result-one",status:"partial",
      message:"No measured values",artifacts:[],report:{status:"partial",workloadStatus:"pass",
      counts:{completed:6,requested:6,passed:6},tools:["power_light"],issues:[],metrics:[missing],charts:[missing]}}});
    check(!analysisBox.querySelector("[data-metric-group] table, svg") && analysisBox.textContent.includes("No collected metric values"),
      "An empty report invented metric rows or plots");
  }
  check(!document.querySelector("#view-workspace #executed-result, #view-workspace #result-analysis, #view-workspace .percentile-grid"),
    "Results or analysis reports still appear in the Run tab");
  {
    const observed={id:"progress-result",plan_id:61,scenario_id:71,cycle:"1/2",status:"running",
      total_iterations:3,at:stamp(30),source:"Canonical monitor fixture",
      iteration_statuses:[{iteration:1,status:"pass",at:stamp(20),source:"Iteration log"},
        {iteration:2,status:"running",at:stamp(30),source:"Iteration log"}]};
    const reportIssue={agent:"workload-execute",stage:"results",status:"blocked",message:"Report callback failed; execution is still running."};
    const runningRun={...analysisRun,id:"running-progress",status:"working",results:[],analysis:null,
      stage_status:{execution:"working",results:"blocked"},execution_progress:[observed],
      attention:{"workload-execute:results":reportIssue}};
    renderResultAnalysis(analysisBox,runningRun);
    check(runStatus(runningRun)==="running","Reporting-only blocker hid running execution");
    let progress=analysisBox.querySelector('[aria-label="Execution progress"]');
    let rows=progress.querySelectorAll("tbody tr");
    check(progress.textContent.includes("Running") && rows[0].textContent.includes("pass")
      && rows[1].textContent.includes("running") && rows[2].textContent.includes("Not reported"),
      "Actual running and unreported core iterations were not distinguished");
    check(analysisBox.textContent.includes("Results reporting blocked: Report callback failed"),
      "Showing running execution hid a genuine results blocker");
    check(analysisBox.querySelector("button").disabled,"Analysis was enabled during execution");
    const advanced={...runningRun,execution_progress:[{...observed,at:stamp(40),
      iteration_statuses:[observed.iteration_statuses[0],{iteration:2,status:"pass",at:stamp(35)},
        {iteration:3,status:"running",at:stamp(40)}]}]};
    renderResultAnalysis(analysisBox,advanced);
    progress=analysisBox.querySelector('[aria-label="Execution progress"]');
    rows=progress.querySelectorAll("tbody tr");
    check(rows[1].textContent.includes("pass") && rows[2].textContent.includes("running"),
      "Polling did not update iteration progress when run status stayed the same");
    const executionBlocked={...runningRun,attention:{execution:{agent:"workload-execute",stage:"execution",status:"blocked",message:"DUT unavailable."}}};
    check(runStatus(executionBlocked)==="blocked","Genuine execution blocker was masked as running");
    check(runStatus({...runningRun,attention:{failed:{...reportIssue,status:"failed"}}})==="failed",
      "A results failure was masked as normal progress");
    renderResultAnalysis(analysisBox,{...runningRun,status:"disconnected"});
    progress=analysisBox.querySelector('[aria-label="Execution progress"]');
    check(progress.textContent.includes("Last reported running") && progress.textContent.includes("not live device telemetry"),
      "Disconnected host still claims live iteration telemetry");
    renderResultAnalysis(analysisBox,{...runningRun,results:[{...analysisRun.results[0],id:observed.id}],
      stage_status:{execution:"finished",results:"finished"},status:"idle",attention:{}});
    progress=analysisBox.querySelector('[aria-label="Execution progress"]');
    check(progress.textContent.includes("Not reported at completion") && !progress.textContent.includes("Last reported running"),
      "Terminal invocation still shows an old iteration as currently running");
    renderResultAnalysis(analysisBox,{...runningRun,execution_progress:[],device:{
      plan_id:61,cycle:"1/10",iterations:"1/1 completed",status:"pass",source:"Canonical cycle report",at:stamp(40)}});
    progress=analysisBox.querySelector('[aria-label="Execution progress"]');
    check(progress.textContent.includes("Cycle: 1/10") && progress.textContent.includes("Core iterations (reported): 1/1 completed")
      && progress.textContent.includes("Current running iteration not reported"),
      "Legacy cycles were converted into guessed core iteration progress");
  }
  const originalApi = api;
  let analysisClicks = 0, releaseAnalysis;
  api = async (path, body) => {
    if (path === "/api/analyse") {
      check(body.run_id===analysisRun.id && Object.keys(body).length===1,"Analysis click targeted another run");
      analysisClicks++;
      return await new Promise(resolve=>{releaseAnalysis=resolve;});
    }
    return originalApi(path,body);
  };
  const firstClick = analyseResult(analysisRun.id);
  await analyseResult(analysisRun.id);
  releaseAnalysis({status:"working",result_id:"result-one",message:"Fixture only"});
  await firstClick;
  api = originalApi;
  check(analysisClicks===1,"Duplicate Analyse clicks submitted multiple requests");
  state.analysisKeys.delete("result-analysis");
  analysisBox.hidden=true;
  }
  check(!location.hash.includes("key="), "Launch key was not removed");
  check(!document.querySelector("#attachments, #input-review"), "Removed new-run controls remain");
  check(!document.querySelector("#metrics-upload, #result-root-form, #recover-result-form"),
    "Manual CSV or result-folder input remains");
  check(!document.querySelector("[data-tab], #activity, #inspector, #reply-form, #tab-device, #tab-tools, #tab-logs, #tab-artifacts"), "Technical workspace remains");
  const theme = document.documentElement.dataset.theme;
  document.getElementById("theme").click();
  check(document.documentElement.dataset.theme !== theme, "Theme did not change");
  check(!document.getElementById("theme").textContent.trim(), "Theme toggle has permanent text");
  check(document.getElementById("theme").title === document.getElementById("theme").getAttribute("aria-label"), "Theme tooltip or accessible name missing");
  document.querySelector('[data-view="new"]').click();
  const form = document.getElementById("run-form");
  for (const [k,v] of Object.entries({
    workload_name:"browser_smoke", scenario_author:"Fixture author",
    workload_definition:"Read the prepared document.", profile:"fixture",
    run_type:"Perf", profiles_dir:PROFILE,
  })) {
    if (k === "profile") form.elements[k].append(new Option(v,v));
    form.elements[k].value = v;
  }
  form.elements.execution_mode.value = "schedule";
  conditionalFields();
  check(!document.getElementById("schedule-fields").hidden, "Schedule fields missing");
  form.elements.frequency.value="Monthly"; conditionalFields();
  check(!document.getElementById("monthday-field").hidden, "Monthly field missing");
  form.elements.execution_mode.value = "prepare"; conditionalFields();
  const originalApi = api, launches = [], created = new Map();
  let loseAcknowledgment = true, normalized;
  api = async (path, body) => {
    if (path === "/api/runs" && body !== undefined) {
      launches.push(body.review_id);
      await new Promise(resolve => setTimeout(resolve, 100));
      if (!created.has(body.review_id)) created.set(body.review_id, await originalApi("/api/demo", {}));
      if (loseAcknowledgment) {
        loseAcknowledgment = false;
        throw new TypeError("Synthetic lost acknowledgment");
      }
      return created.get(body.review_id);
    }
    const result = await originalApi(path, body);
    if (path === "/api/review") normalized = result.inputs;
    return result;
  };
  try {
    form.elements.iterations.value = 0;
    let invalid = false;
    try { await startFactory(); } catch (_) { invalid = true; }
    check(invalid && launches.length === 0, "Invalid input launched a run");
    check(!document.getElementById("run-fields").disabled, "Invalid input left the form locked");
    form.elements.iterations.value = 1;
    document.getElementById("start-factory").click();
    document.getElementById("start-factory").click();
    check(document.getElementById("run-fields").disabled, "Submitted inputs are editable during startup");
    await until(() => !state.starting, "Start request did not settle");
    check(launches.length === 1 && created.size === 1, "Duplicate click started twice");
    check(document.getElementById("notice").textContent.includes("could not be confirmed"), "Uncertain start acknowledgment was not explained");
    await new Promise(resolve => setTimeout(resolve, 300));
    check(launches.length === 1, "Uncertain start automatically retried");
    document.getElementById("start-factory").click();
    await until(() => !state.starting && state.run?.demo, "Direct start did not open a run");
    check(launches.length === 2 && launches[0] === launches[1] && created.size === 1, "Explicit retry lost the idempotent start token");
    check(!("frequency" in normalized) && !("day_of_month" in normalized), "Inactive scheduling was forwarded");
  } finally { api = originalApi; }
  await until(() => state.run?.demo && document.querySelector("#questions input"), "Fixture form missing");
  check(document.querySelectorAll(".agent-card").length >= 2, "Active agents are missing");
  check(document.querySelector('[data-agent="specgen"]').textContent.includes("Fixture only"), "Reported child model missing");
  const childModel = state.run.agents.specgen.model;
  delete state.run.agents.specgen.model;
  renderWorkspace();
  check(document.querySelector('[data-agent="specgen"]').textContent.includes("Model not reported"), "Unknown child model was guessed");
  state.run.agents.specgen.model = childModel;
  const savedTimingState = Object.fromEntries(["run","requests","events","cursor","timingEvents","historyComplete"].map(k=>[k,state[k]]));
  const timingApi = api;
  try {
    const sample = structuredClone(state.run);
    sample.id="timing-history-fixture";sample.created=stamp(0);sample.stage="specification";
    const pages = Array.from({length:2205},(_,i)=>({...event(i,"acp.tool_call",{}),seq:i+1}));
    pages[0]={...event(10,"stage",{stage:"specification",status:"working"}),seq:1};
    api=async(path,body)=>{
      if(path.startsWith("/api/run?")) {
        const after=Number(new URL(path,location.origin).searchParams.get("after"));
        return {run:sample,requests:[],events:pages.filter(e=>e.seq>after).slice(0,200)};
      }
      return timingApi(path,body);
    };
    Object.assign(state,{run:sample,requests:[],events:[],cursor:0,timingEvents:[],historyComplete:false,pipelineKey:""});
    await updateRun();
    check(!state.historyComplete && document.querySelector('[data-stage-time="specification"]').textContent==="Loading timing...","Partial history claimed complete timing");
    await updateRun();
    check(state.historyComplete && state.events.length===2000 && state.timingEvents.some(e=>e.kind==="stage"),"Long history lost early stage timing");
    check(document.querySelector('[data-stage-time="specification"]').textContent.startsWith("Elapsed"),"Stage timing missing after catch-up");
    const realNow=Date.now;
    try {
      Date.now=()=>Date.parse(stamp(50));renderPipeline();
      check(document.querySelector('[data-stage-time="specification"]').textContent==="Elapsed 0m 40s","Live stage timer has wrong start");
      Date.now=()=>Date.parse(stamp(55));renderPipeline();
      check(document.querySelector('[data-stage-time="specification"]').textContent==="Elapsed 0m 45s","Live stage timer did not advance");
      state.timingEvents.push(event(60,"stage",{stage:"specification",status:"finished"}));
      Date.now=()=>Date.parse(stamp(80));renderPipeline();
      check(document.querySelector('[data-stage-time="specification"]').textContent==="Elapsed 0m 50s","Completed stage timer did not freeze");
      check(document.querySelector('[data-stage="specification"]').classList.contains("tone-success"),"Explicit stage completion is not green");
      state.timingEvents.pop();
      state.timingEvents.push(event(60,"stage",{stage:"specification",status:"failed"}));
      renderPipeline();
      check(document.querySelector('[data-stage="specification"]').classList.contains("tone-error"),"Reported stage failure was hidden by a working run state");
      state.timingEvents.pop();
    } finally { Date.now=realNow;renderPipeline(); }
    const step=document.querySelector('[data-stage="specification"]');
    check(step.classList.contains("tone-active") && step.textContent.includes("Current"),"Current stage is not explicit");
    const before=step;
    renderPipeline();
    check(before===document.querySelector('[data-stage="specification"]'),"Timer tick rebuilt stage cards");
    state.requests=[{id:"pending",status:"pending",created:stamp(30)}];
    renderPipeline();
    check(document.querySelector('[data-stage="specification"]').classList.contains("tone-waiting"),"Pending input not shown in waiting color");
    state.run={...sample,id:"different-run",created:null,stage:"execution"};
    state.timingEvents=[];state.requests=[];state.pipelineKey="";
    renderPipeline();
    check(document.querySelector('[data-stage-time="execution"]').textContent==="Timing unavailable","Timing leaked between runs");
  } finally {
    api=timingApi;Object.assign(state,savedTimingState);state.pipelineKey="";state.questionKey=null;state.specKey="";
    renderWorkspace();
  }
  state.run.agents["runtime-child"] = {name: "specgen", model: "runtime-child-model", status: "working"};
  renderWorkspace();
  check(document.querySelector('[data-agent="runtime-child"]').textContent.includes("specgen"), "Child runtime name missing");
  check(document.querySelector('[data-agent="runtime-child"]').textContent.includes("runtime-child-model"), "Child runtime model missing");
  check(!document.querySelector('[data-agent="specgen"]'), "Named stage duplicates the running child");
  state.run.agents["runtime-child-two"] = {name: "specgen", model: "another-child-model", status: "working"};
  renderWorkspace();
  check(document.querySelector('[data-agent="runtime-child-two"]').textContent.includes("another-child-model"), "Concurrent child model missing");
  delete state.run.agents["runtime-child"];
  delete state.run.agents["runtime-child-two"];
  renderWorkspace();
  const input = document.querySelector("#questions input");
  input.value = 45;
  await new Promise(resolve=>setTimeout(resolve,1600));
  check(document.querySelector("#questions input").value === "45", "Polling erased unfinished answer");
  document.querySelector("#questions form").requestSubmit();
  await until(() => state.requests.some(q=>q.kind==="spec" && q.status==="pending"), "Draft missing");
  check(document.getElementById("spec-review").open, "Pending spec review did not open");
  check(document.querySelector("#spec-body table").rows.length === 2, "Full CSV table missing");
  check(document.querySelectorAll("#spec-body th").length === 7, "CSV columns missing");
  check(document.querySelector(".raw-spec").value.includes("Wait 45 seconds"), "Draft data mismatch");
  check(document.getElementById("question-section").hidden, "Spec review duplicated as a question");
  const initialDraft = state.requests.filter(q=>q.kind==="spec").at(-1);
  document.querySelector(".spec-change-control").open = true;
  document.querySelector(".spec-corrections textarea").value = "Keep the exact literal data; clarify the timing.";
  await new Promise(resolve=>setTimeout(resolve,1600));
  check(document.querySelector(".spec-corrections textarea").value.includes("exact literal data"), "Polling erased spec corrections");
  document.querySelector(".spec-corrections").requestSubmit();
  await until(()=>state.requests.filter(q=>q.kind==="spec").at(-1)?.id!==initialDraft.id,"Revised draft missing");
  check(!state.run.approved_spec,"Corrections silently approved a draft");
  check(document.getElementById("spec-review").open,"Revised draft did not reopen for review");
  const approve = [...document.querySelectorAll("#spec-body button")].find(b=>b.textContent==="Approve this revision");
  approve.click(); approve.click();
  await until(()=>state.run.status==="finished","Fixture approval failed");
  check(!document.getElementById("spec-review").open,"Approved spec did not collapse");
  check(document.getElementById("agent-section").hidden,"Finished agents still shown as active");
  const savedRun = state.run;
  state.run = {...savedRun,status:"disconnected"};
  renderWorkspace();
  check(!document.getElementById("run-feedback").hidden,"Disconnected session was hidden with the logs");
  state.run = savedRun; renderWorkspace();
  state.run = {...savedRun,stage:"results",results:[{id:"navigation-fixture"}]};
  renderWorkspace();
  check(!document.getElementById("open-results").hidden,"Run is missing its results navigation action");
  document.getElementById("result-run").value = state.runs.find(r=>r.id!==savedRun.id).id;
  document.querySelector('[data-stage="results"] button').click();
  await until(()=>state.view==="results" && state.resultRun?.id===savedRun.id,"Results stage did not open the current run in Results Analysis");
  setView("workspace");
  document.getElementById("result-run").value = state.runs.find(r=>r.id!==savedRun.id).id;
  document.getElementById("open-results").click();
  await until(()=>state.view==="results" && state.resultRun?.id===savedRun.id,"View results action opened another run");
  state.run = savedRun;
  const parsed = parseCSV('a,b\r\n1,"x,\r\n ""q"""\r\n');
  check(parsed[1][1]==='x,\r\n "q"',"Browser CSV parser changed literal content");
  check(document.getElementById("stop").hidden,"Fixture exposed real stop action");
  const pendingRun = await api("/api/demo",{});
  await selectRun(pendingRun.id);
  check(document.querySelector("#questions input"),"Pending run question missing");
  const completedRun = state.runs.find(r=>r.id!==pendingRun.id && r.demo);
  await selectRun(completedRun.id);
  check(!document.querySelector("#questions input"),"Another run's pending question leaked into this run");
  check(document.getElementById("notice").hidden,"Unexpected UI error: "+document.getElementById("notice").textContent);
  await selectRun(ATTENTION_RUN);
  check(state.run.status==="idle","Idle blocker fixture is not idle");
  check(document.querySelectorAll(".attention-card").length===1,"Execution blocker is missing or duplicated");
  check(document.querySelector("#issues").textContent.includes("HOBLweb Poke is missing"),"Execution reason is hidden");
  check(document.querySelector("#run-calm").hidden,"Blocked execution says no action needed");
  check(document.querySelector("#run-status .badge").textContent==="blocked","Run summary hides the agent blocker");
  check(document.querySelector('[data-stage="execution"]').classList.contains("tone-waiting"),"Execution blocker color is inconsistent");
  check(document.querySelector("#questions .eyebrow").textContent.includes("workload-execute"),"Execution question lost its named origin");
  const executionInput=document.querySelector("#questions input"), executionForm=document.querySelector("#questions form");
  executionInput.value="confirmed";
  const issueCard=document.querySelector(".attention-card");
  await new Promise(resolve=>setTimeout(resolve,1600));
  check(document.querySelector("#questions input")===executionInput && executionInput.value==="confirmed","Blocker polling reset the answer");
  check(document.querySelector(".attention-card")===issueCard,"Unchanged issue cards rebuild on every poll");
  const realRun=state.run;
  for (const [index,agent] of FACTORY_AGENTS.entries()) {
    realRun.attention[agent+":specification"]={id:agent,agent,stage:"specification",status:"failed",
      message:agent+" <img src=x onerror=alert(1)> "+"x".repeat(4100),at:stamp(0),source:"stage"};
  }
  renderWorkspace();
  check(document.querySelectorAll(".attention-card").length===FACTORY_AGENTS.length+1,"Named agent failures are missing");
  check(document.querySelectorAll(".attention-card.tone-error").length===FACTORY_AGENTS.length,"Failures are not red");
  check(!document.querySelector("#issues img"),"Error text became HTML");
  check([...document.querySelectorAll(".attention-card")].some(card=>card.textContent.includes("Message truncated")),"Long issue has no truncation label");
  check(document.querySelector('[data-stage="specification"]').classList.contains("tone-error"),"Past-stage failure disappeared behind current stage");
  check(executionInput.value==="confirmed","Issue changes reset a pending answer");
  // Late identity evidence may relabel the question, but must not replace its form.
  delete state.run.agents["execution-child"].name;
  delete state.requests.find(q=>q.status==="pending").data.factoryAgent;
  renderWorkspace();
  state.run.agents["execution-child"].name="workload-execute";
  renderWorkspace();
  check(document.querySelector("#questions input")===executionInput && executionInput.value==="confirmed","Late identity mapping erased the answer");
  for (const agent of FACTORY_AGENTS) delete realRun.attention[agent+":specification"];
  renderWorkspace();
  executionForm.requestSubmit();
  await until(()=>!state.requests.some(q=>q.status==="pending"),"Execution answer did not reach its request");
  check(document.querySelectorAll(".attention-card").length===1,"Answering a question silently cleared the blocker");
  await selectRun(completedRun.id);
  check(document.querySelector("#issue-section").hidden,"Another run's error leaked into this run");
  {
    const originalApi=api, reuseLaunches=[], reuseReviews=[];
    const previousInputs={workload_name:"existing_scenario",workload_definition:"Existing definition",
      scenario_author:"Existing author",platform:"Windows",profile:"fixture",profiles_dir:PROFILE,
      execution_mode:"run_now",run_type:"Power",iterations:2,runs_per_trigger:3,email_enabled:false,
      config_path:"previous-config.json",task_name:"previous-task",testplan_name:"previous-plan"};
    api=async(path,body)=>{
      if(path==="/api/scenarios") return [{run_id:"source-fixture",name:"existing_scenario",
        inputs:previousInputs,unavailable_reason:null}];
      if(path==="/api/reuse-review") {
        reuseReviews.push(body);return {review_id:"reuse-reviewed",inputs:body.inputs};
      }
      if(path==="/api/runs" && body?.review_id==="reuse-reviewed") {
        reuseLaunches.push(body);
        await new Promise(resolve=>setTimeout(resolve,100));
        return completedRun;
      }
      if(path==="/api/review") throw new Error("Reuse incorrectly called the scenario creation review");
      return originalApi(path,body);
    };
    try {
      await openReuseScenario();
      check(state.view==="new" && document.querySelector("#workload-fields").hidden
        && document.querySelector("#start-factory").disabled,"Reuse did not require a scenario selection");
      document.querySelector("#reuse-scenario").value="source-fixture";
      await selectReuseScenario();
      check(form.elements.iterations.value==="2" && form.elements.runs_per_trigger.value==="3"
        && form.elements.profile.value==="fixture" && form.elements.execution_mode.value==="run_now",
        "Reuse did not prefill the selected scenario's execution settings");
      check(!form.elements.config_path.value && !form.elements.task_name.value && !form.elements.testplan_name.value,
        "Reuse inherited old execution artifact destinations");
      form.elements.iterations.value="4";form.dispatchEvent(new Event("input",{bubbles:true}));
      const first=startFactory();await startFactory();await first;
      check(reuseReviews.length===1 && reuseLaunches.length===1
        && reuseReviews[0].source_run_id==="source-fixture" && reuseReviews[0].inputs.iterations===4
        && reuseReviews[0].inputs.workload_name==="existing_scenario",
        "Reuse lost edited settings, recreated the scenario, or launched twice");
      const savedRun=state.run, savedEvents=state.timingEvents, savedRequests=state.requests;
      state.run={...state.run,reuse:{source_run_id:"source-fixture"},stage:"execution",status:"working",
        inputs:previousInputs,results:[],analysis:null,attention:{}};
      state.timingEvents=[];state.requests=[];state.pipelineKey="";
      renderPipeline();
      check(["specification","generation"].every(stage=>
        document.querySelector(`[data-stage="${stage}"] .step-state`).textContent==="reused"
        && document.querySelector(`[data-stage-time="${stage}"]`).textContent==="Existing scenario"),
        "Reuse pipeline still asks for specification or generation");
      state.run=savedRun;state.timingEvents=savedEvents;state.requests=savedRequests;state.pipelineKey="";
      renderWorkspace();
      document.querySelector('[data-view="new"]').click();
      check(!state.reuseMode && !document.querySelector("#workload-fields").hidden
        && form.elements.workload_name.required && !form.elements.workload_name.readOnly,
        "Switching back to New run kept execution-only reuse validation");
    } finally {api=originalApi;scenarioMode(false);}
  }
  return {run:state.run.id,questions:"passed",csv:"passed",results:"passed",direct_start:"passed",reuse_scenario:"passed",declutter:"passed",theme:"passed",stage_timers:"passed",attention:"passed"};
})()
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", type=Path, required=True, help="Discovered Edge or Chromium executable")
    parser.add_argument("--screenshots", type=Path, help="Optional directory for local fixture screenshots")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hobl-factory-browser-") as directory:
        root = Path(directory)
        (root / "fixture.ini").write_text("[global]\n")
        repo = Path(__file__).resolve().parents[5]
        app = Factory(repo, root / "data", demo_only=True)
        app.probe()
        attention_run = app.store.create({
            "workload_name": "attention_fixture", "workload_definition": "Fixture-only blocker",
            "scenario_author": "Fixture", "platform": "Windows", "profile": "Fixture DUT",
            "execution_mode": "prepare", "run_type": "Perf", "iterations": 1,
            "runs_per_trigger": 1, "email_enabled": False,
        })
        attention_id = attention_run["id"]
        blocked = {"stage": "execution", "agent": "workload-execute", "status": "blocked",
                   "message": "HOBLweb Poke is missing. Execution cannot continue until the scheduling host is ready."}
        app.bridge(attention_id, "stage", blocked)
        app.agent_update(attention_id, "execution-child", name="workload-execute", status="idle", model="Fixture only")
        app.store.request(attention_id, "form", {
            "agentId": "execution-child", "factoryAgent": "workload-execute",
            "message": "Confirm the scheduling host is ready before the agent continues.",
            "requestedSchema": {"type": "object", "properties": {"confirmation": {"type": "string"}}, "required": ["confirmation"]},
        })
        app.store.update(attention_id, status="idle")
        with app.store.lock:
            app.store.db.executemany(
                "INSERT INTO events(run_id,at,kind,data) VALUES (?,?,?,?)",
                [(attention_id, attention_run["created"], "log", '{"message":"irrelevant diagnostic noise"}')] * 2100,
            )
            app.store.db.commit()
        server = build_server(app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        process, devtools = None, None
        try:
            profile = root / "browser-profile"
            with (root / "browser.log").open("w") as log:
                process = subprocess.Popen([
                    str(args.browser), "--headless", "--disable-gpu", "--no-first-run",
                    "--remote-debugging-port=0", "--user-data-dir=" + str(profile),
                    app.url + "/#key=" + server.bootstrap,
                ], stdout=log, stderr=log)
                marker = profile / "DevToolsActivePort"
                for _ in range(150):
                    if marker.is_file():
                        break
                    time.sleep(0.1)
                port = int(marker.read_text().splitlines()[0])
                for _ in range(150):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json") as response:
                        targets = json.load(response)
                    page = next((t for t in targets if t["type"] == "page" and t["url"].startswith(app.url + "/")), None)
                    if page:
                        break
                    time.sleep(0.1)
                if not page:
                    raise AssertionError("Isolated browser did not open the fixture host page")
                devtools = DevTools(page["webSocketDebuggerUrl"])
                devtools.call("Runtime.enable")
                for _ in range(150):
                    try:
                        if devtools.evaluate("document.readyState === 'complete' && typeof state !== 'undefined'"):
                            break
                    except RuntimeError as error:
                        if "context" not in str(error).lower():
                            raise
                    time.sleep(0.1)
                try:
                    result = devtools.evaluate(CHECK.replace("PROFILE", json.dumps(str(root))).replace("ATTENTION_RUN", json.dumps(attention_id)))
                except AssertionError:
                    print("Frontend diagnostic:", devtools.evaluate("""(async()=>{
                      let syntax;
                      try { new Function(await (await fetch('/app.js')).text()); syntax='valid'; }
                      catch(error) { syntax=String(error); }
                      return {syntax,ready:document.readyState,timing:typeof stageTiming,title:document.title,origin:location.origin,notice:document.querySelector('#notice')?.textContent};
                    })()"""))
                    raise
                print(json.dumps(result, indent=2))
                devtools.call("Page.reload")
                time.sleep(2)
                restored = devtools.evaluate("({run:state.run?.id,count:state.runs.length,pending:state.requests.filter(q=>q.status==='pending').length})")
                if restored["run"] != result["run"] or restored["pending"]:
                    raise AssertionError("Browser refresh lost run history or replayed a question")
                if devtools.errors:
                    raise AssertionError(str(devtools.errors))
                print("Browser refresh/history: passed. JavaScript exceptions: 0.")
                devtools.evaluate(f"(async()=>{{await selectRun({json.dumps(attention_id)});await updateRun();}})()")
                devtools.call("Page.reload")
                time.sleep(2)
                restored = devtools.evaluate("({message:document.querySelector('#issues').textContent, pending:state.requests.filter(q=>q.status==='pending').length})")
                if "HOBLweb Poke is missing" not in restored["message"] or restored["pending"]:
                    raise AssertionError("Refresh lost the blocker reason or replayed the execution question")
                app.bridge(attention_id, "stage", blocked | {"status": "finished"})
                devtools.evaluate("(async()=>{await updateRun();})()")
                if not devtools.evaluate("document.querySelector('#issue-section').hidden"):
                    raise AssertionError("Explicit scoped completion did not clear the issue")
                devtools.call("Page.reload")
                time.sleep(2)
                if not devtools.evaluate("document.querySelector('#issue-section').hidden"):
                    raise AssertionError("Resolved issue returned after reload")
                print("Blocker refresh, answered execution question, and explicit resolution: passed.")
                screenshot_run = devtools.evaluate("""(async()=>{
                  const run=await api('/api/demo',{});
                  await selectRun(run.id);
                  const q=state.requests.find(q=>q.status==='pending');
                  await answer(q.id,{action:'accept',content:{dwell_seconds:45}});
                  return run.id;
                })()""")
                app.store.event(screenshot_run, "stage", {"stage": "specification", "agent": "specgen", "status": "working"})
                devtools.evaluate("(async()=>{await updateRun();})()")
                before_reload = devtools.evaluate("stageTiming(state.run,state.timingEvents,state.requests).specification")
                devtools.call("Page.reload")
                time.sleep(2)
                after_reload = devtools.evaluate("stageTiming(state.run,state.timingEvents,state.requests).specification")
                if after_reload["elapsed"] != before_reload["elapsed"] or after_reload["waiting"] <= before_reload["waiting"]:
                    raise AssertionError("Refresh lost stage timing or counted approval waiting as elapsed work")
                print("Stage timers across refresh: passed; approval waiting remains separate.")
                app.bridge(attention_id, "stage", blocked)
                app.store.request(attention_id, "form", {
                    "agentId": "execution-child",
                    "message": "Confirm the scheduling host is ready before the agent continues.",
                    "requestedSchema": {"type": "object", "properties": {"ready": {"type": "boolean", "title": "Host ready", "default": False}}},
                })
                devtools.evaluate(f"(async()=>{{await selectRun({json.dumps(attention_id)});await updateRun();}})()")
                for theme in ("dark", "light"):
                    devtools.evaluate(f"applyTheme({json.dumps(theme)})")
                    contrast = devtools.evaluate("""(()=>{
                      const css=getComputedStyle(document.documentElement);
                      const luminance=hex=>{
                        const rgb=hex.trim().replace('#','').match(/../g).map(v=>parseInt(v,16)/255)
                          .map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
                        return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;
                      };
                      return ['active','success','waiting','error','neutral'].map(tone=>{
                        const a=luminance(css.getPropertyValue('--status-'+tone));
                        const b=luminance(css.getPropertyValue('--status-'+tone+'-bg'));
                        return {tone,ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
                      });
                    })()""")
                    if any(item["ratio"] < 4.5 for item in contrast):
                        raise AssertionError(f"{theme} status text contrast: {contrast}")
                    for label, width, height in (("desktop", 1440, 1100), ("mobile", 390, 844)):
                        devtools.call("Emulation.setDeviceMetricsOverride", {
                            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
                        })
                        time.sleep(0.2)
                        layout = devtools.evaluate("""({
                          overflow:document.documentElement.scrollWidth>innerWidth,
                          pipeline:document.querySelector('.run-pipeline').getBoundingClientRect().height>0,
                          agents:document.querySelectorAll('.agent-card').length,
                          headerFits:document.querySelector('.top-actions').getBoundingClientRect().right<=innerWidth,
                          currentVisible:(()=>{
                            const box=document.querySelector('.pipeline-step.is-current').getBoundingClientRect();
                            const parent=document.querySelector('.run-pipeline').getBoundingClientRect();
                            return box.left>=parent.left && box.right<=parent.right;
                          })()
                        })""")
                        if layout["overflow"] or not layout["pipeline"] or not layout["headerFits"] or not layout["agents"] or not layout["currentVisible"]:
                            raise AssertionError(f"{theme}/{label}: {layout}")
                        if args.screenshots:
                            args.screenshots.mkdir(parents=True, exist_ok=True)
                            image = devtools.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
                            (args.screenshots / f"{label}-{theme}.png").write_bytes(base64.b64decode(image["data"]))
                print("Desktop/mobile, light/dark: passed. Pipeline visible; no page overflow.")
                devtools.evaluate("""(async()=>{
                  setView("results");
                  await loadResults();
                  const metric={name:"Fixture",unit:"ms",curve:[[0,1],[100,6]],
                    observations:[],P50:3.5,P70:4.5,P90:5.5,validSamples:6,requestedSamples:6};
                  const plot=percentilePlot(metric);
                  const box=document.getElementById("result-analysis");
                  box.hidden=false;
                  box.replaceChildren(node("div",{class:"percentile-grid"},node("article",{class:"percentile-card"},plot)));
                  expandPercentilePlot(metric);
                })()""")
                if devtools.evaluate("document.documentElement.scrollWidth>innerWidth"):
                    raise AssertionError("Percentile plots overflow the mobile viewport")
                if not devtools.evaluate("""(()=>{
                  const dialog=document.querySelector("#percentile-dialog"),rect=dialog.getBoundingClientRect();
                  return dialog.open && rect.left>=0 && rect.right<=innerWidth
                    && rect.top>=0 && rect.bottom<=innerHeight;
                })()"""):
                    raise AssertionError("Enlarged percentile plot does not fit the mobile viewport")
                devtools.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                devtools.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                time.sleep(0.1)
                if devtools.evaluate("!!document.querySelector('#percentile-dialog')"):
                    raise AssertionError("Escape did not close the enlarged percentile plot")
                print("Analysis gating, collected rails/power/performance, percentile plots, duplicate-click protection and mobile chart layout: passed.")
                if devtools.errors:
                    raise AssertionError(str(devtools.errors))
        finally:
            if devtools:
                try:
                    devtools.call("Browser.close")
                except (OSError, RuntimeError):
                    pass
                devtools.close()
            if process:
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    process.wait(timeout=30)
                # Browser helpers can release inherited log handles after the parent exits.
                for _ in range(50):
                    try:
                        (root / "browser.log").unlink(missing_ok=True)
                        break
                    except PermissionError:
                        time.sleep(0.1)
            server.shutdown()
            thread.join()
            server.server_close()
            app.close()
            app.store.close()


if __name__ == "__main__":
    main()
