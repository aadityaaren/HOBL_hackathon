"use strict";

const $ = id => document.getElementById(id);
const state = {
  health: null, runs: [], run: null, requests: [], events: [], cursor: 0,
  view: "runs", starting: false, startRequest: null, submittedAnswers: new Set(),
  questionKey: null, specKey: "", polling: false, inputEpoch: 0, resultsEpoch: 0, selectionEpoch: 0,
  timingEvents: [], historyComplete: false, pipelineKey: "", pipelineFocus: "",
  attentionKey: "",
  analysisKeys: new Map(), analysisSubmitting: new Set(), resultRun: null,
  reuseMode: false, reusableScenarios: [], reuseEpoch: 0,
};
const STAGES = [["inputs", "Inputs"], ["specification", "Specification"], ["generation", "Generation"], ["execution", "Execution"], ["results", "Results"]];
const FACTORY_AGENTS = ["workload-orchestrator", "specgen", "workloadgen", "workload-execute", "dataanalysis"];

function runIssues(run) {
  return Object.values(run.attention || {}).filter(issue => FACTORY_AGENTS.includes(issue.agent) && ["blocked", "failed"].includes(issue.status));
}
function executionOutcome(run) {
  const results = run.results || [];
  if (run.demo || !["run_now", "both"].includes(run.inputs?.execution_mode)
      || results.length !== (run.inputs.runs_per_trigger || 1)
      || results.some(result => !["pass", "fail", "terminated", "skipped"].includes(result.status)
        || result.iterations !== run.inputs.iterations || result.completed_iterations !== result.iterations)) return null;
  return ["fail", "terminated", "skipped"].find(status => results.some(result => result.status === status)) || "pass";
}
function matchingAnalysis(run) {
  const results = run.results || [];
  const ids = run.analysis?.result_ids || (run.analysis?.result_id ? [run.analysis.result_id] : []);
  return ids.length === results.length && results.length === (run.inputs.runs_per_trigger || 1)
    && ids.every((id, index) => id === results[index].id) ? run.analysis : null;
}
function historicalIssue(run, issue) {
  const analysis = matchingAnalysis(run);
  return issue.stage === "results" && issue.status === "blocked" && executionOutcome(run) !== null
    && ["pass", "partial"].includes(analysis?.status) && Boolean(analysis.report);
}
function currentRunIssues(run) {
  return runIssues(run).filter(issue => !historicalIssue(run, issue));
}
function issueStatus(issues) {
  return issues.some(issue => issue.status === "failed") ? "failed" : issues.length ? "blocked" : null;
}
function executionIsRunning(run) {
  if (["finished", "failed", "disconnected", "interrupted"].includes(run.status)
      || ["finished", "failed", "blocked"].includes(run.stage_status?.execution)
      || runIssues(run).some(issue => issue.stage === "execution")) return false;
  return run.stage_status?.execution === "working"
    || (run.device?.source && ["running", "active", "working"].includes(run.device.status))
    || (run.execution_progress || []).some(p => p.source && ["running", "active", "working"].includes(p.status));
}
function runStatus(run) {
  const running = executionIsRunning(run);
  const issues = currentRunIssues(run).filter(issue => !(running && issue.stage === "results" && issue.status === "blocked"));
  const status = issueStatus(issues);
  if (status === "failed") return status;
  if (["needs_input", "awaiting_approval"].includes(run.status)) return run.status;
  const outcome = executionOutcome(run);
  if (outcome) return status || outcome;
  if (["failed", "disconnected", "interrupted"].includes(run.status)) return run.status;
  return status || (running ? "running" : run.status);
}
function canonicalAgent(run, id) {
  if (FACTORY_AGENTS.includes(id)) return id;
  const name = run.agents?.[id]?.name;
  return FACTORY_AGENTS.includes(name) ? name : FACTORY_AGENTS.find(name => run.agents?.[name]?.runtime_agent_id === id) || id;
}
function questionAgent(q) {
  return q.data?.factoryAgent || canonicalAgent(state.run, q.origin);
}

function statusTone(value) {
  const status = String(value || "").toLowerCase().replaceAll("_", " ");
  if (["failed", "fail", "terminated", "disconnected", "interrupted", "error"].includes(status)) return "error";
  if (["needs input", "awaiting approval", "blocked", "waiting for user", "waiting for you", "changes requested", "approval required"].includes(status)) return "waiting";
  if (["finished", "pass", "approved", "completed", "analysis ready", "reused"].includes(status)) return "success";
  if (["running", "active", "working", "starting", "queued", "connected", "ready", "waiting for child", "checking"].includes(status)) return "active";
  return "neutral";
}

function timingEvent(event) {
  if (event.kind === "stage") return {...event, data: {stage: event.data.stage, status: event.data.status}};
  if (["inputs.confirmed", "prompt.completed", "user.message", "runtime.error"].includes(event.kind)) return {...event, data: {}};
  if (["request.created", "request.answered"].includes(event.kind)) return {...event, data: {id: event.data.id}};
  return null;
}

function stageTiming(run, events, requests, clock = Date.now()) {
  const time = value => {
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed : null;
  };
  const stages = Object.fromEntries(STAGES.map(([id]) => [id, {elapsed: 0, waiting: 0, visited: false, status: "not_started", partial: false}]));
  const waits = new Map(), intervals = [];
  let current = null, start = null, stopped = false;
  const close = end => {
    if (current && start != null && end >= start) intervals.push({stage: current, start, end});
    start = null;
  };
  const created = time(run.created);
  if (created != null) {
    current = "inputs"; start = created;
    stages.inputs.visited = true; stages.inputs.status = "working";
  }
  const ordered = events.map(e => ({...e, time: time(e.at)})).filter(e => e.time != null);
  for (const e of ordered) {
    const d = e.data;
    if (e.kind === "stage" && stages[d.stage]) {
      if (current !== d.stage) {
        close(e.time);
        if (current && stages[current].status === "working") stages[current].status = "ended";
        current = d.stage; start = e.time;
      } else if (start == null && d.status === "working") start = e.time;
      stages[current].visited = true;
      stages[current].status = d.status;
      stopped = false;
      if (["finished", "failed"].includes(d.status)) close(e.time);
    } else if (e.kind === "request.created") {
      waits.set(d.id, {start: e.time, end: null});
    } else if (e.kind === "request.answered") {
      if (waits.has(d.id)) waits.get(d.id).end = e.time;
    } else if (e.kind === "runtime.error") {
      close(e.time); stopped = true;
    } else if (e.kind === "user.message" && current && start == null && !stopped) {
      start = e.time;
    }
  }
  for (const q of requests) {
    if (!waits.has(q.id) && time(q.created) != null) {
      waits.set(q.id, {start: time(q.created), end: q.status === "pending" ? null : time(q.updated)});
      if (q.status !== "pending" && !q.updated) Object.values(stages).forEach(s => { s.partial = true; });
    }
  }
  const terminal = ["finished", "failed", "interrupted", "disconnected"].includes(run.status);
  const settled = run.status === "idle" && !requests.some(q => q.status === "pending");
  if (start != null) {
    let end = clock;
    if (terminal || settled) {
      const completion = ordered.filter(e => ["runtime.error", "prompt.completed"].includes(e.kind) && e.time >= start).at(-1);
      end = completion?.time ?? time(run.updated);
      if (!completion && current) stages[current].partial = true;
    }
    if (end != null) close(Math.min(clock, end));
  }
  const merged = [];
  for (const w of [...waits.values()].sort((a, b) => a.start - b.start)) {
    const end = Math.min(clock, w.end ?? clock);
    if (end < w.start) continue;
    const last = merged.at(-1);
    if (last && last.end >= w.start) last.end = Math.max(last.end, end);
    else merged.push({start: w.start, end});
  }
  for (const interval of intervals) {
    const s = stages[interval.stage];
    const waiting = merged.reduce((sum, w) => sum + Math.max(0, Math.min(interval.end, w.end) - Math.max(interval.start, w.start)), 0);
    s.waiting += waiting;
    s.elapsed += interval.end - interval.start - waiting;
  }
  // The reported stage may have no start event in older or fixture histories.
  if (stages[run.stage] && current !== run.stage) {
    if (current) stages[current].partial = true;
    stages[run.stage].partial = true;
  }
  return stages;
}

