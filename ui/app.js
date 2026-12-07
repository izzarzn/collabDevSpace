// Build Room dashboard. All server text is rendered with textContent (no HTML injection).
"use strict";

const state = {
  token: sessionStorage.getItem("br_token"), me: null, runs: [], current: null, view: null,
  manifest: null, manifestAbort: null, openSteps: null, preview: null,
};
const $ = (sel) => document.querySelector(sel);
const authHeaders = () => ({ Authorization: `Bearer ${state.token}` });

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}`, ...(options.headers || {}) },
  });
  if (res.status === 401) { signOut(); throw new Error("Signed out"); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail?.[0]?.msg || `Request failed (${res.status})`);
  return body;
}

function signOut() {
  sessionStorage.removeItem("br_token");
  state.token = null;
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  state.token = $("#token").value.trim();
  try {
    await start();
    sessionStorage.setItem("br_token", state.token);
  } catch (err) {
    $("#login-error").textContent = "That token was not accepted.";
  }
});

async function start() {
  state.me = await api("/api/me");
  $("#who").textContent = `${state.me.name} (${state.me.role})`;
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
  await loadRuns();
  openFromHash();
  stream();
}

async function loadRuns() {
  state.runs = await api("/api/runs");
  const list = $("#runs");
  list.replaceChildren();
  for (const run of state.runs) {
    const li = document.createElement("li");
    if (run.id === state.current) li.classList.add("active");
    const t = document.createElement("div");
    t.className = "t";
    t.textContent = run.title;
    const m = document.createElement("div");
    m.className = "muted";
    m.textContent = `${run.owner} · ${run.current_stage}`;
    const b = document.createElement("span");
    b.className = `badge ${run.status}`;
    b.textContent = run.status.replace("_", " ");
    li.append(t, m, b);
    li.addEventListener("click", () => { location.hash = `#/runs/${run.id}`; });
    list.append(li);
  }
}

