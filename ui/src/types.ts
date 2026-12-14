export type RunStatus = "active" | "waiting_approval" | "escalated" | "paused" | "completed" | "cancelled" | "triage";
export type SuggestionStatus = "proposed" | "in_progress" | "approved" | "rejected";
export type SuggestionDecision = Exclude<SuggestionStatus, "proposed">;
export type DiscussionKind = "comment" | "suggestion";

export interface Me {
  name: string;
  role: string;
  permissions: string[];
}

export interface UiSettings {
  teams_channel_url: string | null;
  max_attachment_bytes: number;
}

export interface PipelineStage {
  id: string;
  title: string;
  agent: string | null;
  gate: boolean;
}

export interface Pipeline {
  name: string;
  stages: PipelineStage[];
}

export interface RepoInput {
  url: string;
  branch: string;
  role?: "target" | "reference";
}

export interface RepoBranches {
  default: string | null;
  branches: string[];
}

export interface LinkInput {
  url: string;
  title: string;
}

export interface AttachmentMeta {
  name: string;
  original: string;
  size: number;
  type: string;
  by: string;
  at: string;
}

export interface RunInputs {
  repos: RepoInput[];
  jira: string[];
  links: LinkInput[];
  files: AttachmentMeta[];
}

export interface DiscussionItem {
  id: number;
  kind: DiscussionKind;
  text: string;
  by: string;
  at: string;
  status?: SuggestionStatus;
  decided_by?: string;
  decided_at?: string;
  note?: string | null;
  change_id?: number;
}

interface RunBase {
  id: string;
  title: string;
  idea: string;
  repo_url: string;
  base_branch: string;
  branch: string;
  owner: string;
  status: RunStatus;
  current_stage: string;
  created_at: string;
  updated_at: string;
}

export interface RunSummary extends RunBase {
  pull_request_url: string | null;
  jira: string[];
  attachments: number;
  comments: number;
  open_suggestions: number;
}

export interface VersionedEntry {
  id: string;
  version: number;
  status: "active" | "superseded";
  triggered_by: string;
  superseded_by?: string;
  at?: string;
}

export interface SpecEntry extends VersionedEntry {
  path: string;
  acceptance_criteria: { id: string; text: string; ui?: boolean }[];
}

export interface PlanEntry extends VersionedEntry {
  path: string;
  tasks: { id: string; title: string; ac_ids: string[] }[];
}

export interface ChecksEntry extends VersionedEntry {
  attempt: number;
  sha: string;
  passed: boolean;
  summary: string;
  failed_attempts: number;
  tests: { source?: string | null; passed?: number | null; failed?: number | null; skipped?: number | null; total?: number | null };
  config_changes?: string[];
  ui_files?: string[];
  artifact_refs: string[];
}

export interface UiStep {
  action: string;
  target?: string;
  value?: string;
}

export interface UiEvidence {
  ac_id: string;
  method: "observed" | "code_read";
  result: "pass" | "fail";
  note?: string;
  url?: string;
  source?: "preview" | "local";
  steps?: UiStep[];
  expected?: string;
  observed?: string;
  console_errors?: string[];
  blocked_reason?: string;
}

export type UiCheckOutcome = "no_ui_change" | "passed" | "failed" | "blocked" | "needs_ui_criteria";

export interface UiCheckEntry extends VersionedEntry {
  sha: string;
  outcome: UiCheckOutcome;
  passed: boolean;
  ui_files: string[];
  results: UiEvidence[];
}

export interface SecurityFinding {
  scan: "open_source" | "code";
  severity: "critical" | "high" | "medium";
  id: string;
  package?: string;
  version?: string;
  fixed_version?: string;
  file?: string;
  line?: number | null;
  fix?: string;
}

export type SeverityCounts = Partial<Record<"critical" | "high" | "medium", number>>;

export interface SecurityTiming {
  round: "first" | "fix";
  scan_s?: number;
  fix_s?: number;
  checks_s?: number;
  check_attempts?: number;
  rescan_s?: number;
  total_s?: number;
}