function duration(milliseconds) {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  const h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`
    : `${m}m ${String(s).padStart(2, "0")}s`;
}

function renderPipeline() {
  if (!state.run?.inputs) return;
  const r = state.run, timing = stageTiming(r, state.timingEvents, state.requests);
  const pending = state.requests.some(q => q.status === "pending");
  const labels = STAGES.map(([id]) => {
    const s = timing[id];
    if (r.reuse && ["specification", "generation"].includes(id)) return "reused";
    const issue = issueStatus(currentRunIssues(r).filter(issue => issue.stage === id));
    if (issue) return issue;
    const outcome = executionOutcome(r), analysis = matchingAnalysis(r);
    if (id === "execution" && outcome) return "finished";
    if (id === "results" && outcome && analysis?.report
        && ["pass", "partial"].includes(analysis.status)) return "finished";
    if (id === r.stage) {
      if (["failed", "disconnected", "interrupted"].includes(r.status)) return r.status;
      if (s.status === "failed") return "failed";
      if (pending) return "waiting for you";
      if (s.status === "finished" || r.status === "finished") return "finished";
      if (s.status === "blocked" || r.status === "blocked") return "blocked";
      return r.status === "idle" ? "idle" : "working";
    }
    return s.partial && s.status === "working" ? "not_reported" : s.status;
  });
  const key = JSON.stringify([r.id, r.stage, labels]);
  if (key !== state.pipelineKey) {
    state.pipelineKey = key;
    $("pipeline").replaceChildren(...STAGES.map(([id, title], index) => {
      const label = labels[index], tone = statusTone(label), current = r.stage === id;
      return node("li", {
        class: `pipeline-step tone-${tone} ${current ? "is-current" : ""}`,
        "aria-current": current ? "step" : null, "data-stage": id,
      }, node("span", {class: "step-number", "aria-hidden": "true"}, label === "finished" ? "\u2713" : index + 1),
      node("div", {class: "step-content"}, id === "results"
        ? button(title, openRunResults, "link-button") : node("strong", {}, title),
        node("span", {class: "step-state"}, `${current ? "Current \u00b7 " : ""}${label.replaceAll("_", " ")}`),
        node("span", {class: "step-time", "data-stage-time": id}),
        node("span", {class: "step-wait", "data-stage-wait": id})));
    }));
  }
  const focus = `${r.id}:${r.stage}`;
  if (state.pipelineFocus !== focus && !$("view-workspace").hidden) {
    const active = document.querySelector('.pipeline-step[aria-current="step"]');
    const container = $("pipeline").parentElement;
    if (active) {
      const box = active.getBoundingClientRect(), viewport = container.getBoundingClientRect();
      container.scrollLeft += box.left - viewport.left - 14;
    }
    state.pipelineFocus = focus;
  }
  for (const [id] of STAGES) {
    const s = timing[id], available = state.historyComplete && s.visited && !s.partial;
    const elapsed = document.querySelector(`[data-stage-time="${id}"]`);
    const wait = document.querySelector(`[data-stage-wait="${id}"]`);
    elapsed.textContent = r.reuse && ["specification", "generation"].includes(id) ? "Existing scenario"
      : !state.historyComplete ? "Loading timing..." : available ? `Elapsed ${duration(s.elapsed)}` : s.visited || id === r.stage ? "Timing unavailable" : "\u2014";
    elapsed.title = "Wall-clock stage time excluding explicit questions and approval waits; not model compute time.";
    wait.textContent = available && (s.waiting > 0 || (id === r.stage && pending)) ? `Waiting for you ${duration(s.waiting)}` : "";
    wait.hidden = !wait.textContent;
  }
}

function node(tag, attrs = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else if (key === "class") element.className = value;
    else if (key === "text") element.textContent = value;
    else if (value !== false && value != null) element.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child != null) element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}
function button(text, action, kind = "quiet") {
  return node("button", {type: "button", class: kind, onclick: () => safe(action)}, text);
}
function notice(text = "") {
  $("notice").replaceChildren(...(text ? [node("span", {}, text), button("Dismiss", () => notice())] : []));
  $("notice").hidden = !text;
}
async function safe(action) {
  try { await action(); } catch (error) { notice(error.message || String(error)); }
}
async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST", credentials: "same-origin",
    headers: body === undefined ? {} : {"Content-Type": "application/json", "X-Factory-Request": "1"},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error || `Request failed (${response.status})`), {status: response.status});
  return result;
}
function badge(text) {
  return node("span", {class: `badge tone-${statusTone(text)} ${String(text).replace(/[^a-z_]/g, "")}`}, text.replaceAll("_", " "));
}
function formatTime(value) { return value ? new Date(value).toLocaleString() : "Not reported"; }
function definition(items) {
  return node("dl", {class: "definition"}, items.map(([name, value]) => [
    node("dt", {}, name), node("dd", {}, value == null || value === "" ? "Not reported" : String(value)),
  ]));
}
function table(headers, rows, cls = "") {
  return node("div", {class: "table-scroll"}, node("table", {class: cls},
    node("thead", {}, node("tr", {}, headers.map(h => node("th", {scope: "col"}, h)))),
    node("tbody", {}, rows.map(row => node("tr", {}, row.map(cell => node("td", {}, cell))))),
  ));
}
function empty(title, detail) {
  return node("div", {class: "empty"}, node("h3", {}, title), node("p", {}, detail));
}
function setView(view) {
  if (state.view !== view) notice();
  state.view = view;
  document.querySelectorAll(".view").forEach(v => { v.hidden = v.id !== `view-${view}`; });
  document.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("active", b.dataset.view === view));
  const reusing = view === "new" && state.reuseMode;
  $("reuse-scenario-nav").classList.toggle("active", reusing);
  if (reusing) document.querySelectorAll('[data-view="new"]').forEach(b => b.classList.remove("active"));
  $("breadcrumb").textContent = reusing ? "Reuse scenario"
    : {runs: "Runs", new: "New run", workspace: "Run workspace", results: "Results analysis", settings: "Environment"}[view];
  if (view === "results") safe(loadResults);
  if (view === "workspace") renderPipeline();
}
function openRunResults() {
  $("result-run").value = state.run.id;
  setView("results");
}
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const action = `Switch to ${theme === "dark" ? "light" : "dark"} theme`;
  $("theme").title = action;
  $("theme").setAttribute("aria-label", action);
}
function download(name, text, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], {type}));
  const a = node("a", {href: url, download: name});
  a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function health() {
  state.health = await api("/api/health");
  const h = state.health;
  $("connection").replaceChildren(badge(h.demo_only ? "Fixture mode" : h.probe.status));
  $("new-environment").replaceChildren(
    node("p", {}, h.demo_only ? "Demo mode. Real factory starts are disabled." : h.probe.message),
  );
  $("environment").replaceChildren(
    definition([["Working directory", h.repo], ["Agency executable", h.agency || "Not found on PATH"],
      ["Checkout commit", h.checkout.commit], ["Checkout references", h.checkout.references],
      ["Protocol check", h.probe.message], ["Engine", h.probe.agentInfo?.version],
      ["Local host timezone", h.timezone.join(" / ")], ["Process context", h.host_context]]),
    node("h2", {}, "Repository agents"),
    ...Object.entries(h.agents).map(([name, present]) => node("p", {}, badge(present ? "ready" : "failed"), " ", name)),
    node("p", {class: "muted"}, "No prompt is sent on startup. Agency readiness does not mean a device is ready."),
  );
  if (!$("profiles-dir").value && h.profiles_dir) $("profiles-dir").value = h.profiles_dir;
}

async function refreshRuns() {
  state.runs = await api("/api/runs");
  $("run-count").textContent = state.runs.length;
  const running = state.runs.filter(r => ["working", "starting"].includes(r.status)).length;
  const attention = state.runs.filter(r => ["needs_input", "awaiting_approval", "blocked", "failed", "disconnected", "interrupted"].includes(runStatus(r))).length;
  $("overview").replaceChildren(...[
    ["Factory runs", state.runs.length], ["Agent working", running],
    ["Need attention", attention], ["Fixture runs", state.runs.filter(r => r.demo).length],
  ].map(([label, count]) => node("div", {class: "stat"}, node("div", {class: "label"}, label), node("div", {class: "value"}, count))));
  renderRuns();
  const selected = $("result-run").value || state.run?.id || "";
  $("result-run").replaceChildren(node("option", {value: ""}, "Select a run"),
    ...state.runs.map(r => node("option", {value: r.id}, `${r.inputs.workload_name}${r.demo ? " [FIXTURE]" : ""} / ${r.inputs.profile} / ${formatTime(r.created)}`)));
  $("result-run").value = selected;
}
function renderRuns() {
  const filter = $("run-filter").value.toLowerCase();
  const runs = state.runs.filter(r => `${r.inputs.workload_name} ${r.inputs.profile} ${runStatus(r)}`.toLowerCase().includes(filter));
  $("runs-list").replaceChildren(runs.length ? table(
    ["Workload", "DUT profile", "Agent / stage", "Status", "Mode", "Started", ""],
    runs.map(r => [
      node("strong", {}, r.inputs.workload_name, r.demo ? " [FIXTURE]" : ""), r.inputs.profile,
      `${Object.entries(r.agents).filter(([, a]) => a.status === "working").map(([a]) => a).join(", ") || "No active agent"} / ${r.stage}`,
      badge(runStatus(r)), r.inputs.execution_mode, formatTime(r.created),
      button("Open run", () => selectRun(r.id)),
    ]),
  ) : empty("Your control room is ready", "Create a factory run, or explore the safe fixture flow."));
}
async function selectRun(id, workspace = true) {
  const selection = ++state.selectionEpoch;
  while (state.polling) await new Promise(resolve => setTimeout(resolve, 10));
  if (selection !== state.selectionEpoch) return;
  state.run = {id}; state.events = []; state.cursor = 0;
  state.timingEvents = []; state.historyComplete = false; state.pipelineKey = ""; state.pipelineFocus = "";
  state.questionKey = null; state.specKey = ""; state.attentionKey = "";
  localStorage.setItem("factoryRun", id);
  await updateRun();
  if (selection !== state.selectionEpoch) return;
  notice();
  if (workspace) setView("workspace");
}
async function updateRun() {
  if (!state.run || state.polling) return;
  state.polling = true;
  const id = state.run.id;
  try {
    for (let page = 0; page < 10; page++) {
      const data = await api(`/api/run?id=${encodeURIComponent(id)}&after=${state.cursor}`);
      if (state.run?.id !== id) return;
      state.run = data.run; state.requests = data.requests;
      state.events.push(...data.events);
      state.timingEvents.push(...data.events.map(timingEvent).filter(Boolean));
      if (data.events.length) state.cursor = data.events.at(-1).seq;
      state.historyComplete = data.events.length < 200;
      if (state.historyComplete) break;
    }
    if (state.events.length > 2000) state.events.splice(0, state.events.length - 2000);
    renderWorkspace();
  } finally { state.polling = false; }
}

function renderWorkspace() {
  const r = state.run;
  const issues = currentRunIssues(r);
  $("run-title").textContent = r.inputs.workload_name;
  $("run-label").textContent = r.demo ? "DEMO RUN" : "FACTORY RUN";
  $("run-subtitle").textContent = `${r.inputs.profile} / ${r.inputs.run_type} / ${r.inputs.execution_mode}`;
  $("run-status").replaceChildren(badge(runStatus(r)));
  $("reuse-scenario-run").hidden = r.demo || !r.results.length
    || (r.stage_status?.generation !== "finished" && !r.reuse);
  $("stop").hidden = r.demo || ["interrupted", "disconnected", "failed"].includes(r.status);
  renderPipeline();
  renderAttention(r, issues);
  const pending = state.requests.filter(q => q.status === "pending" && q.kind !== "spec");
  const waiting = new Set(pending.flatMap(q => [q.origin, questionAgent(q)]));
  const agentStatus = (name, agent) => issueStatus(issues.filter(issue => issue.agent === canonicalAgent(r, name)))
    || (waiting.has(name) || waiting.has(agent.name) ? "waiting for you" : agent.status);
  const activeStates = new Set(["starting", "queued", "working", "blocked", "waiting for child", "waiting for user", "needs input", "awaiting approval"]);
  const terminal = ["finished", "failed", "interrupted", "disconnected"].includes(r.status) && r.analysis?.status !== "working";
  let active = terminal ? [] : Object.entries(r.agents).filter(([name, a]) =>
    waiting.has(name) || waiting.has(a.name) || issueStatus(issues.filter(issue => issue.agent === canonicalAgent(r, name)))
      || activeStates.has(String(a.status || "").replaceAll("_", " ")));
  const runtimeNames = new Set(active.map(([, a]) => a.name).filter(Boolean));
  active = active.filter(([name]) => !runtimeNames.has(name));
  $("agent-section").hidden = !active.length;
  $("agent-list").replaceChildren(...active.map(([name, a]) => node("article", {
    class: "agent-card", "data-agent": name, title: `${name} / Last reported ${formatTime(a.updated)}`,
  }, node("div", {class: "agent-identity"}, node("strong", {}, a.name || agentName(name)),
    node("span", {class: "agent-model"}, a.model || "Model not reported")),
  node("span", {class: `agent-state tone-${statusTone(agentStatus(name, a))}`}, (agentStatus(name, a) || "Unknown").replaceAll("_", " ")))));
  $("question-section").hidden = !pending.length;
  const qkey = pending.map(q => q.id).join(",");
  if (qkey !== state.questionKey) {
    state.questionKey = qkey;
    $("questions").replaceChildren(...pending.map(questionCard));
  }
  for (const q of pending) {
    const heading = document.querySelector(`[data-request="${CSS.escape(q.id)}"] .eyebrow`);
    if (heading) heading.textContent = `INPUT REQUIRED / ${agentName(questionAgent(q) || "Agent")}`;
  }
  const specs = state.requests.filter(q => q.kind === "spec");
  const skey = specs.map(q => q.id + q.status).join(",") + JSON.stringify(r.approved_spec);
  if (skey !== state.specKey) {
    state.specKey = skey;
    renderSpec(specs.at(-1));
  }
  const feedback = $("run-feedback");
  feedback.hidden = Boolean(executionOutcome(r))
    || (!["disconnected", "interrupted"].includes(r.status) && !(r.status === "failed" && !issues.length));
  feedback.textContent = r.status === "interrupted" ? "Agent session stopped. Remote work and schedules were not cancelled."
    : r.status === "disconnected" ? "Agency disconnected. Work has not been restarted."
    : "The agent session failed without reporting a reason. Check the Environment page before starting another run.";
  const needsSpec = specs.at(-1)?.status === "pending";
  $("run-calm").hidden = issues.length > 0 || pending.length > 0 || needsSpec || !feedback.hidden;
  $("run-calm").textContent = executionOutcome(r) === "pass" ? "All requested workload iterations passed. Open results analysis to review the report."
    : executionOutcome(r) ? "Execution completed with non-passing results. Open results analysis for the recorded outcomes."
    : r.status === "finished" ? "Agent work finished."
    : r.status === "idle" ? "Agent idle. No question is waiting for your answer."
    : "No action needed. Questions and spec approval will appear here.";
  $("open-results").hidden = !(r.results || []).length && !["execution", "results"].includes(r.stage);
  if (state.resultRun?.id === r.id) {
    state.resultRun = r;
    renderResultAnalysis($("result-analysis"), r);
  }
}

function analysisReason(run, results) {
  if (run.demo || !["run_now", "both"].includes(run.inputs.execution_mode)) return "No workload was executed in this mode.";
  if (results.length !== (run.inputs.runs_per_trigger || 1)) return `Expected ${run.inputs.runs_per_trigger || 1} reported trigger results; found ${results.length}.`;
  if (results.some(result => !["pass", "fail", "terminated", "skipped"].includes(result.status)
      || result.iterations !== run.inputs.iterations || result.completed_iterations !== result.iterations)) return "Not all requested trigger iterations have completed.";
  if (results.some(result => !result.tools.some(t => ["power_light", "perf_utc"].includes(t)))) return "Each trigger needs collected power_light or perf_utc measurements.";
  return null;
}

function renderExecutionProgress(run) {
  const observations = run.execution_progress || [];
  const device = run.device;
  if (!observations.length && !device?.source && !executionIsRunning(run)) return null;
  const running = executionIsRunning(run);
  const section = node("section", {"aria-label": "Execution progress"},
    node("div", {class: "panel-title"}, node("h3", {}, "Execution progress"),
      badge(running ? "Running" : "Last reported progress")));
  if (!observations.length && device?.source) {
    section.append(node("p", {}, `Cycle: ${device.cycle || "Not reported"} / Plan: ${device.plan_id || "Not reported"} / ${device.status}`),
      node("p", {}, `Core iterations (reported): ${device.iterations || "Not reported"}`),
      node("p", {class: "small"}, `Last reported ${formatTime(device.at)} / Source: ${device.source}`));
  }
  for (const observed of observations) {
    const invocation = (run.results || []).find(r => r.id === observed.id);
    const terminal = invocation || ["pass", "fail", "terminated", "skipped"].includes(observed.status);
    const states = new Map(observed.iteration_statuses.map(item => [item.iteration, item]));
    const rows = Array.from({length: observed.total_iterations}, (_, index) => {
      const number = index + 1, item = states.get(number);
      let label = item?.status || "Not reported";
      if (item && ["running", "queued"].includes(item.status)) {
        if (terminal) label = "Not reported at completion";
        else if (!running) label = `Last reported ${item.status}`;
      }
      return [number, badge(label), formatTime(item?.at)];
    });
    section.append(node("h4", {}, `Cycle ${observed.cycle || "not reported"} / Plan ${observed.plan_id} / Scenario ${observed.scenario_id}`),
      node("p", {class: "small"}, `Invocation: ${invocation?.status || observed.status} / Last reported ${formatTime(observed.at)} / Source: ${observed.source}`),
      table(["Core iteration", "Status", "Last reported"], rows));
  }
  const identified = observations.some(p => !(run.results || []).some(r => r.id === p.id)
    && !["pass", "fail", "terminated", "skipped"].includes(p.status)
    && p.iteration_statuses.some(item => item.status === "running"));
  if (running && !identified) section.append(node("p", {class: "muted"}, "Current running iteration not reported. Completed counts do not identify the next running iteration."));
  if (!running && ["disconnected", "interrupted"].includes(run.status)) {
    section.append(node("p", {class: "fixture-banner"}, "The agent is disconnected; this is the last reported progress, not live device telemetry."));
  }
  return section;
}

async function analyseResult(runId) {
  if (state.analysisSubmitting.has(runId)) return;
  state.analysisSubmitting.add(runId);
  try {
    const analysis = await api("/api/analyse", {run_id: runId});
    notice();
    if (state.run?.id === runId) {
      state.run.analysis = analysis;
    }
    if (state.resultRun?.id === runId) {
      state.resultRun.analysis = analysis;
      renderResultAnalysis($("result-analysis"), state.resultRun);
    }
  } catch (error) {
    notice(error.status ? error.message : "Analysis startup could not be confirmed. Refresh this run before retrying; no workload rerun was requested.");
  } finally {
    state.analysisSubmitting.delete(runId);
  }
}

function renderResultAnalysis(target, run) {
  const results = run.results || [];
  target.hidden = !results.length && !["execution", "results"].includes(run.stage);
  if (target.hidden) return;
  const analysis = matchingAnalysis(run);
  const analysisMatches = Boolean(analysis);
  const reason = analysisReason(run, results);
  const key = JSON.stringify([run.id, results, reason, run.analysis, run.status,
    run.device, run.execution_progress, run.stage_status, run.attention]);
  if (state.analysisKeys.get(target.id) === key) return;
  state.analysisKeys.set(target.id, key);
  const action = button(analysis?.status === "working" ? "Analysing..." : "Analyse",
    () => analyseResult(run.id), "primary");
  action.disabled = Boolean(reason) || run.analysis?.status === "working";
  action.title = reason || "Analyse all recorded triggers using the dataanalysis agent; do not rerun the workload.";
  const expectedTriggers = run.inputs.runs_per_trigger || 1;
  const completedTriggers = results.filter(result => ["pass", "fail", "terminated", "skipped"].includes(result.status)
    && result.iterations === run.inputs.iterations && result.completed_iterations === result.iterations).length;
  const completed = results.length === expectedTriggers && completedTriggers === expectedTriggers;
  const reportedIterations = results.reduce((total, result) => total + result.completed_iterations, 0);
  const summary = node("section", {"aria-label": "Execution summary", class: "execution-summary"},
    node("div", {class: "panel-title"}, node("div", {class: "inline"},
      node("h2", {}, "Execution summary"), badge(completed ? "Completed" : executionIsRunning(run) ? "Running" : "Incomplete")), action),
    node("div", {class: "result-stats"},
      [["Triggers completed", `${completedTriggers}/${expectedTriggers}`],
        ["Iterations reported", `${reportedIterations}/${expectedTriggers * run.inputs.iterations}`],
        ["Triggers passed", `${results.filter(result => result.status === "pass").length}/${expectedTriggers}`]]
        .map(([label, value]) => node("div", {class: "result-stat"},
          node("span", {class: "muted"}, label), node("strong", {}, value)))));
  const progress = renderExecutionProgress(run);
  let firstIteration = 1;
  const triggerRows = results.map((result, index) => {
    const lastIteration = firstIteration + result.iterations - 1;
    const iterations = firstIteration === lastIteration ? `it${firstIteration}` : `it${firstIteration}-it${lastIteration}`;
    firstIteration = lastIteration + 1;
    return [index + 1, result.plan_id, result.scenario_id,
      `${result.completed_iterations}/${result.iterations}`, iterations, badge(result.status)];
  });
  target.replaceChildren(summary);
  if (reason) target.append(node("p", {class: "muted"}, reason));
  if (!completed && progress) target.append(progress);
  if (results.length) target.append(node("details", {class: "result-details", "aria-label": "Plans and iterations"},
    node("summary", {}, `Plans and iterations (${results.length} ${results.length === 1 ? "trigger" : "triggers"})`),
    table(["Trigger", "Plan ID", "Scenario ID", "Completed", "Analysis iterations", "Status"], triggerRows)));
  const reportingDetails = node("details", {class: "result-details"},
    node("summary", {}, "Execution evidence and reporting details"));
  if (completed && progress) reportingDetails.append(progress);
  for (const issue of runIssues(run).filter(issue => ["execution", "results"].includes(issue.stage))) {
    const message = node("p", {class: "fixture-banner", role: "status"},
      `${issue.stage === "results" ? "Results reporting" : "Execution"} ${issue.status}: ${issue.message}`);
    if (historicalIssue(run, issue)) {
      reportingDetails.firstElementChild.textContent = "Execution evidence and earlier reporting issue";
      reportingDetails.append(message);
    } else target.append(message);
  }
  if (reportingDetails.childElementCount > 1) target.append(reportingDetails);
  if (run.analysis && !analysisMatches) {
    target.append(node("p", {class: "fixture-banner"},
      "The saved analysis covers a different trigger selection. Analyse this run again to include all recorded triggers."));
  }
  if (analysis) {
    if (analysis.status === "pass" && analysis.report) {
      target.append(node("div", {class: "analysis-state", role: "status"}, badge("Analysis ready")));
    } else {
      target.append(node("p", {class: analysis.status === "blocked" ? "fixture-banner" : "muted", role: "status"},
        `${analysis.status === "working" ? "Analysis in progress" : analysis.status === "partial" ? "Analysis needs review" : "Analysis blocked"}: ${analysis.message}`));
    }
    if (["needs_input", "awaiting_approval"].includes(run.status)) {
      target.append(button("Answer analysis question", () => selectRun(run.id)));
    }
    if (analysis.report) renderAnalysisReport(target, analysis, run.id);
  }
  if (!results.length) target.append(node("p", {class: "muted"},
    executionIsRunning(run) ? "Execution is still running. Completed invocations will appear here when reported."
      : "The execution agent must report the actual invocation identity and result folder before analysis. No newest-folder selection is performed."));
}

function metricValue(value) {
  return value == null ? "Unavailable" : Number(value).toLocaleString(undefined, {maximumFractionDigits: 3});
}

function renderAnalysisReport(target, analysis, runId) {
  const report = analysis.report;
  const showPercentiles = report.counts.requested >= 5;
  target.append(node("p", {class: "small"},
    `Report coverage: ${report.counts.completed}/${report.counts.requested} iterations analysed; ${report.counts.passed} passed.`));
  target.append(node("div", {class: "actions"}, (analysis.artifacts || []).map(a => node("a", {
    href: `/api/artifact?run_id=${encodeURIComponent(runId)}&id=${encodeURIComponent(a.id)}&download=1`,
    class: "analysis-download",
  }, a.path.split(/[\\/]/).at(-1)))));
  const metrics = (report.metrics || (report.charts.length ? report.charts : report.majorMetrics || []))
    .filter(m => m.values?.some(value => Number.isFinite(value)));
  const groups = [...new Set(["Power rails", "Power calculations", "Performance metrics", ...metrics.map(m => m.group)])];
  const headers = ["Metric", ...Array.from({length: report.counts.requested}, (_, index) => `it${index + 1}`),
    ...(showPercentiles ? ["P50", "P70", "P90", "CoV", "Valid n/N"] : [])];
  for (const group of groups) {
    const collected = metrics.filter(m => m.group === group);
    if (!collected.length) continue;
    const rows = collected.map(m => [
      `${m.name} (${m.unit})`,
      ...Array.from({length: report.counts.requested}, (_, index) =>
        m.values[index] == null ? "" : metricValue(m.values[index])),
      ...(showPercentiles ? [
        ...["P50", "P70", "P90"].map(p => metricValue(m[p])),
        m.CoV == null ? "Unavailable" : `${metricValue(m.CoV * 100)}%`,
        `${m.validSamples}/${m.requestedSamples}`,
      ] : []),
    ]);
    target.append(node("section", {"data-metric-group": group}, node("h3", {}, group), table(headers, rows)));
  }
  if (!metrics.length) target.append(node("p", {class: "muted"}, "No collected metric values in this report."));
  for (const issue of report.issues) target.append(node("p", {class: "fixture-banner"}, issue));
  if (!showPercentiles) {
    target.append(node("p", {class: "small"}, "Per-iteration values only. Percentile plots are shown for 5 or more iterations."));
    return;
  }
  const percentileSection = node("section", {"aria-label": "Percentile plots"}, node("h3", {}, "Percentile plots"));
  for (const group of groups) {
    const plots = node("div", {class: "percentile-grid"});
    for (const metric of report.charts.filter(m => m.group === group && m.values.some(value => Number.isFinite(value)))) {
      const expand = button("", () => expandPercentilePlot(metric), "plot-expand");
      expand.setAttribute("aria-label", `Enlarge ${metric.name} percentile plot`);
      expand.title = "Open a larger plot";
      expand.append(percentilePlot(metric), node("span", {class: "plot-expand-hint"}, "Click to enlarge"));
      plots.append(node("article", {class: "percentile-card", "data-metric": metric.name},
        node("h3", {}, metric.name), node("p", {class: "small"},
          `${metric.unit} / n=${metric.validSamples}/${metric.requestedSamples}`), expand));
    }
    if (plots.childElementCount) percentileSection.append(node("div", {"data-plot-group": group},
      node("h4", {}, group), plots));
  }
  if (percentileSection.querySelector(".percentile-card")) {
    percentileSection.append(node("p", {class: "small"}, "Raw observations are retained; red points are 1.5 x IQR outliers. P50, P70 and P90 use inclusive linear interpolation."));
    target.append(percentileSection);
  }
}

function expandPercentilePlot(metric) {
  if ($("percentile-dialog")) return;
  const dialog = node("dialog", {id: "percentile-dialog", class: "percentile-dialog",
    "aria-label": `${metric.name} percentile plot`, onclose: () => dialog.remove()},
  node("div", {class: "panel-title"}, node("h2", {}, metric.name),
    button("Close", () => dialog.close())),
  node("p", {class: "small"}, `${metric.unit} / n=${metric.validSamples}/${metric.requestedSamples}`),
  percentilePlot(metric));
  document.body.append(dialog);
  dialog.showModal();
}

function percentilePlot(metric) {
  if (!metric.curve.length) return node("p", {class: "muted"}, "No valid measurements; no curve generated.");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 520 280");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${metric.name}: percentile distribution in ${metric.unit}`);
  const add = (tag, attributes, text) => {
    const item = document.createElementNS(svg.namespaceURI, tag);
    for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, String(value));
    if (text != null) item.textContent = text;
    svg.append(item);
    return item;
  };
  const values = metric.curve.map(p => p[1]);
  let low = Math.min(...values), high = Math.max(...values);
  const padding = Math.max((high - low) * 0.12, Math.abs(high) * 0.02, 0.001);
  low -= padding; high += padding;
  const x = p => 65 + p * 4.1, y = value => 225 - (value - low) / (high - low) * 190;
  for (const p of [0, 25, 50, 70, 90, 100]) {
    add("line", {x1: x(p), x2: x(p), y1: 35, y2: 225, class: "plot-grid"});
    add("text", {x: x(p), y: 245, "text-anchor": "middle"}, p);
  }
  for (let i = 0; i <= 4; i++) {
    const value = low + (high - low) * i / 4;
    add("text", {x: 58, y: y(value) + 4, "text-anchor": "end"}, metricValue(value));
  }
  add("polyline", {points: metric.curve.map(([p, value]) => `${x(p)},${y(value)}`).join(" "),
    class: "plot-curve", fill: "none"});
  for (const observation of metric.observations) add("circle", {
    cx: x(observation.percentile), cy: y(observation.value), r: observation.outlier ? 5 : 3,
    class: observation.outlier ? "plot-outlier" : "plot-observation",
  });
  for (const p of [50, 70, 90]) {
    add("circle", {cx: x(p), cy: y(metric[`P${p}`]), r: 5, class: "plot-marker"});
    add("text", {x: 65 + (p === 50 ? 0 : p === 70 ? 140 : 280), y: 18},
      `P${p}: ${metricValue(metric[`P${p}`])}`);
  }
  add("text", {x: 270, y: 272, "text-anchor": "middle"}, `Percentile / ${metric.unit}`);
  return svg;
}

