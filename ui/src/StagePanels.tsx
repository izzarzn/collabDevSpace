import {
  Button, ContentContainerHeader, Divider, Dropdown, HighlightedIcon, Icon, TextArea, type IDataItem, type TIconName,
} from "@ceridianhcm/components";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState, type ReactNode } from "react";
import { api, artifactUrl, attachmentUrl } from "./api";
import {
  Badge, checkName, ExternalLink, FileRow, formatDate, formatDuration, formatSize, InlineAlert, plural, sentenceCase, titleCase, type Tone,
} from "./components";
import { actorLabel, agentLabel } from "./events";
import { REPORTS, ReportRow } from "./Report";
import type { Me, RepoInput, RunEvent, RunView, SeverityCounts, StageView, UiCheckOutcome, UiEvidence, VersionedEntry } from "./types";

export type Preview = (name: string, url: string) => void;

const TEXT_TYPES = new Set(["md", "txt", "json", "csv", "yaml", "yml", "log", "feature"]);
const FILE_STATUS: Record<string, string> = { A: "Added", M: "Modified", D: "Deleted", R: "Renamed", C: "Copied" };
const UI_CHECK_OUTCOME: Record<UiCheckOutcome, { label: string; tone: Tone }> = {
  passed: { label: "Passed", tone: "success" },
  no_ui_change: { label: "No UI change", tone: "neutral" },
  failed: { label: "Failed", tone: "error" },
  blocked: { label: "Could not open the app", tone: "error" },
  needs_ui_criteria: { label: "Sent back to spec", tone: "warning" },
};

const STAGE_META: Record<string, { heading: string; icon: TIconName }> = {
  intake: { heading: "Original requirement", icon: "note" },
  repo_scan: { heading: "Repository profile", icon: "code" },
  scope: { heading: "Scope and clarity", icon: "target" },
  spec: { heading: "Specification", icon: "form" },
  gate_spec: { heading: "Spec approval", icon: "approval" },
  plan: { heading: "Plan and tasks", icon: "planner" },
  gate_plan: { heading: "Plan approval", icon: "approval" },
  build: { heading: "Development", icon: "wrench" },
  quality: { heading: "Validation evidence", icon: "clipboardCircleCheck" },
  review: { heading: "AI review", icon: "sparkle" },
  gate_preview: { heading: "UI preview", icon: "approval" },
  pull_request: { heading: "Pull request", icon: "merge" },
  gate_release: { heading: "Release approval", icon: "approval" },
  done: { heading: "Delivery summary", icon: "rocketship" },
};

/** Older runs stored a single dict instead of a version list. */
function versionsOf<T>(value: T[] | T | null | undefined): T[] {
  return Array.isArray(value) ? value : value ? [value] : [];
}

export type StageState = { label: string; tone: Tone };

export function stageState(view: RunView, stage: StageView): StageState {
  if (stage.state === "done") return { label: "Passed", tone: "success" };
  if (stage.state === "todo") return { label: "Pending", tone: "neutral" };
  switch (view.run.status) {
    case "completed": return { label: "Passed", tone: "success" };
    case "waiting_approval": return { label: "Waiting", tone: "warning" };
    case "escalated": return { label: "Needs help", tone: "error" };
    case "paused": return { label: "Paused", tone: "neutral" };
    case "cancelled": return { label: "Terminated", tone: "neutral" };
    case "triage": return { label: "Routing feedback", tone: "info" };
    default: return { label: "In progress", tone: "info" };
  }
}

export function stageDuration(events: RunEvent[], stageId: string): number | null {
  const done = events.filter((e) => e.type === "stage_completed" && e.stage === stageId).pop();
  return typeof done?.payload.duration_ms === "number" ? done.payload.duration_ms : null;
}

function downloadJson(name: string, data: unknown) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function Box({ title, children, wide }: { title: string; children: ReactNode; wide?: boolean }) {
  return (
    <section className={`br-box${wide ? " br-box--wide" : ""}`}>
      <h3 className="br-box__title evrHeading4">{titleCase(title)}</h3>
      <div className="br-box__body evrBodyText2">{children}</div>
    </section>
  );
}

const Muted = ({ children = "Not specified." }: { children?: ReactNode }) => <p className="br-muted evrBodyText2">{children}</p>;

function useVersion<T extends VersionedEntry>(entries: T[]) {
  const [picked, setPicked] = useState<string | null>(null);
  const selected = entries.find((e) => e.id === picked) ?? entries[entries.length - 1];
  return { selected, picked: selected?.id ?? "", setPicked };
}

function VersionToolbar<T extends VersionedEntry>({ id, label, entries, picked, setPicked, runId }: {
  id: string; label: string; entries: T[]; picked: string; setPicked: (id: string) => void; runId: string;
}) {
  const selected = entries.find((e) => e.id === picked);
  if (!entries.length) return null;
  const options: IDataItem[] = entries.map((e) => ({ id: e.id, title: `Version ${e.version}${e.status === "active" ? " (current)" : " (superseded)"}` }));
  return (
    <div className="br-stage__toolbar">
      <div className="br-stage__toolbar-select">
        <Dropdown id={`${id}-version`} label={label} options={options} value={options.find((o) => o.id === picked)} hideClearButton
          noResultsText="No versions" onChange={(item) => item && setPicked(item.id)} />
      </div>
      {selected?.triggered_by && selected.triggered_by !== "initial" && <span className="evrCaptionText">Triggered by <code>{selected.triggered_by}</code></span>}
      <Button id={`${id}-json`} variant="secondaryNeutral" size="small" startIcon="fileDownload" label="Download JSON"
        onClick={() => downloadJson(`${runId}-${picked}.json`, selected)} />
    </div>
  );
}

