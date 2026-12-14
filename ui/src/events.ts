import { checkName, sentenceCase, upperFirst } from "./components";
import type { RunEvent, RunView } from "./types";

const GATES: Record<string, string> = { gate_spec: "spec approval", gate_plan: "plan approval", gate_release: "release approval" };
const gateName = (gate: unknown) => GATES[String(gate)] ?? String(gate ?? "").replace(/_/g, " ");
// Server codes inside a sentence, e.g. "not_detected" -> "not detected".
const words = (value: unknown) => String(value ?? "").replace(/_/g, " ");
const check = (name: unknown) => checkName(String(name ?? "")).toLowerCase();

const DESCRIBE: Record<string, (p: Record<string, any>) => string> = {
  run_started: () => "build started",
  stage_started: (p) => `stage started: ${p.title ?? ""}`,
  stage_completed: (p) => `stage completed${p.summary ? `: ${p.summary}` : ""}`,
  repo_scanned: (p) => `repo scanned: ${(p.stack ?? []).join(", ")}`,
  conventions_recorded: () => "repo conventions recorded",
  feature_context_retrieved: (p) => `Knowledge Graph: ${words(p.status)}${p.files_verified != null ? `, ${p.files_verified} files verified` : ""}${p.reason ? ` (${words(p.reason)})` : ""}`,
  feature_context_recorded: (p) => `feature context recorded from ${p.source}: ${p.files?.length ?? 0} files, ${p.files_inspected} inspected`,
  scope_assessed: (p) => `scope check: ${sentenceCase(String(p.decision ?? ""))}`,
  clarifications_recorded: () => "clarifications recorded",
  spec_submitted: (p) => `spec submitted (${p.acceptance_criteria?.length ?? 0} criteria)`,
  plan_submitted: (p) => `plan submitted (${p.tasks?.length ?? 0} tasks)`,
  approval_requested: (p) => `approval requested: ${gateName(p.gate)}`,
  approval_approved: (p) => `approved: ${gateName(p.gate)}`,
  approval_rejected: (p) => `rejected: ${gateName(p.gate)}${p.comment ? ` - ${p.comment}` : ""}`,
  checks_started: (p) => `checks started (attempt ${p.attempt ?? "?"}): ${(p.checks ?? []).map((c: { name: string; command: string | null }) => c.command ? check(c.name) : `${check(c.name)} (not detected)`).join(", ")}`,
  check_step: (p) => `check ${check(p.name)}: ${words(p.status)}${p.reason ? ` (${words(p.reason)})` : ""}${p.duration_s ? ` in ${Number(p.duration_s).toFixed(1)}s` : ""}`,
  checks_completed: (p) => `checks ${p.passed ? "passed" : "failed"} (attempt ${p.attempt})`,
  ui_check_recorded: (p) => `local UI check: ${String(p.outcome ?? "").replace(/_/g, " ")}${p.ui_files?.length ? ` (${p.ui_files.length} UI file(s))` : ""}`,
  security_baseline_recorded: (p) => `KODEM baseline: ${p.counts?.critical ?? 0} critical, ${p.counts?.high ?? 0} high`,
  security_passed: () => "KODEM scan passed (no new blocking findings)",
  security_failed: (p) => `KODEM scan failed: ${(p.blocking ?? []).length} new blocking finding(s)`,
  entries_superseded: (p) => `superseded ${(p.entries ?? []).join(", ")}`,
  review_passed: () => "AI review passed",
  review_failed: () => "AI review found issues",
  pull_request_recorded: (p) => `pull request #${p.number} recorded`,
  change_requested: (p) => `change requested${p.text ? `: ${p.text}` : ""}`,
  triage_started: () => "feedback handed to triage",
  feedback_routed: (p) => `feedback routed${p.routed_by === "agent" ? " by triage" : p.routed_by === "owner" ? " by the owner" : p.routed_by === "auto" ? " by auto-triage" : ""}: ${(p.routes ?? []).map((r: { back_to: string; reason?: string }) => `→ ${r.back_to}${r.reason ? ` (${r.reason})` : ""}`).join("; ")}${p.moved_to ? `, back to ${p.moved_to}` : ""}`,
  discussion_posted: (p) => `${p.kind === "suggestion" ? "suggestion" : "comment"} posted`,
  suggestion_decided: (p) => `suggestion #${p.item_id} ${String(p.decision).replace(/_/g, " ")}`,
  attachment_added: (p) => `file attached: ${p.name}`,
  run_escalated: (p) => `escalated: ${p.reason}`,
  run_resumed: () => "build resumed",
  run_completed: () => "build completed",
  agent_note: (p) => String(p.message ?? ""),
  run_paused: () => "build paused",
  run_unpaused: (p) => p.note ? `build resumed: ${p.note}` : "build resumed",
  action_blocked: (p) => `blocked: ${words(p.action)}`,
  teams_notified: (p) => `Teams notified: ${p.title}`,
  teams_failed: () => "Teams notification failed",
  teams_gave_up: () => "Teams notification gave up",
};

/** Readable text for an event, e.g. "Stage started: Build (tests first)". */
export const describeEvent = (e: RunEvent) =>
  upperFirst((DESCRIBE[e.type] ?? (() => e.type.replace(/_/g, " ")))(e.payload ?? {}));

/** Agent name from the pipeline in words, e.g. "repo-scout" -> "Repo scout agent". */
export const agentLabel = (agent: string) => `${upperFirst(agent.replace(/[-_]/g, " "))} agent`;

/** Who acted, in words stakeholders understand: "Fixer agent", "Build owner", "System". */
export const actorLabel = (e: RunEvent, view: RunView) => {
  if (e.actor_kind === "agent") {
    const agent = view.stages.find((s) => s.id === e.stage)?.agent;
    return agent ? agentLabel(agent) : "Agent";
  }
  if (e.actor_kind === "system") return "System";
  return e.actor === view.run.owner ? "Build owner" : e.actor;
};