function renderAttention(run, issues) {
  const section = $("issue-section");
  section.hidden = !issues.length;
  const earlier = runIssues(run).filter(issue => historicalIssue(run, issue));
  const endedSession = executionOutcome(run) && ["failed", "disconnected", "interrupted"].includes(run.status);
  const key = JSON.stringify([run.id, issues, earlier, endedSession, run.status]);
  if (key === state.attentionKey) return;
  state.attentionKey = key;
  $("issues").replaceChildren(...issues.map(issue => {
    const message = String(issue.message || `The agent reported ${issue.status} without providing a reason.`);
    const stage = STAGES.find(([id]) => id === issue.stage)?.[1] || "Stage not reported";
    return node("article", {
      class: `attention-card tone-${statusTone(issue.status)}`, "data-issue": issue.id,
      title: `Reported ${formatTime(issue.at)}`,
    }, node("div", {class: "attention-heading"},
      node("h3", {}, `${issue.source === "runtime.error" ? "Agency session" : agentName(issue.agent)} / ${stage}`),
      badge(issue.status)),
    node("p", {class: "attention-message"}, message.slice(0, 4000)),
    issue.truncated || message.length > 4000 ? node("small", {}, "Message truncated; full report retained in diagnostics.") : null);
  }));
  $("run-history").hidden = !earlier.length && !endedSession;
  $("run-history-messages").replaceChildren(
    ...(endedSession ? [node("p", {class: "muted"},
      `The agent session is ${run.status}. This does not change the recorded workload outcome.`)] : []),
    ...earlier.map(issue => node("p", {class: "small"},
      node("strong", {}, "Earlier Results reporting issue: "), issue.message)));
}