export interface SecurityEntry extends VersionedEntry {
  sha: string;
  passed: boolean;
  counts: SeverityCounts;
  new_counts: SeverityCounts;
  blocking: SecurityFinding[];
  failed_rounds: number;
  scan_durations?: Partial<Record<"open_source" | "code", number>>;
  timing?: SecurityTiming;
  artifact_refs: string[];
}

export interface ReviewEntry extends VersionedEntry {
  passed: boolean;
  checklist: Record<string, boolean>;
  findings: string[];
  ui_evidence?: UiEvidence[];
  ui_files?: string[];
}

export interface RepoProfile {
  stack?: string[];
  commands?: Record<string, string | null>;
  conventions?: string;
  base_sha?: string;
  spec_kit?: { initialized?: boolean; constitution?: boolean; commands?: string[] };
}

export interface ScopeData {
  decision?: string;
  rounds_used?: number;
  checklist?: Record<string, boolean>;
  open_questions?: { id: string; text?: string; question?: string; checklist_item?: string; options?: string[]; recommended?: string }[];
  answers?: { question_id: string; answer: string }[];
  assumptions?: string[];
}

export interface Run extends RunBase {
  data: {
    inputs?: RunInputs;
    discussion?: DiscussionItem[];
    pull_request?: { url: string; number: number };
    repo_profile?: RepoProfile;
    scope?: ScopeData;
    spec?: SpecEntry[];
    plan?: PlanEntry[];
    ui_check?: UiCheckEntry[];
    checks?: ChecksEntry[];
    security?: SecurityEntry[];
    security_baseline?: { sha: string; counts: SeverityCounts; scan_durations?: Partial<Record<"open_source" | "code", number>>; artifact_ref?: string | null };
    review?: ReviewEntry[];
    feedback?: { gate?: string; back_to: string; level?: string; by: string; comment: string | null; at?: string; addressed?: boolean }[];
    change_requests?: { id: number; text: string; by: string; status: string; at: string }[];
    triages?: Triage[];
  };
}

export type RemediationLevel = "scope" | "tasks" | "code";

export interface TriageItem {
  id: number;
  source: string;
  text: string;
  by: string;
  allowed_levels: RemediationLevel[];
  default_level: RemediationLevel;
}

export interface Triage {
  id: string;
  status: "pending" | "routed" | "cancelled";
  items: TriageItem[];
}

export interface StartRunInput {
  title: string;
  idea: string;
  repos: RepoInput[];
  jira: string[];
  links: LinkInput[];
  client_key: string;
}

export interface StageView extends PipelineStage {
  state: "done" | "current" | "todo";
  preview?: boolean;
}

export interface PreviewInfo {
  available: boolean;
  reason?: string;
  sha?: string;
  root?: string;
  pages?: string[];
  entry?: string;
  url?: string;
  expires_in?: number;
  mocks?: number;
  /** Pages are limited to the ones this build changed. */
  scoped?: boolean;
}

export interface Approval {
  id: number;
  run_id: string;
  stage: string;
  status: string;
  requested_at: string;
  decided_by: string | null;
  decided_at: string | null;
  comment: string | null;
}

export interface RunEvent {
  id: number;
  run_id: string;
  type: string;
  stage: string | null;
  actor: string;
  actor_kind: string;
  // Event payloads differ per type; they are rendered defensively.
  payload: Record<string, any>;
  created_at: string;
}

export interface RunView {
  run: Run;
  stages: StageView[];
  current_agent: string | null;
  pending_approval: Approval | null;
  approvals: Approval[];
  current: {
    spec?: { acceptance_criteria: { id: string; text: string }[] } | null;
    plan?: { tasks: { id: string; title: string; ac_ids: string[] }[] } | null;
    checks?: { summary: string; passed: boolean } | null;
    review?: { passed: boolean } | null;
  };
  next_step: string;
  events: RunEvent[];
}

export interface ManifestEntry {
  id: string;
  kind: string;
  status: string;
  summary: string | null;
  triggered_by: string | null;
}

export interface ManifestStep {
  name: string;
  status: string;
  attempts: number;
  triggered_by: string | null;
  summary: string | null;
  entries: ManifestEntry[];
  artifact_refs: string[];
}

export interface Manifest {
  status: string;
  current_step: string | null;
  steps: ManifestStep[];
  artifacts: string[];
}