function CheckList({ items }: { items: Record<string, boolean> | undefined }) {
  const entries = Object.entries(items ?? {});
  if (!entries.length) return <Muted />;
  return (
    <ul className="br-checklist">
      {entries.map(([key, ok]) => (
        <li key={key} className={ok ? "is-ok" : "is-bad"}>
          <Icon name={ok ? "check" : "x"} size="sm" fill={ok ? "--evr-content-status-success-default" : "--evr-content-status-error-default"} />
          {sentenceCase(key)}
        </li>
      ))}
    </ul>
  );
}

function ContextItem({ icon, children }: { icon: TIconName; children: ReactNode }) {
  return <li><Icon name={icon} size="sm" />{children}</li>;
}

// ------------------------------------------------------------------ stages

function IntakePanel({ view, onPreview }: { view: RunView; onPreview: Preview }) {
  const run = view.run;
  const inputs = run.data.inputs;
  const repos: RepoInput[] = inputs?.repos?.length ? inputs.repos : [{ url: run.repo_url, branch: run.base_branch, role: "target" }];
  return (
    <div className="br-box-grid">
      <Box title="Problem statement" wide><p className="br-prewrap">{run.idea}</p></Box>
      <Box title="Repositories">
        <ul className="br-context-list">
          {repos.map((r, i) => {
            const isTarget = r.role ? r.role === "target" : i === 0;
            return (
              <ContextItem key={r.url} icon={isTarget ? "merge" : "branch"}>
                <Badge tone={isTarget ? "success" : "neutral"} label={isTarget ? "Target" : "Reference"} />
                <ExternalLink href={r.url}>{r.url.replace(/^https:\/\//, "")}</ExternalLink><span className="evrCaptionText">@{r.branch}</span>
              </ContextItem>
            );
          })}
        </ul>
      </Box>
      <Box title="Jira tickets">
        {inputs?.jira?.length ? <ul className="br-context-list">{inputs.jira.map((k) => <ContextItem key={k} icon="ticket"><Badge tone="neutral" label={k} /></ContextItem>)}</ul> : <Muted />}
      </Box>
      <Box title="Documents">
        {inputs?.links?.length ? <ul className="br-context-list">{inputs.links.map((l, i) => <ContextItem key={`${l.url}-${i}`} icon="link"><ExternalLink href={l.url}>{l.title || l.url}</ExternalLink></ContextItem>)}</ul> : <Muted />}
      </Box>
      <Box title="Attachments">
        {inputs?.files?.length ? (
          <ul className="br-file-list">
            {inputs.files.map((f) => <FileRow key={f.name} name={f.name} url={attachmentUrl(run.id, f.name)} meta={`${formatSize(f.size)} · ${f.by}`} previewable={TEXT_TYPES.has(f.type)} onPreview={onPreview} />)}
          </ul>
        ) : <Muted>No files attached.</Muted>}
      </Box>
      <Box title="Build" wide>
        <dl className="br-facts">
          <dt>Owner</dt><dd>{run.owner}</dd>
          <dt>Feature branch</dt><dd><code>{run.branch}</code></dd>
          <dt>Started</dt><dd>{formatDate(run.created_at)}</dd>
        </dl>
      </Box>
    </div>
  );
}

function RepoScanPanel({ view }: { view: RunView }) {
  const p = view.run.data.repo_profile;
  if (!p) return <Muted>The repo scout has not scanned the repository yet.</Muted>;
  const kit = p.spec_kit ?? {};
  return (
    <div className="br-box-grid">
      <Box title="Stack">{p.stack?.length ? <div className="br-chip-row">{p.stack.map((s) => <Badge key={s} tone="info" label={s} />)}</div> : <Muted />}</Box>
      <Box title="Base commit"><code>{p.base_sha ?? "Not recorded"}</code></Box>
      <Box title="Commands" wide>
        {p.commands && Object.keys(p.commands).length ? (
          <dl className="br-facts">{Object.entries(p.commands).map(([k, v]) => <Fragment key={k}><dt>{sentenceCase(k)}</dt><dd>{v ? <code>{v}</code> : <span className="br-muted">None</span>}</dd></Fragment>)}</dl>
        ) : <Muted />}
      </Box>
      <Box title="Spec Kit readiness">
        <CheckList items={{ initialized: Boolean(kit.initialized), constitution: Boolean(kit.constitution) }} />
        {kit.commands?.length ? <p className="evrCaptionText">Commands: {kit.commands.join(", ")}</p> : null}
      </Box>
      <Box title="Conventions">{p.conventions ? <p className="br-prewrap">{p.conventions}</p> : <Muted />}</Box>
    </div>
  );
}

function ScopePanel({ view }: { view: RunView }) {
  const client = useQueryClient();
  const s = view.run.data.scope;
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const submit = useMutation({
    mutationFn: () => api.submitClarifications(view.run.id,
      (s?.open_questions ?? []).map((q) => ({ question_id: q.id, answer: answers[q.id] })).filter((a) => !!a.answer)),
    onSuccess: () => {
      setAnswers({});
      void client.invalidateQueries({ queryKey: ["run", view.run.id] });
    },
  });
  if (!s) return <Muted>The scoper has not assessed the idea yet.</Muted>;
  const questions = s.open_questions ?? [];
  const complete = questions.length > 0 && questions.every((q) => !!answers[q.id]);
  return (
    <div className="br-box-grid">
      <Box title="Decision">
        <div className="br-inline-actions">
          <Badge tone={s.decision === "proceed" ? "success" : s.decision === "ask" ? "warning" : "info"} label={sentenceCase(sentenceCase(s.decision ?? "pending"))} />
          <span className="evrCaptionText">{plural(s.rounds_used ?? 0, "question round")}</span>
        </div>
      </Box>
      <Box title="7-point checklist"><CheckList items={s.checklist} /></Box>
      <Box title="Open questions" wide>
        {questions.length ? (
          <div>
            {questions.map((q, index) => (
              <fieldset key={q.id} className="br-scope-question">
                <legend><strong>{index + 1}. {q.text ?? q.question}</strong></legend>
                {(q.options ?? []).map((option) => (
                  <label key={option} className="br-scope-option">
                    <input
                      type="radio"
                      name={q.id}
                      value={option}
                      checked={answers[q.id] === option}
                      onChange={() => setAnswers((current) => ({ ...current, [q.id]: option }))}
                    />
                    <span>{option}{option === q.recommended ? " (recommended)" : ""}</span>
                  </label>
                ))}
              </fieldset>
            ))}
            {submit.isError && <InlineAlert tone="error">{(submit.error as Error).message}</InlineAlert>}
            <div className="br-inline-actions br-inline-actions--end">
              <Button id={`submit-scope-${view.run.id}`} label="Submit answers" onClick={() => submit.mutate()} disabled={!complete || submit.isPending} />
            </div>
          </div>
        ) : <Muted />}
      </Box>
      <Box title="Answers">
        {s.answers?.length ? <ul>{s.answers.map((a, i) => <li key={i}><code>{a.question_id}</code> {a.answer}</li>)}</ul> : <Muted />}
      </Box>
      <Box title="Assumptions" wide>
        {s.assumptions?.length ? <ul>{s.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ul> : <Muted />}
      </Box>
    </div>
  );
}

function SpecPanel({ view }: { view: RunView }) {
  const entries = versionsOf(view.run.data.spec);
  const { selected, picked, setPicked } = useVersion(entries);
  const changes = view.run.data.change_requests ?? [];
  return (
    <>
      <VersionToolbar id="spec" label="Spec revision" entries={entries} picked={picked} setPicked={setPicked} runId={view.run.id} />
      {!selected ? <Muted>No spec has been written yet.</Muted> : (
        <div className="br-box-grid">
          <Box title="Acceptance criteria" wide>
            <ul className="br-ac-list">{selected.acceptance_criteria.map((c) => <li key={c.id}><code>{c.id}</code><span>{c.text}{c.ui && <span className="br-muted"> (UI, checked in the browser)</span>}</span></li>)}</ul>
          </Box>
          <Box title="Spec file"><code>{selected.path}</code><p className="evrCaptionText">{selected.status === "active" ? "Current version" : `Superseded by ${selected.superseded_by ?? "a newer version"}`}</p></Box>
          <Box title="Change requests">
            {changes.length ? <ul className="br-plain-list">{changes.map((c) => <li key={c.id}>{c.text} <Badge tone={c.status === "open" ? "warning" : "success"} label={sentenceCase(c.status)} /></li>)}</ul> : <Muted>None.</Muted>}
          </Box>
        </div>
      )}
    </>
  );
}

function PlanPanel({ view }: { view: RunView }) {
  const entries = versionsOf(view.run.data.plan);
  const { selected, picked, setPicked } = useVersion(entries);
  const spec = versionsOf(view.run.data.spec).filter((s) => s.status === "active").pop();
  return (
    <>
      <VersionToolbar id="plan" label="Plan revision" entries={entries} picked={picked} setPicked={setPicked} runId={view.run.id} />
      {!selected ? <Muted>No plan has been written yet.</Muted> : (
        <div className="br-box-grid">
          <Box title={`Tasks (${selected.tasks.length})`} wide>
            <table className="br-mini-table">
              <thead><tr><th>Task</th><th>Title</th><th className="br-col-inset">Covers</th></tr></thead>
              <tbody>{selected.tasks.map((t) => <tr key={t.id}><td><code>{t.id}</code></td><td>{t.title}</td><td><div className="br-chip-row">{t.ac_ids.map((a) => <Badge key={a} tone="neutral" label={a} />)}</div></td></tr>)}</tbody>
            </table>
          </Box>
          {spec && (
            <Box title="Traceability" wide>
              <ul className="br-checklist">
                {spec.acceptance_criteria.map((c) => {
                  const tasks = selected.tasks.filter((t) => t.ac_ids.includes(c.id)).map((t) => t.id);
                  return (
                    <li key={c.id} className={tasks.length ? "is-ok" : "is-bad"}>
                      <Icon name={tasks.length ? "check" : "x"} size="sm" fill={tasks.length ? "--evr-content-status-success-default" : "--evr-content-status-error-default"} />
                      <code>{c.id}</code> {tasks.length ? `Covered by ${tasks.join(", ")}` : "Not covered"}
                    </li>
                  );
                })}
              </ul>
            </Box>
          )}
          <Box title="Plan file"><code>{selected.path}</code></Box>
          <FeedbackBox view={view} stage="plan" />
        </div>
      )}
    </>
  );
}

function FeedbackBox({ view, stage }: { view: RunView; stage: string }) {
  const feedback = (view.run.data.feedback ?? []).filter((f) => f.back_to === stage);
  return (
    <Box title="Feedback to address">
      {feedback.length ? <ul className="br-plain-list">{feedback.map((f, i) => <li key={i}>{f.comment ?? "(no comment)"} <Badge tone={f.addressed ? "success" : "warning"} label={f.addressed ? "Addressed" : "Open"} /></li>)}</ul> : <Muted>None.</Muted>}
    </Box>
  );
}

function GatePanel({ view, stage, me }: { view: RunView; stage: StageView; me: Me }) {
  const history = view.approvals.filter((a) => a.stage === stage.id);
  const pending = view.pending_approval?.stage === stage.id ? view.pending_approval : null;
  const tone = (s: string): Tone => (s === "approved" ? "success" : s === "rejected" ? "error" : s === "pending" ? "warning" : "neutral");
  return (
    <>
      {pending && <ApprovalCard view={view} me={me} />}
      <Box title="Approval history" wide>
        {history.length ? (
          <table className="br-mini-table">
            <thead><tr><th>Requested</th><th className="br-col-inset">Decision</th><th>By</th><th>Comment</th></tr></thead>
            <tbody>
              {history.map((a) => (
                <tr key={a.id}>
                  <td className="br-nowrap">{formatDate(a.requested_at)}</td>
                  <td><Badge tone={tone(a.status)} label={sentenceCase(a.status)} /></td>
                  <td>{a.decided_by ?? "—"}</td>
                  <td>{a.comment ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Muted>No approval requested yet.</Muted>}
      </Box>
    </>
  );
}

function BuildPanel({ view }: { view: RunView }) {
  const notes = view.events.filter((e) => e.stage === "build" && (e.type === "agent_note" || e.type === "stage_completed"));
  const lastChecks = view.events.filter((e) => e.type === "checks_completed").pop();
  const files: { status: string; path: string }[] = lastChecks?.payload.changed_files ?? [];
  return (
    <div className="br-box-grid">
      <Box title="Builder notes" wide>
        {notes.length ? <ul className="br-notes">{notes.map((e) => <li key={e.id}><span>{String(e.payload.message ?? e.payload.summary ?? "Stage completed")}</span><small className="evrCaptionText">{formatDate(e.created_at)} · {actorLabel(e, view)}</small></li>)}</ul> : <Muted>No notes from the builder yet.</Muted>}
      </Box>
      <FeedbackBox view={view} stage="build" />
      <Box title={`Changed files (${files.length})`}>
        {files.length ? <ul className="br-changed-files">{files.map((f) => <li key={f.path}><Badge tone={f.status === "A" ? "success" : f.status === "D" ? "error" : "info"} label={FILE_STATUS[f.status.charAt(0)] ?? f.status} /><code>{f.path}</code></li>)}</ul> : <Muted>Appears after the first quality check.</Muted>}
      </Box>
      <LocalUiCheckBox view={view} />
    </div>
  );
}

function LocalUiCheckBox({ view }: { view: RunView }) {
  const entries = versionsOf(view.run.data.ui_check);
  const { selected, picked, setPicked } = useVersion(entries);
  const outcome = selected && UI_CHECK_OUTCOME[selected.outcome];
  return (
    <Box title="Local UI check (Playwright)" wide>
      {!selected ? <Muted>The builder has not recorded a local UI check yet.</Muted> : (
        <>
          <VersionToolbar id="ui-check" label="UI check round" entries={entries} picked={picked} setPicked={setPicked} runId={view.run.id} />
          <p className="evrBodyText2">
            {outcome && <Badge tone={outcome.tone} label={outcome.label} />} Commit <code>{selected.sha.slice(0, 10)}</code>
            {selected.at && <span className="br-muted"> · {formatDate(selected.at)}</span>}
          </p>
          {selected.ui_files.length > 0 && (
            <details>
              <summary>{plural(selected.ui_files.length, "UI file")} changed</summary>
              <ul className="br-plain-list">{selected.ui_files.map((f) => <li key={f}><code>{f}</code></li>)}</ul>
            </details>
          )}
          <UiEvidenceTable evidence={selected.results} empty={selected.outcome === "no_ui_change" ? "No UI file changed, so no browser walk-through was needed." : "No results recorded."} />
        </>
      )}
    </Box>
  );
}

function UiEvidenceTable({ evidence, empty }: { evidence: UiEvidence[]; empty: string }) {
  if (!evidence.length) return <Muted>{empty}</Muted>;
  return (
    <table className="br-mini-table">
      <thead><tr><th>AC</th><th>Method</th><th className="br-col-inset">Result</th><th>Expected / observed</th><th>Steps</th><th>Note</th></tr></thead>
      <tbody>{evidence.map((e, i) => (
        <tr key={i}>
          <td>{e.ac_id}</td>
          <td>
            {e.method === "observed" ? "Observed (browser)" : "Read from code"}
            {e.source && <div className="br-muted">{e.source === "preview" ? "Preview of the checked commit" : "Local server"}</div>}
          </td>
          <td><Badge tone={e.result === "pass" ? "success" : "error"} label={e.result} /></td>
          <td>
            {e.expected || e.observed ? (
              <>
                <div><span className="br-muted">Expected:</span> {e.expected || "—"}</div>
                <div><span className="br-muted">Observed:</span> {e.observed || "—"}</div>
              </>
            ) : "—"}
            {e.console_errors?.length ? <div className="br-muted">Console errors: {e.console_errors.join("; ")}</div> : null}
          </td>
          <td>
            {e.steps?.length ? (
              <details>
                <summary>{e.steps.length} step{e.steps.length === 1 ? "" : "s"}</summary>
                <ol>{e.steps.map((s, j) => <li key={j}>{[s.action, s.target, s.value && `"${s.value}"`].filter(Boolean).join(" ")}</li>)}</ol>
                {e.url && <code>{e.url}</code>}
              </details>
            ) : "—"}
          </td>
          <td>{e.note || e.blocked_reason || "—"}</td>
        </tr>
      ))}</tbody>
    </table>
  );
}

function QualityPanel({ view, onPreview }: { view: RunView; onPreview: Preview }) {
  const entries = versionsOf(view.run.data.checks);
  const { selected, picked, setPicked } = useVersion(entries);
  const event = selected && view.events.filter((e) => e.type === "checks_completed" && e.payload.id === selected.id).pop();
  const results: { name: string; policy?: string; status: string; reason?: string; exit_code: number | null; duration_s: number | null; command?: string; log_ref?: string }[] = event?.payload.results ?? [];
  const tests = selected?.tests ?? {};
  const testsFailed = (tests.failed ?? 0) > 0 || !selected?.passed;
  return (
    <>
      <VersionToolbar id="checks" label="Check attempt" entries={entries} picked={picked} setPicked={setPicked} runId={view.run.id} />
      {!selected ? <Muted>No quality checks have run yet.</Muted> : (
        <>
          <div className="br-evidence-cards">
            <div className="br-evidence-card">
              <div className="br-evidence-card__head"><HighlightedIcon id="ev-tests" iconName="beaker" fill={testsFailed ? "red" : "green"} size="xs" /><span className="evrBodyText2 evrDemiBold">Tests</span><Badge tone={testsFailed ? "error" : "success"} label={testsFailed ? "Failed" : "Passed"} /></div>
              {tests.total ? <>
                <strong className="evrHeading3">{tests.passed ?? 0}<small className="evrBodyText2"> / {tests.total} passed</small></strong>
                <span className="evrCaptionText">{tests.failed ?? 0} failed · {tests.skipped ?? 0} skipped</span>
              </> : <>
                <strong className="evrHeading3">—</strong>
                <span className="evrCaptionText">The test runner did not report counts; the result comes from its exit code.</span>
              </>}
            </div>
            <div className="br-evidence-card">
              <div className="br-evidence-card__head"><HighlightedIcon id="ev-overall" iconName="clipboardCircleCheck" fill={selected.passed ? "green" : "red"} size="xs" /><span className="evrBodyText2 evrDemiBold">Overall</span><Badge tone={selected.passed ? "success" : "error"} label={selected.passed ? "Passed" : "Failed"} /></div>
              <strong className="evrHeading3">Attempt {selected.attempt}</strong>
              <span className="evrCaptionText">{selected.summary}</span>
            </div>
            <div className="br-evidence-card">
              <div className="br-evidence-card__head"><HighlightedIcon id="ev-commit" iconName="branch" fill="blue" size="xs" /><span className="evrBodyText2 evrDemiBold">Commit</span></div>
              <strong className="evrHeading3"><code>{selected.sha.slice(0, 10)}</code></strong>
              <span className="evrCaptionText">{plural(selected.failed_attempts, "failed attempt")} so far</span>
            </div>
          </div>
          <Box title="Checks" wide>
            {results.length ? (
              <table className="br-mini-table">
                <thead><tr><th>Check</th><th>Policy</th><th className="br-col-inset">Result</th><th>Command</th><th>Time</th><th className="br-col-inset">Log</th></tr></thead>
                <tbody>{results.map((r) => (
                  <tr key={r.name}>
                    <td>{checkName(r.name)}</td>
                    <td>{r.policy ? sentenceCase(r.policy) : "—"}</td>
                    <td><Badge tone={r.status === "passed" ? "success" : r.status === "skipped" ? "neutral" : "error"} label={`${sentenceCase(sentenceCase(r.status))}${r.exit_code != null && r.status !== "passed" ? ` (${r.exit_code})` : ""}${r.reason ? ` · ${sentenceCase(r.reason)}` : ""}`} /></td>
                    <td>{r.command ? <code>{r.command}</code> : "—"}</td>
                    <td className="br-nowrap">{r.duration_s != null ? `${r.duration_s.toFixed(1)}s` : "—"}</td>
                    <td>{r.log_ref ? <Button id={`log-${r.name}`} size="small" variant="tertiary" startIcon="view" label="View" onClick={() => onPreview(r.log_ref!, artifactUrl(view.run.id, r.log_ref!))} /> : "—"}</td>
                  </tr>
                ))}</tbody>
              </table>
            ) : <Muted>{selected.summary}</Muted>}
          </Box>
          {(selected.config_changes?.length ?? 0) > 0 && (
            <Box title={`Quality config changed (${selected.config_changes!.length})`} wide>
              <ul className="br-plain-list">{selected.config_changes!.map((p) => <li key={p}><Badge tone="warning" label="Review" /> <code>{p}</code></li>)}</ul>
            </Box>
          )}
          {selected.artifact_refs?.length > 0 && (
            <Box title="Artifacts" wide>
              <ul className="br-file-list">{selected.artifact_refs.map((ref) => <FileRow key={ref} name={ref} url={artifactUrl(view.run.id, ref)} onPreview={onPreview} />)}</ul>
            </Box>
          )}
        </>
      )}
      <SecurityBox view={view} onPreview={onPreview} />
    </>
  );
}

function severities(counts?: SeverityCounts) {
  return `${counts?.critical ?? 0} critical · ${counts?.high ?? 0} high · ${counts?.medium ?? 0} medium`;
}

function seconds(value?: number | null) {
  return value == null ? "—" : formatDuration(value * 1000);
}

function scanSeconds(durations?: Partial<Record<string, number>>) {
  const values = Object.values(durations ?? {}).filter((v): v is number => typeof v === "number");
  return values.length ? values.reduce((a, b) => a + b, 0) : null;
}

function SecurityBox({ view, onPreview }: { view: RunView; onPreview: Preview }) {
  const baseline = view.run.data.security_baseline;
  const rounds = versionsOf(view.run.data.security);
  const scan = rounds.filter((s) => s.status === "active").pop();
  if (!baseline && !rounds.length) return null;
  return (
    <Box title="Security scan (KODEM)" wide>
      {baseline && <p className="evrBodyText2">Baseline (base commit <code>{baseline.sha.slice(0, 10)}</code>): {severities(baseline.counts)}{scanSeconds(baseline.scan_durations) != null && ` · scan ${seconds(scanSeconds(baseline.scan_durations))}`}</p>}
      {scan ? <>
        <p className="evrBodyText2"><Badge tone={scan.passed ? "success" : "error"} label={scan.passed ? "Passed" : "Failed"} /> Commit <code>{scan.sha.slice(0, 10)}</code>: {severities(scan.counts)} — new: {severities(scan.new_counts)}</p>
        {scan.blocking.length > 0 && (
          <table className="br-mini-table">
            <thead><tr><th>Severity</th><th>Scan</th><th>Id</th><th>Where</th><th>Fix</th></tr></thead>
            <tbody>{scan.blocking.map((f, i) => (
              <tr key={i}>
                <td><Badge tone="error" label={sentenceCase(f.severity)} /></td>
                <td>{f.scan === "open_source" ? "Dependency" : "SAST"}</td>
                <td>{f.id}</td>
                <td><code>{f.package ? `${f.package}@${f.version ?? ""}` : `${f.file ?? ""}${f.line != null ? `:${f.line}` : ""}`}</code></td>
                <td>{f.fixed_version || f.fix || "—"}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
        {scan.artifact_refs.length > 0 && <ul className="br-file-list">{scan.artifact_refs.map((ref) => <FileRow key={ref} name={ref} url={artifactUrl(view.run.id, ref)} onPreview={onPreview} />)}</ul>}
      </> : <Muted>Waiting for the scan of the checked commit.</Muted>}
      {rounds.length > 0 && (
        <table className="br-mini-table">
          <thead><tr><th>Round</th><th>Commit</th><th className="br-col-inset">Result</th><th>Fix</th><th>Checks</th><th>Rescan</th><th>KODEM</th><th>Total</th></tr></thead>
          <tbody>{rounds.map((r, i) => {
            const t = r.timing;
            return (
              <tr key={r.id}>
                <td>{i + 1}{t ? ` (${t.round === "first" ? "First scan" : "Fix"})` : ""}</td>
                <td><code>{r.sha.slice(0, 10)}</code></td>
                <td><Badge tone={r.passed ? "success" : "error"} label={r.passed ? "Passed" : "Failed"} /></td>
                <td className="br-nowrap">{seconds(t?.fix_s)}</td>
                <td className="br-nowrap">{seconds(t?.checks_s)}{t?.check_attempts ? ` (${t.check_attempts}×)` : ""}</td>
                <td className="br-nowrap">{seconds(t?.rescan_s ?? t?.scan_s)}</td>
                <td className="br-nowrap">{seconds(scanSeconds(r.scan_durations))}</td>
                <td className="br-nowrap">{seconds(t?.total_s ?? t?.scan_s)}</td>
              </tr>
            );
          })}</tbody>
        </table>
      )}
    </Box>
  );
}

function ReviewPanel({ view }: { view: RunView }) {
  const entries = versionsOf(view.run.data.review);
  const { selected, picked, setPicked } = useVersion(entries);
  return (
    <>
      <VersionToolbar id="review" label="Review round" entries={entries} picked={picked} setPicked={setPicked} runId={view.run.id} />
      {!selected ? <Muted>The AI review has not run yet.</Muted> : (
        <div className="br-box-grid">
          <Box title="Result"><Badge tone={selected.passed ? "success" : "error"} label={selected.passed ? "Passed" : "Changes needed"} /></Box>
          <Box title="Review checklist"><CheckList items={selected.checklist} /></Box>
          <Box title={`Findings (${selected.findings.length})`} wide>
            {selected.findings.length ? <ul className="br-findings">{selected.findings.map((f, i) => <li key={i}><Icon name="information" size="sm" fill="--evr-content-status-informative-default" />{f}</li>)}</ul> : <Muted>No findings.</Muted>}
          </Box>
          <Box title="UI evidence" wide>
            {selected.ui_files?.length ? <p className="evrBodyText2">{plural(selected.ui_files.length, "UI file")} changed in the checked commit.</p> : null}
            <UiEvidenceTable evidence={selected.ui_evidence ?? []} empty="No UI checks recorded." />
          </Box>
        </div>
      )}
    </>
  );
}

function PullRequestPanel({ view }: { view: RunView }) {
  const pr = view.run.data.pull_request;
  if (!pr) return <Muted>No pull request has been opened yet.</Muted>;
  return (
    <div className="br-box-grid">
      <Box title="Pull request" wide>
        <p className="br-pr-line"><Icon name="merge" size="md" /><ExternalLink href={pr.url}>#{pr.number} · {pr.url}</ExternalLink></p>
      </Box>
      <Box title="Branch"><code>{view.run.branch}</code> → <code>{view.run.base_branch}</code></Box>
    </div>
  );
}

function DonePanel({ view }: { view: RunView }) {
  const done = view.run.status === "completed";
  const [showPreview, setShowPreview] = useState(false);
  const checkedSha = versionsOf(view.run.data.checks).filter((c) => c.status === "active" && c.passed).pop()?.sha;
  return (
    <div className="br-box-grid">
      <Box title="Status" wide>
        {done ? <p className="br-pr-line"><Icon name="check" size="md" fill="--evr-content-status-success-default" />The build is complete and released.</p> : <Muted>The build is not finished yet.</Muted>}
      </Box>
      <Box title="Reports" wide>
        <ul className="br-file-list">
          {REPORTS.map((r) => <ReportRow key={r.file} runId={view.run.id} report={r} />)}
        </ul>
      </Box>
      {done && (
        <Box title="UI preview" wide>
          <Button id="done-preview-toggle" size="small" variant="secondaryNeutral" startIcon="view"
            label={showPreview ? "Hide preview" : "Show preview"} onClick={() => setShowPreview((s) => !s)} />
          {showPreview && <UiPreview runId={view.run.id} sha={checkedSha} />}
        </Box>
      )}
    </div>
  );
}

// ------------------------------------------------------------ approval card

/** The UI built from the checked commit, sandboxed: it cannot reach the dashboard's session or API. */
function UiPreview({ runId, sha }: { runId: string; sha: string | undefined }) {
  const info = useQuery({ queryKey: ["preview", runId, sha], queryFn: () => api.preview(runId), staleTime: 20 * 60_000 });
  const [page, setPage] = useState<string | null>(null);
  if (info.isPending) return <Muted>Loading the preview...</Muted>;
  if (info.isError) return <InlineAlert tone="error">{(info.error as Error).message}</InlineAlert>;
  const p = info.data;
  if (!p.available || !p.url?.startsWith("/preview/") || !p.pages?.length) {
    return <InlineAlert tone="warning">{p.reason ?? "No preview is available for this build."}</InlineAlert>;
  }
  const shown = page && p.pages.includes(page) ? page : p.entry ?? p.pages[0];
  const src = p.url + shown.split("/").map(encodeURIComponent).join("/");
  const options: IDataItem[] = p.pages.map((x) => ({ id: x, title: x }));
  return (
    <div className="br-preview">
      <div className="br-stage__toolbar">
        {p.pages.length > 1 && (
          <div className="br-stage__toolbar-select">
            <Dropdown id="preview-page" label={p.scoped ? "Changed pages" : "Page"} options={options} value={options.find((o) => o.id === shown)} hideClearButton
              noResultsText="No pages" onChange={(item) => item && setPage(item.id)} />
          </div>
        )}
        <span className="evrCaptionText"><code>{p.root && p.root !== "." ? `${p.root}/` : ""}{shown}</code>{p.mocks ? <> · demo data for {p.mocks} API call{p.mocks === 1 ? "" : "s"}</> : null}</span>
        <a className="evrHyperlink" href={src} target="_blank" rel="noopener noreferrer">Open in a new tab</a>
      </div>
      <iframe className="br-preview__frame" title="UI preview" src={src} sandbox="allow-scripts allow-forms allow-modals" referrerPolicy="no-referrer" />
    </div>
  );
}

export function ApprovalCard({ view, me }: { view: RunView; me: Me }) {
  const client = useQueryClient();
  const [comment, setComment] = useState("");
  const pending = view.pending_approval;
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject") => api.decideApproval(pending!.id, decision, comment.trim()),
    onSuccess: () => {
      setComment("");
      void client.invalidateQueries({ queryKey: ["run", view.run.id] });
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });
  if (!pending) return null;
  const stage = view.stages.find((s) => s.id === pending.stage);
  const permission = pending.stage === "gate_release" ? "approve_release" : "approve_gate";
  const isOwner = view.run.owner === me.name;
  const allowed = me.permissions.includes(permission) && isOwner;
  const triaging = view.run.data.triages?.slice(-1)[0]?.status === "pending";
  const paused = view.run.status === "paused";
  const escalated = view.run.status === "escalated";
  const finalGate = view.stages[view.stages.length - 2]?.id === pending.stage;
  const releaseBlocked = finalGate && (triaging || escalated);
  const { spec, plan, checks } = view.current;
  const checkedSha = versionsOf(view.run.data.checks).filter((c) => c.status === "active" && c.passed).pop()?.sha;

  return (
    <section className="br-approval" aria-labelledby="approval-title">
      <div className="br-approval__head">
        <HighlightedIcon id="approval-icon" iconName="approval" fill="yellow" size="sm" />
        <div><p className="evrCaptionText evrDemiBold">Approval Needed</p><h3 id="approval-title" className="evrHeading4">{titleCase(stage?.title ?? pending.stage)}</h3></div>
      </div>
      {pending.stage === "gate_spec" && spec && <ul>{spec.acceptance_criteria.map((c) => <li key={c.id}><code>{c.id}</code> {c.text}</li>)}</ul>}
      {pending.stage === "gate_plan" && plan && <ul>{plan.tasks.map((t) => <li key={t.id}><code>{t.id}</code> {t.title}</li>)}</ul>}
      {pending.stage === "gate_release" && (
        <p>{checks?.summary} {view.run.data.pull_request && <ExternalLink href={view.run.data.pull_request.url}>Pull request #{view.run.data.pull_request.number}</ExternalLink>}</p>
      )}
      {stage?.preview && (
        <>
          <p className="evrBodyText2">Try the built UI. Approve to raise the pull request, or send it back with what to change: Build Room routes your comments to the spec, the plan or the build.</p>
          <UiPreview runId={view.run.id} sha={checkedSha} />
        </>
      )}
      {allowed ? (
        <>
          <TextArea id="approval-comment" label="Comment" value={comment} onChange={setComment} charLimit={2000}
            helpText={stage?.preview ? "Required when you reject: describe the changes you want." : "Required when you reject."} />
          {paused && <InlineAlert tone="info">The build is paused. Resume it before deciding this approval.</InlineAlert>}
          {escalated && <InlineAlert tone="info">{finalGate
            ? "The build is escalated. Resume it before approving the release."
            : "Your decision is recorded; the build stays escalated until it is resumed."}</InlineAlert>}
          {triaging && !escalated && <InlineAlert tone="info">{finalGate
            ? "New feedback is being routed. Send it back now, or approve the release once the feedback has been routed."
            : "New feedback is being routed. Approving keeps it for the next stages; sending back adds your comment to it."}</InlineAlert>}
          {decide.isError && <InlineAlert tone="error" onDismiss={() => decide.reset()}>{(decide.error as Error).message}</InlineAlert>}
          <div className="br-inline-actions">
            <Button id="approval-approve" variant="primary" startIcon="check" label={stage?.preview ? "Approve and raise PR" : "Approve"} disabled={paused || releaseBlocked || decide.isPending} onClick={() => decide.mutate("approve")} />
            <Button id="approval-reject" variant="secondaryNeutral" startIcon="x" label={stage?.preview ? "Send back" : "Reject"} disabled={paused || decide.isPending || !comment.trim()} onClick={() => decide.mutate("reject")} />
          </div>
        </>
      ) : (
        <p className="evrBodyText2">{isOwner ? "Your role cannot approve this gate." : `Only the builder who started this build (${view.run.owner}) can approve this gate.`}</p>
      )}
    </section>
  );
}

// -------------------------------------------------------------- stage frame

function StageLog({ events, view }: { events: RunEvent[]; view: RunView }) {
  if (!events.length) return null;
  return (
    <details className="br-stage__log">
      <summary className="evrBodyText2">Stage record ({plural(events.length, "event")})</summary>
      <ol>
        {events.map((e) => (
          <li key={e.id} className="evrBodyText2">{sentenceCase(e.type)} <span className="evrCaptionText">{formatDate(e.created_at)} · {actorLabel(e, view)}</span></li>
        ))}
      </ol>
    </details>
  );
}

// Plain-language progress for people; the agents' technical next_step still comes from the harness over MCP.
function NowNext({ view, stage }: { view: RunView; stage: StageView }) {
  const next = view.stages[view.stages.findIndex((s) => s.id === stage.id) + 1];
  const doing = view.run.status === "escalated" ? "paused, needs help"
    : view.run.status === "paused" ? "paused by the build owner"
    : view.run.status === "triage" ? "routing the team's feedback"
    : stage.gate ? "waiting for the build owner's approval"
    : stage.agent ? `${agentLabel(stage.agent).toLowerCase()} is working on it` : "in progress";
  return (
    <InlineAlert tone="info">
      <strong>Now:</strong> {titleCase(stage.title)}, {doing}.{next && <> <strong>Next:</strong> {titleCase(next.title)}.</>}
    </InlineAlert>
  );
}

export function StagePanel({ view, stage, me, onPreview }: { view: RunView; stage: StageView; me: Me; onPreview: Preview }) {
  const state = stageState(view, stage);
  const duration = stageDuration(view.events, stage.id);
  const events = view.events.filter((e) => e.stage === stage.id);
  const meta = STAGE_META[stage.id] ?? { heading: stage.title, icon: stage.gate ? "approval" : "list" };
  let body: ReactNode;
  switch (stage.id) {
    case "intake": body = <IntakePanel view={view} onPreview={onPreview} />; break;
    case "repo_scan": body = <RepoScanPanel view={view} />; break;
    case "scope": body = <ScopePanel view={view} />; break;
    case "spec": body = <SpecPanel view={view} />; break;
    case "plan": body = <PlanPanel view={view} />; break;
    case "build": body = <BuildPanel view={view} />; break;
    case "quality": body = <QualityPanel view={view} onPreview={onPreview} />; break;
    case "review": body = <ReviewPanel view={view} />; break;
    case "pull_request": body = <PullRequestPanel view={view} />; break;
    case "done": body = <DonePanel view={view} />; break;
    default: body = stage.gate ? <GatePanel view={view} stage={stage} me={me} /> : <Muted>No details for this stage.</Muted>;
  }
  return (
    <section className="br-stage" aria-label={titleCase(meta.heading)}>
      <ContentContainerHeader
        id={`stage-header-${stage.id}`}
        title={titleCase(meta.heading)}
        subtitle={`${titleCase(stage.title)}${stage.agent ? ` · ${agentLabel(stage.agent)}` : ""}${duration != null ? ` · ${formatDuration(duration)}` : ""}`}
        media={<HighlightedIcon id={`stage-icon-${stage.id}`} iconName={meta.icon} fill={state.tone === "success" ? "green" : state.tone === "warning" ? "yellow" : state.tone === "error" ? "red" : "blue"} size="md" />}
        mediaAlignment="top"
        actions={<Badge tone={state.tone} label={state.label} />}
      />
      <Divider variant="lowEmp" className="br-divider" />
      {stage.state === "current" && view.run.status !== "completed" && view.run.status !== "cancelled" && <NowNext view={view} stage={stage} />}
      {body}
      <StageLog events={events} view={view} />
    </section>
  );
}