function agentName(name) {
  return /^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(name) ? "Agent (name not reported)" : name;
}

function fieldControl(name, schema, value) {
  const choices = schema.oneOf || (schema.enum || []).map(v => ({const: v, title: v}));
  let control;
  if (schema.type === "boolean") {
    control = node("select", {name}, node("option", {value: "true"}, "Yes"), node("option", {value: "false"}, "No"));
    control.value = String(value ?? false);
  } else if (schema.type === "array") {
    control = node("textarea", {name, rows: 2, placeholder: "One value per line"});
    control.value = (value || []).join("\n");
  } else if (choices.length) {
    const listId = `suggestions-${crypto.randomUUID()}`;
    control = node("input", {name, list: listId, value: value ?? "", placeholder: "Choose a suggestion or enter an answer"});
    return node("label", {}, schema.title || name, control,
      node("datalist", {id: listId}, choices.map(c => node("option", {value: c.const}, c.title))),
      schema.description ? node("small", {}, schema.description) : null);
  } else {
    control = node("input", {name, type: ["integer", "number"].includes(schema.type) ? "number" : "text"});
    if (value != null) control.value = value;
  }
  return node("label", {}, schema.title || name, control, schema.description ? node("small", {}, schema.description) : null);
}

function questionCard(q) {
  const card = node("section", {class: "question-card", "data-request": q.id});
  card.append(node("div", {class: "eyebrow"}, `INPUT REQUIRED / ${agentName(questionAgent(q) || "Agent")}`));
  if (q.kind === "permission") {
    card.append(node("h3", {}, q.data.toolCall?.title || "Tool permission requested"),
      node("details", {}, node("summary", {}, "Requested action details"), node("pre", {}, JSON.stringify(q.data.toolCall || {}, null, 2))));
    card.append(node("div", {class: "actions"}, (q.data.options || []).map(option =>
      button(option.name, () => answer(q.id, {action: "accept", optionId: option.optionId}))),
    button("Cancel permission", () => answer(q.id, {action: "cancel"}))));
    return card;
  }
  card.append(node("h3", {}, q.data.message || "Clarification from the agent"));
  const schema = q.data.requestedSchema || {properties: {answer: {type: "string"}}};
  const form = node("form");
  for (const [name, info] of Object.entries(schema.properties || {})) {
    const control = fieldControl(name, info, info.default);
    const input = control.querySelector("input,textarea,select");
    input.required = (schema.required || []).includes(name);
    form.append(control);
  }
  form.append(node("div", {class: "actions"}, node("button", {type: "submit", class: "primary"}, "Answer and continue"),
    button("Decline", () => answer(q.id, {action: "decline"})),
    button("Cancel question", () => answer(q.id, {action: "cancel"}))));
  form.addEventListener("submit", event => {
    event.preventDefault();
    safe(async () => {
      const content = {};
      for (const [name, info] of Object.entries(schema.properties || {})) {
        const value = new FormData(form).get(name);
        content[name] = info.type === "boolean" ? value === "true"
          : info.type === "array" ? String(value).split("\n").filter(Boolean)
          : ["integer", "number"].includes(info.type) && value !== "" ? Number(value) : value;
      }
      await answer(q.id, {action: "accept", content});
    });
  });
  card.append(form);
  return card;
}
async function answer(id, result) {
  if (state.submittedAnswers.has(id)) return;
  state.submittedAnswers.add(id);
  const scope = document.querySelector(`[data-request="${CSS.escape(id)}"]`);
  const controls = [...(scope?.querySelectorAll("input,textarea,select,button") || [])].map(c => [c, c.disabled]);
  controls.forEach(([c]) => { c.disabled = true; });
  try {
    await api("/api/answer", {id, result});
    notice();
    await updateRun();
  } catch (error) {
    state.submittedAnswers.delete(id);
    controls.forEach(([c, disabled]) => { c.disabled = disabled; });
    throw error;
  }
}