function openFromHash() {
  const m = location.hash.match(/^#\/runs\/([\w-]+)/);
  if (m) openRun(m[1]);
}
window.addEventListener("hashchange", openFromHash);

async function openRun(id) {
  if (state.current !== id) {
    state.manifest = null;
    state.openSteps = null;
    state.preview = null;
    watchManifest(id);
  }
  state.current = id;
  state.view = await api(`/api/runs/${encodeURIComponent(id)}`);
  render();
  loadRuns();
}

const field = (root, name) => root.querySelector(`[data-f="${name}"]`);

function render() {
  const v = state.view;
  const run = v.run;
  const root = $("#run-template").content.cloneNode(true);
  field(root, "title").textContent = run.title;
  const status = field(root, "status");
  status.textContent = run.status.replace("_", " ");
  status.className = `badge ${run.status}`;
  field(root, "owner").textContent = `Started by ${run.owner}`;
  field(root, "branch").textContent = run.branch;
  field(root, "repo").textContent = run.repo_url;
  field(root, "idea").textContent = run.idea;
  field(root, "next").textContent = v.next_step;

  const stepper = field(root, "stages");
  for (const s of v.stages) {
    const li = document.createElement("li");
    li.className = `${s.state}${s.gate ? " gate" : ""}`;
    li.textContent = s.title;
    stepper.append(li);
  }

  renderApproval(root, v);
  renderEscalation(root, v);

  const canChange = state.me.permissions.includes("request_change") && run.status !== "completed";
  field(root, "change-card").classList.toggle("hidden", !canChange);
  field(root, "send-change").addEventListener("click", async () => {
    const text = field(document, "change").value.trim();
    await act(() => api(`/api/runs/${run.id}/change-requests`, { method: "POST", body: JSON.stringify({ text }) }));
  });

  const timeline = field(root, "events");
  for (const e of v.events.slice().reverse()) timeline.append(eventItem(e));
  field(root, "preview-close").addEventListener("click", () => { state.preview = null; renderPreview(); });

  $("#detail").replaceChildren(root);
  renderManifest();
  renderPreview();
}

// ---------------------------------------------------------------- views
const viewUrl = (name) => `/api/runs/${encodeURIComponent(state.current)}/views/${encodeURIComponent(name)}`;
const artifactUrl = (ref) =>
  `/api/runs/${encodeURIComponent(state.current)}/artifacts/${ref.split("/").map(encodeURIComponent).join("/")}`;

// Live manifest: the server pushes views/ui_manifest.json whenever it is re-rendered.
async function watchManifest(id) {
  if (state.manifestAbort) state.manifestAbort.abort();
  const controller = new AbortController();
  state.manifestAbort = controller;
  while (!controller.signal.aborted && state.token) {
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(id)}/stream`, { headers: authHeaders(), signal: controller.signal });
      if (!res.ok) throw new Error(String(res.status));
      await readSse(res, (type, data) => {
        if (type !== "manifest" || state.current !== id) return;
        state.manifest = JSON.parse(data);
        renderManifest();
      });
    } catch (err) {
      if (controller.signal.aborted) return;
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
}

function renderManifest() {
  const box = document.querySelector('#detail [data-f="steps"]');
  const m = state.manifest;
  if (!box || !m) return;
  if (state.openSteps === null) state.openSteps = new Set(m.current_step ? [m.current_step] : []);
  box.replaceChildren(...m.steps.map(stepItem));
  renderDocs(m);
}

function stepItem(s) {
  const d = document.createElement("details");
  d.className = `step ${s.status}`;
  d.open = state.openSteps.has(s.name);
  d.addEventListener("toggle", () => { if (d.open) state.openSteps.add(s.name); else state.openSteps.delete(s.name); });
  const summary = document.createElement("summary");
  const name = document.createElement("span");
  name.className = "step-name";
  name.textContent = s.name;
  const badge = document.createElement("span");
  badge.className = `badge step-${s.status}`;
  badge.textContent = s.status;
  const meta = document.createElement("span");
  meta.className = "muted";
  meta.textContent = [s.attempts > 1 ? `attempt ${s.attempts}` : "", s.summary].filter(Boolean).join(" · ");
  summary.append(name, badge, meta);
  d.append(summary);

  if (s.triggered_by) {
    const t = document.createElement("p");
    t.className = "muted";
    t.textContent = `Triggered by ${s.triggered_by}`;
    d.append(t);
  }
  if (s.entries.length) {
    const ul = document.createElement("ul");
    ul.className = "entries";
    for (const e of s.entries) {
      const li = document.createElement("li");
      li.className = e.status;
      li.textContent = `${e.id} · ${e.status}${e.summary ? ` · ${e.summary}` : ""}${e.triggered_by ? ` · triggered by ${e.triggered_by}` : ""}`;
      ul.append(li);
    }
    d.append(ul);
  }
  if (s.artifact_refs.length) {
    const ul = document.createElement("ul");
    ul.className = "docs";
    for (const ref of s.artifact_refs) ul.append(docItem(ref, artifactUrl(ref)));
    d.append(ul);
  }
  if (!s.entries.length && !s.triggered_by && !s.artifact_refs.length) {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = s.status === "todo" ? "Not started." : "No results yet.";
    d.append(p);
  }
  return d;
}

function renderDocs(m) {
  const ul = document.querySelector('#detail [data-f="docs"]');
  if (!ul) return;
  ul.replaceChildren(
    docItem("stakeholder_summary.md", viewUrl("stakeholder_summary.md")),
    docItem("dev_report.md", viewUrl("dev_report.md")),
    ...m.artifacts.map((ref) => docItem(ref, artifactUrl(ref))),
  );
}

function docItem(name, url) {
  const li = document.createElement("li");
  const label = document.createElement("code");
  label.textContent = name;
  const show = document.createElement("button");
  show.className = "secondary small";
  show.textContent = "Preview";
  show.addEventListener("click", () => previewFile(name, url));
  const get = document.createElement("button");
  get.className = "secondary small";
  get.textContent = "Download";
  get.addEventListener("click", () => downloadFile(name, url));
  li.append(label, show, get);
  return li;
}

async function fetchFile(url) {
  const res = await fetch(url, { headers: authHeaders() });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.error || `Request failed (${res.status})`);
  }
  return res;
}

async function previewFile(name, url) {
  try {
    state.preview = { name, text: await (await fetchFile(url)).text() };
  } catch (err) {
    state.preview = { name, text: err.message };
  }
  renderPreview();
}

async function downloadFile(name, url) {
  try {
    const blob = await (await fetchFile(`${url}?download=1`)).blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name.split("/").pop();
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } catch (err) {
    alert(err.message);
  }
}

function renderPreview() {
  const box = document.querySelector('#detail [data-f="preview"]');
  if (!box) return;
  box.classList.toggle("hidden", !state.preview);
  field(box, "preview-name").textContent = state.preview ? state.preview.name : "";
  field(box, "preview-text").textContent = state.preview ? state.preview.text : "";
}

function renderApproval(root, v) {
  const pending = v.pending_approval;
  if (!pending) return;
  const card = field(root, "approval");
  card.classList.remove("hidden");
  const stage = v.stages.find((s) => s.id === pending.stage);
  field(root, "gate").textContent = stage ? stage.title : pending.stage;

  const artifacts = field(root, "artifacts");
  const data = v.run.data;
  const cur = v.current || {};
  if (cur.spec) artifacts.append(list("Acceptance criteria", cur.spec.acceptance_criteria.map((c) => `${c.id}: ${c.text}`)));
  if (data.scope?.assumptions?.length) artifacts.append(list("Assumptions", data.scope.assumptions));
  if (cur.plan) artifacts.append(list("Tasks", cur.plan.tasks.map((t) => `${t.id}: ${t.title} [${t.ac_ids.join(", ")}]`)));
  if (data.pull_request) artifacts.append(list("Pull request", [data.pull_request.url]));
  if (cur.checks) artifacts.append(list("Checks", [cur.checks.summary]));

  const gatePermission = v.run.current_stage === "gate_release" ? "approve_release" : "approve_gate";
  const isOwner = v.run.owner === state.me.name;
  const allowed = state.me.permissions.includes(gatePermission) && !isOwner;
  const note = field(root, "approval-note");
  if (isOwner) note.textContent = "You started this build, so someone else must approve it.";
  else if (!allowed) note.textContent = "Your role cannot approve this gate.";

  const decide = (decision) => act(() => api(`/api/approvals/${pending.id}/decision`, {
    method: "POST", body: JSON.stringify({ decision, comment: field(document, "comment").value.trim() || null }),
  }));
  // Buttons stay clickable for everyone: the server enforces roles and records blocked attempts.
  field(root, "approve").addEventListener("click", () => decide("approve"));
  field(root, "reject").addEventListener("click", () => decide("reject"));
}

function renderEscalation(root, v) {
  if (v.run.status !== "escalated") return;
  field(root, "escalated").classList.remove("hidden");
  const last = v.events.filter((e) => e.type === "run_escalated").pop();
  field(root, "escalation-reason").textContent = last ? last.payload.reason : "";
  field(root, "resume").disabled = !state.me.permissions.includes("resume_run");
  field(root, "resume").addEventListener("click", () =>
    act(() => api(`/api/runs/${v.run.id}/resume`, { method: "POST", body: JSON.stringify({ note: "" }) })));
}

function list(title, items) {
  const div = document.createElement("div");
  const h = document.createElement("strong");
  h.textContent = title;
  const ul = document.createElement("ul");
  for (const i of items) { const li = document.createElement("li"); li.textContent = i; ul.append(li); }
  div.append(h, ul);
  return div;
}

async function act(fn) {
  try {
    await fn();
    await openRun(state.current);
  } catch (err) {
    alert(err.message);
    await openRun(state.current);
  }
}

const DESCRIBE = {
  run_started: (p) => `Started build: ${p.title}`,
  stage_started: (p) => `Stage started: ${p.title}`,
  stage_completed: (p) => `Stage completed${p.summary ? `: ${p.summary}` : ""}`,
  repo_scanned: (p) => `Repo scanned: ${p.stack.join(", ")}`,
  conventions_recorded: () => "Repo conventions recorded",
  scope_assessed: (p) => `Scope check: ${p.decision}${p.missing.length ? ` (unclear: ${p.missing.join(", ")})` : ""}`,
  clarifications_recorded: (p) => `Answers recorded (${p.answers.length}), assumptions (${p.assumptions.length})`,
  spec_submitted: (p) => `Spec submitted with ${p.acceptance_criteria.length} acceptance criteria`,
  plan_submitted: (p) => `Plan submitted with ${p.tasks.length} tasks`,
  approval_requested: (p) => `Waiting for approval: ${p.gate}`,
  approval_approved: (p) => `Approved: ${p.gate}${p.comment ? ` - ${p.comment}` : ""}`,
  approval_rejected: (p) => `Rejected: ${p.gate} - ${p.comment}`,
  checks_passed: (p) => `Checks passed on ${p.sha.slice(0, 7)}`,
  checks_failed: (p) => `Checks failed on ${p.sha.slice(0, 7)}: ${p.summary} (attempt ${p.failed_attempts})`,
  checks_completed: (p) => `Checks ${p.passed ? "passed" : "failed"} on ${p.sha.slice(0, 7)} (attempt ${p.attempt}): ${p.summary}`
    + (p.tests && p.tests.passed != null ? ` - tests ${p.tests.passed} passed, ${p.tests.failed} failed` : ""),
  entries_superseded: (p) => `Superseded ${p.entries.join(", ")} (${p.triggered_by})`,
  review_passed: () => "AI review passed",
  review_failed: (p) => `AI review found issues: ${p.findings.join("; ")}`,
  pull_request_recorded: (p) => `Pull request: ${p.url}`,
  change_requested: (p) => `Change requested: ${p.text}`,
  run_escalated: (p) => `Escalated: ${p.reason}`,
  run_resumed: () => "Build resumed",
  run_completed: () => "Build completed",
  agent_note: (p) => p.message,
  action_blocked: (p) => `Blocked: ${p.action} - ${p.reason}`,
  notification_sent: (p) => `Teams notified: ${p.title}`,
  notification_skipped: (p) => `Teams not notified (${p.reason})`,
  notification_failed: (p) => `Teams notification failed: ${p.error}`,
};

function eventItem(e) {
  const li = document.createElement("li");
  const failedChecks = e.type === "checks_completed" && !e.payload.passed;
  if (e.type === "action_blocked" || e.type.endsWith("_failed") || failedChecks || e.type === "approval_rejected") li.className = "blocked";
  else if (e.type.endsWith("_passed") || e.type === "checks_completed" || e.type === "approval_approved" || e.type === "run_completed") li.className = "ok";
  else if (e.type === "approval_requested" || e.type === "run_escalated") li.className = "wait";
  const text = document.createElement("div");
  text.textContent = (DESCRIBE[e.type] || (() => e.type))(e.payload);
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `${e.created_at.replace("T", " ").slice(0, 19)} · ${e.actor}${e.stage ? ` · ${e.stage}` : ""}`;
  li.append(text, meta);
  if (e.type === "checks_failed" && e.payload.results) {
    const pre = document.createElement("pre");
    pre.textContent = e.payload.results.filter((r) => r.status !== "passed")
      .map((r) => `[${r.name}] ${r.status}\n${r.output || ""}`).join("\n\n");
    li.append(pre);
  }
  if (failedChecks && e.payload.results) {
    const pre = document.createElement("pre");
    pre.textContent = e.payload.results.filter((r) => r.status !== "passed")
      .map((r) => `[${r.name}] ${r.status}${r.exit_code != null ? ` (exit ${r.exit_code})` : ""}${r.log_ref ? ` - log: ${r.log_ref}` : ""}`)
      .join("\n");
    li.append(pre);
  }
  return li;
}

// Reads a text/event-stream response, calling onEvent(type, data) per message.
async function readSse(res, onEvent) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) {
      const lines = part.split("\n");
      const data = lines.filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
      if (!data) continue;
      const typeLine = lines.find((l) => l.startsWith("event: "));
      onEvent(typeLine ? typeLine.slice(7) : "message", data);
    }
  }
}

// Live updates: read the server-sent event stream with fetch (so the token is sent in a header).
async function stream() {
  let after = 0;
  for (;;) {
    try {
      const res = await fetch(`/api/stream?after=${after}`, { headers: authHeaders() });
      if (!res.ok) throw new Error(String(res.status));
      let refreshTimer = null;
      await readSse(res, (_, data) => {
        const event = JSON.parse(data);
        after = event.id;
        clearTimeout(refreshTimer);
        refreshTimer = setTimeout(() => {
          // Do not wipe a comment the user is typing; refresh the list only.
          if (!state.current || document.activeElement?.tagName === "TEXTAREA") loadRuns();
          else openRun(state.current);
        }, 300);
      });
    } catch (err) {
      if (!state.token) return;
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
}

if (state.token) start().catch(signOut); else signOut();