function parseCSV(text) {
  const rows = [], row = [];
  let value = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { value += '"'; i++; }
      else if (c === '"') quoted = false;
      else value += c;
    } else if (c === '"' && value === "") quoted = true;
    else if (c === ",") { row.push(value); value = ""; }
    else if (c === "\r" || c === "\n") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(value); rows.push(row.splice(0)); value = "";
    } else value += c;
  }
  if (quoted) throw new Error("Unclosed CSV quote");
  if (value !== "" || row.length) { row.push(value); rows.push(row); }
  return rows;
}
function renderSpec(q) {
  const review = $("spec-review"), target = $("spec-body");
  const previous = review.dataset.request;
  review.hidden = !q;
  if (!q) {
    target.replaceChildren();
    delete review.dataset.request;
    return;
  }
  const d = q.data;
  review.dataset.request = q.id;
  if (q.status !== "pending") review.open = false;
  else if (previous !== q.id) review.open = true;
  const approved = state.run.approved_spec?.digest === d.digest;
  const status = q.status === "pending" ? "awaiting_approval" : q.result?.action === "accept"
    ? approved ? "approved" : "approval_required" : q.result?.action === "decline" ? "changes_requested" : "review_closed";
  $("spec-revision").textContent = d.revision;
  $("spec-state").replaceChildren(badge(status));
  const repo = state.health?.repo;
  const destination = repo && d.destination.toLowerCase().startsWith(repo.toLowerCase() + "\\")
    ? d.destination.slice(repo.length + 1) : d.destination;
  target.replaceChildren(node("p", {class: "spec-destination", title: d.destination}, "Save to ", node("span", {}, destination)));
  try {
    const rows = parseCSV(d.csv);
    target.append(node("p", {class: "muted small"}, `${rows.length - 1} spec rows`),
      table(["#", "Scenario", "Action", "Delay (s)", "Expected result", "Enabled", "Notes"], rows.slice(1), "spec-table"));
  } catch (error) { target.append(node("p", {}, error.message)); }
  if (d.summary) target.append(node("details", {class: "spec-assumptions"},
    node("summary", {}, "Assumptions and timing"), node("p", {class: "message"}, d.summary)));
  const raw = node("textarea", {readonly: true, class: "raw-spec", "aria-label": "Raw CSV"});
  raw.value = d.csv;
  target.append(node("div", {class: "spec-secondary"},
    node("details", {}, node("summary", {}, "Raw CSV"), raw),
    button("Download CSV", () => download(d.destination.split(/[\\/]/).at(-1), d.csv, "text/csv"))));
  if (q.status === "pending") {
    const feedback = node("textarea", {rows: 3, required: true, placeholder: "What should change?", "aria-label": "Spec corrections"});
    const changes = node("form", {class: "spec-corrections"}, feedback,
      node("button", {type: "submit", class: "quiet"}, "Send corrections"));
    changes.onsubmit = event => {
      event.preventDefault();
      safe(async () => {
        if (!feedback.value.trim()) throw new Error("Describe the corrections");
        await answer(q.id, {action: "decline", feedback: feedback.value});
      });
    };
    target.append(node("div", {class: "spec-actions"},
      button("Approve this revision", () => answer(q.id, {action: "accept", digest: d.digest}), "primary"),
      node("details", {class: "spec-change-control"}, node("summary", {}, "Request changes"), changes)));
  } else if (status === "approval_required") {
    target.append(node("p", {class: "fixture-banner"}, "This approval is no longer current. A fresh review is required before generation."));
  }
}

function conditionalFields() {
  const scheduled = ["schedule", "both"].includes($("execution-mode").value);
  $("schedule-fields").hidden = !scheduled;
  const frequency = $("frequency").value;
  $("weekday-field").hidden = !scheduled || frequency !== "Weekly";
  $("monthday-field").hidden = !scheduled || frequency !== "Monthly";
  $("email-field").hidden = !$("email-enabled").checked;
  for (const [name, required] of [["frequency", scheduled], ["time", scheduled],
    ["day_of_week", scheduled && frequency === "Weekly"], ["day_of_month", scheduled && frequency === "Monthly"],
    ["email_to", $("email-enabled").checked]]) {
    $("run-form").elements[name].required = required;
  }
}
function collectInputs() {
  const form = new FormData($("run-form"));
  const data = {};
  for (const [key, val] of form) if (String(val).trim()) data[key] = val;
  for (const key of ["iterations", "runs_per_trigger", "day_of_month"]) {
    if (key in data) data[key] = Number(data[key]);
  }
  data.email_enabled = $("email-enabled").checked;
  for (const key of ["parameter_overrides", "artifact_roots"]) data[key] = (data[key] || "").split("\n").map(v => v.trim()).filter(Boolean);
  return data;
}
function scenarioMode(reuse) {
  state.reuseMode = reuse;
  state.reuseEpoch++;
  state.inputEpoch++;
  state.startRequest = null;
  $("reuse-scenario-fields").hidden = !reuse;
  $("workload-fields").hidden = reuse;
  $("creation-help").hidden = reuse;
  $("reuse-help").hidden = !reuse;
  $("reuse-scenario").required = reuse;
  $("profile-selection-help").textContent = reuse
    ? "The previous DUT profile is prefilled. Review or change it before execution."
    : "No DUT is selected automatically.";
  for (const key of ["workload_name", "workload_definition", "scenario_author"]) {
    $("run-form").elements[key].required = !reuse;
    $("run-form").elements[key].readOnly = reuse;
  }
  $("new-run-label").textContent = reuse ? "REUSE SCENARIO" : "NEW RUN";
  $("new-run-title").textContent = reuse ? "Run it again. Keep the scenario." : "Define the work. Follow every step.";
  $("new-run-description").textContent = reuse
    ? "Choose a scenario previously built and executed through this UI. Only execution and results run again."
    : "Start your factory. Questions and spec approval stay here.";
  $("start-factory").textContent = reuse ? "Start execution" : "Start AI Factory";
}
async function openReuseScenario(sourceId = "") {
  if (state.starting) return;
  scenarioMode(true);
  const epoch = state.reuseEpoch;
  $("run-form").reset();
  $("start-factory").disabled = true;
  $("reuse-scenario").replaceChildren(node("option", {value: ""}, "Loading scenarios..."));
  setView("new");
  const scenarios = await api("/api/scenarios");
  if (!state.reuseMode || epoch !== state.reuseEpoch) return;
  state.reusableScenarios = scenarios;
  $("reuse-scenario").replaceChildren(node("option", {value: ""}, "Select a previously executed scenario"),
    ...scenarios.map(item => node("option", {value: item.run_id, disabled: Boolean(item.unavailable_reason)},
      `${item.name}${item.unavailable_reason ? " (unavailable)" : ""}`)));
  $("reuse-scenario-help").textContent = !scenarios.length
    ? "No scenarios have been generated and executed through this UI yet."
    : scenarios.every(item => item.unavailable_reason)
      ? "No reusable scenario is available: " + scenarios.map(item => `${item.name}: ${item.unavailable_reason}`).join("; ")
      : "Review the prefilled execution settings. The existing scenario is not regenerated.";
  if (scenarios.some(item => !item.unavailable_reason)) {
    const unavailable = scenarios.filter(item => item.unavailable_reason);
    if (unavailable.length) $("reuse-scenario-help").textContent += " Unavailable: "
      + unavailable.map(item => `${item.name}: ${item.unavailable_reason}`).join("; ");
  }
  if (sourceId) {
    const source = scenarios.find(item => item.run_id === sourceId)
      || scenarios.find(item => item.name === state.run?.inputs.workload_name);
    if (!source || source.unavailable_reason) throw new Error(source?.unavailable_reason || "That scenario is not available for reuse.");
    $("reuse-scenario").value = source.run_id;
    await selectReuseScenario();
  }
}
async function selectReuseScenario() {
  const sourceId = $("reuse-scenario").value;
  const source = state.reusableScenarios.find(item => item.run_id === sourceId);
  const epoch = ++state.reuseEpoch;
  state.inputEpoch++;
  state.startRequest = null;
  $("start-factory").disabled = true;
  if (!source || source.unavailable_reason) return;
  const form = $("run-form");
  form.reset();
  $("reuse-scenario").value = sourceId;
  for (const [key, value] of Object.entries(source.inputs)) {
    if (!form.elements[key] || key === "profile") continue;
    if (key === "email_enabled") form.elements[key].checked = value;
    else form.elements[key].value = Array.isArray(value) ? value.join("\n") : value;
  }
  for (const key of ["testplan_name", "config_path", "task_name"]) form.elements[key].value = "";
  conditionalFields();
  const current = () => state.reuseMode && epoch === state.reuseEpoch && $("reuse-scenario").value === sourceId;
  await loadProfiles(source.inputs.profile, current);
  if (current()) {
    $("start-factory").disabled = false;
  }
}
async function startFactory() {
  if (state.starting) return;
  const inputs = collectInputs(), sourceId = state.reuseMode ? $("reuse-scenario").value : null;
  if (state.reuseMode && !sourceId) throw new Error("Select an existing scenario before starting execution.");
  const snapshot = JSON.stringify({inputs, sourceId});
  const epoch = state.inputEpoch;
  state.starting = true;
  $("run-fields").disabled = true;
  $("run-form").setAttribute("aria-busy", "true");
  $("start-factory").textContent = "Starting...";
  try {
    if (state.startRequest?.snapshot !== snapshot) {
      const review = sourceId ? await api("/api/reuse-review", {source_run_id: sourceId, inputs})
        : await api("/api/review", inputs);
      state.startRequest = {snapshot, review_id: review.review_id};
    }
    if (epoch !== state.inputEpoch) {
      state.startRequest = null;
      throw new Error("Inputs changed. Start again with the current values.");
    }
    let run;
    try {
      run = await api("/api/runs", {review_id: state.startRequest.review_id});
    } catch (error) {
      if (error.status) state.startRequest = null;
      else throw new Error("Startup could not be confirmed. Check Runs before retrying. Unchanged inputs reuse the same start request.");
      throw error;
    }
    localStorage.setItem("factoryRun", run.id);
    notice();
    await selectRun(run.id);
    await refreshRuns();
  } finally {
    state.starting = false;
    $("run-fields").disabled = false;
    $("run-form").removeAttribute("aria-busy");
    $("start-factory").textContent = state.reuseMode ? "Start execution" : "Start AI Factory";
  }
}
async function loadProfiles(selected = "", current = () => true) {
  const data = await api("/api/profiles", {directory: $("profiles-dir").value});
  if (!current()) return;
  $("profiles").replaceChildren(node("option", {value: ""}, "Select a DUT profile"),
    ...data.profiles.map(p => node("option", {value: p}, p)));
  if (selected && data.profiles.includes(selected)) $("profiles").value = selected;
  else if (selected) notice("The previous DUT profile is no longer available. Select a verified profile before starting.");
  if (!data.profiles.length) notice("No .ini profiles found in this directory.");
}

async function loadResults() {
  const epoch = ++state.resultsEpoch;
  const runId = $("result-run").value || state.run?.id;
  if (!runId) {
    state.resultRun = null;
    $("result-analysis").hidden = true;
    return;
  }
  state.resultRun = null;
  $("result-analysis").hidden = true;
  state.analysisKeys.delete("result-analysis");
  const {run} = await api(`/api/run?id=${encodeURIComponent(runId)}`);
  if (epoch !== state.resultsEpoch) return;
  $("result-run").value = runId;
  state.resultRun = run;
  renderResultAnalysis($("result-analysis"), run);
}

async function start() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const key = fragment.get("key");
  if (key) {
    await api("/api/auth", {key});
    fragment.delete("key");
    history.replaceState(null, "", location.pathname + (fragment.size ? "#" + fragment : ""));
  }
  const theme = localStorage.getItem("factoryTheme") || "dark";
  applyTheme(theme);
  document.querySelectorAll("[data-view]").forEach(b => b.addEventListener("click", () => {
    if (state.starting && b.dataset.view === "new") return;
    if (b.dataset.view === "new" && state.reuseMode) {
      $("run-form").reset();
      scenarioMode(false);
      $("start-factory").disabled = false;
      conditionalFields();
    }
    setView(b.dataset.view);
  }));
  for (const id of ["reuse-scenario-nav", "reuse-scenario-open"]) $(id).onclick = () => safe(() => openReuseScenario());
  $("reuse-scenario-run").onclick = () => safe(() => openReuseScenario(state.run.id));
  $("reuse-scenario").onchange = () => safe(selectReuseScenario);
  $("theme").onclick = () => {
    const value = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(value); localStorage.setItem("factoryTheme", value);
  };
  $("fixture").onclick = () => safe(async () => {
    const run = await api("/api/demo", {}); await refreshRuns(); await selectRun(run.id);
  });
  $("run-filter").oninput = renderRuns;
  for (const id of ["execution-mode", "frequency", "email-enabled"]) $(id).onchange = conditionalFields;
  $("run-form").addEventListener("input", () => { state.inputEpoch++; state.startRequest = null; });
  $("run-form").onsubmit = e => { e.preventDefault(); safe(startFactory); };
  $("load-profiles").onclick = () => safe(loadProfiles);
  $("stop").onclick = () => safe(async () => {
    if (!confirm("Stop this agent session? Remote DUT work and scheduled tasks will NOT be cancelled.")) return;
    const result = await api("/api/stop", {run_id: state.run.id}); notice(result.message); await updateRun();
  });
  $("reuse").onclick = () => {
    if (state.starting) return;
    scenarioMode(false);
    $("start-factory").disabled = false;
    const form = $("run-form");
    form.reset();
    for (const [key, value] of Object.entries(state.run.inputs)) {
      if (!form.elements[key] || ["workload_name", "profile"].includes(key)) continue;
      if (key === "email_enabled") form.elements[key].checked = value;
      else form.elements[key].value = Array.isArray(value) ? value.join("\n") : value;
    }
    form.elements.workload_name.value = "";
    state.inputEpoch++;
    state.startRequest = null;
    $("profiles").replaceChildren(node("option", {value: ""}, "Select a DUT profile"));
    conditionalFields(); setView("new");
    notice("Inputs copied. Choose a new unused workload name and explicitly select the DUT before starting.");
  };
  $("open-results").onclick = openRunResults;
  $("result-run").onchange = () => safe(loadResults);
  $("pop-results").onclick = () => window.open(`/#view=results&run=${encodeURIComponent($("result-run").value || state.run?.id || "")}`, "_blank", "noopener");
  conditionalFields();
  await health(); await refreshRuns();
  const selected = fragment.get("run") || localStorage.getItem("factoryRun");
  if (selected && state.runs.some(r => r.id === selected)) await selectRun(selected, false);
  setView(fragment.get("view") === "results" ? "results" : state.run ? "workspace" : "runs");
  setInterval(() => safe(async () => { await updateRun(); }), 1200);
  setInterval(() => safe(async () => {
    if (state.view !== "results" || !state.resultRun || state.resultRun.id === state.run?.id) return;
    const id = state.resultRun.id;
    const {run} = await api(`/api/run?id=${encodeURIComponent(id)}`);
    if (state.resultRun?.id === id) {
      state.resultRun = run;
      renderResultAnalysis($("result-analysis"), run);
    }
  }), 1200);
  setInterval(() => { if (state.view === "workspace") renderPipeline(); }, 1000);
  window.addEventListener("resize", () => {
    state.pipelineFocus = "";
    if (state.view === "workspace") renderPipeline();
  });
  setInterval(() => safe(async () => { await health(); await refreshRuns(); }), 12000);
}
safe(start);
