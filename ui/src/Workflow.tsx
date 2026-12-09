import { Icon, Tab, TabGroup, type TIconColor, type TIconName } from "@ceridianhcm/components";
import type { ReactNode } from "react";
import { Badge, type Tone } from "./components";
import type { RunView, StageView } from "./types";

export type StepStatus = "pending" | "inProgress" | "waitingForApproval" | "completed" | "needsHelp";

export interface WorkflowStep {
  id: string;
  label: string;
  summary: string;
  stages: string[];
}

// Groups the harness pipeline stages into the five steps shown in the dashboard.
export const STEPS: WorkflowStep[] = [
  { id: "discovery", label: "Discovery", summary: "Take in the idea, learn the repository, check the scope, write the spec and get it approved.", stages: ["intake", "repo_scan", "scope", "spec", "gate_spec"] },
  { id: "planning", label: "Planning", summary: "Design the solution, split it into tasks and get the plan approved.", stages: ["plan", "gate_plan"] },
  { id: "building", label: "Building", summary: "Write the tests first, then the code.", stages: ["build"] },
  { id: "testing", label: "Testing", summary: "Run the quality checks, the AI review and try the UI preview.", stages: ["quality", "review", "gate_preview"] },
  { id: "completed", label: "Completed", summary: "Open the pull request, get release approval and finish the build.", stages: ["pull_request", "gate_release", "done"] },
];

export const STATUS_META: Record<StepStatus, { label: string; tone: Tone; icon: TIconName; fill: TIconColor }> = {
  pending: { label: "Pending", tone: "neutral", icon: "circle", fill: "--evr-content-primary-lowemp" },
  inProgress: { label: "In progress", tone: "info", icon: "inProgress", fill: "--evr-content-status-informative-default" },
  waitingForApproval: { label: "Waiting for approval", tone: "warning", icon: "approval", fill: "--evr-content-status-warning-default" },
  completed: { label: "Completed", tone: "success", icon: "check", fill: "--evr-content-status-success-default" },
  needsHelp: { label: "Needs help", tone: "error", icon: "flag", fill: "--evr-content-status-error-default" },
};

export function stepStages(view: RunView, step: WorkflowStep): StageView[] {
  return step.stages.map((id) => view.stages.find((s) => s.id === id)).filter((s): s is StageView => Boolean(s));
}

export function stepOf(stageId: string | null | undefined): WorkflowStep | undefined {
  return STEPS.find((s) => stageId && s.stages.includes(stageId));
}

export function stepStatus(view: RunView, step: WorkflowStep): StepStatus {
  const stages = stepStages(view, step);
  if (view.run.status === "completed" || (stages.length && stages.every((s) => s.state === "done"))) return "completed";
  if (!stages.some((s) => s.state === "current")) return "pending";
  if (view.run.status === "waiting_approval") return "waitingForApproval";
  if (view.run.status === "escalated") return "needsHelp";
  return "inProgress";
}

/** Sub-stage to open when a step is clicked: the live one, otherwise the first. */
export function defaultStage(view: RunView, step: WorkflowStep): string {
  return stepStages(view, step).find((s) => s.state === "current")?.id ?? step.stages[0];
}

export type SideView = "activity" | "evidence";

function SideRow({ icon, label, caption, selected, onClick }: { icon: TIconName; label: string; caption: string; selected: boolean; onClick: () => void }) {
  return (
    <button type="button" className="br-wf__step" aria-current={selected ? "true" : undefined} onClick={onClick}>
      <span className="br-wf__marker" aria-hidden="true"><Icon name={icon} size="sm" fill="--evr-content-primary-lowemp" /></span>
      <span className="br-wf__text">
        <span className="evrBodyText1 evrBold">{label}</span>
        <span className="evrCaptionText br-muted">{caption}</span>
      </span>
    </button>
  );
}

export function WorkflowNav({ view, selectedStep, activeView, evidenceCount, onSelectStep, onSelectView }: {
  view: RunView;
  selectedStep: string | null;
  activeView: SideView | null;
  evidenceCount: number;
  onSelectStep: (step: WorkflowStep) => void;
  onSelectView: (view: SideView) => void;
}) {
  return (
    <div className="br-wf">
      <nav aria-label="Workflow">
        <span className="evrCaptionText evrBold br-wf__title">Workflow</span>
        <ol className="br-wf__list">
          {STEPS.map((step, i) => {
            const status = stepStatus(view, step);
            const meta = STATUS_META[status];
            return (
              <li key={step.id} data-status={status}>
                <button
                  type="button"
                  className="br-wf__step"
                  aria-current={!activeView && step.id === selectedStep ? "true" : undefined}
                  aria-label={`Step ${i + 1}: ${step.label}, ${meta.label}`}
                  onClick={() => onSelectStep(step)}
                >
                  <span className="br-wf__marker" data-status={status} aria-hidden="true">
                    {status === "pending"
                      ? <span className="evrCaptionText evrBold br-muted">{i + 1}</span>
                      : <Icon name={meta.icon} size="sm" fill={meta.fill} />}
                  </span>
                  <span className="br-wf__text" aria-hidden="true">
                    <span className="evrBodyText1 evrBold">{step.label}</span>
                    <span className="evrCaptionText br-muted">{meta.label}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      </nav>
      <nav aria-label="Activity">
        <span className="evrCaptionText evrBold br-wf__title">Activity</span>
        <SideRow icon="information" label="Activity log" caption={`${view.events.length} updates`}
          selected={activeView === "activity"} onClick={() => onSelectView("activity")} />
        <SideRow icon="file" label="Evidence" caption={`${evidenceCount} files`}
          selected={activeView === "evidence"} onClick={() => onSelectView("evidence")} />
      </nav>
    </div>
  );
}

export function StepHeader({ view, step }: { view: RunView; step: WorkflowStep }) {
  const index = STEPS.indexOf(step);
  const meta = STATUS_META[stepStatus(view, step)];
  return (
    <header className="br-step-head">
      <span className="evrCaptionText br-muted">Step {index + 1} of {STEPS.length}</span>
      <div className="br-step-head__title">
        <h2 className="evrHeading2">{step.label}</h2>
        <Badge tone={meta.tone} label={meta.label} />
      </div>
      <p className="evrBodyText2 br-muted">{step.summary}</p>
    </header>
  );
}

export function SubStageTabs({ view, step, active, onChange, children }: {
  view: RunView;
  step: WorkflowStep;
  active: string;
  onChange: (stageId: string) => void;
  children: (stage: StageView) => ReactNode;
}) {
  const stages = stepStages(view, step);
  if (stages.length === 1) return <>{children(stages[0])}</>;
  return (
    <TabGroup
      id={`substage-tabs-${step.id}`}
      activeId={`substage-${active}`}
      onActiveIdChange={(id) => onChange(id.replace(/^substage-/, ""))}
      textMap={{ ariaLabel: `${step.label} items`, viewAllAriaLabel: "View all items", overflowButtonPrevAriaLabel: "Previous", overflowButtonNextAriaLabel: "Next" }}
    >
      {stages.map((s) => (
        <Tab key={s.id} id={`substage-${s.id}`} label={s.title}>
          {s.id === active ? children(s) : null}
        </Tab>
      ))}
    </TabGroup>
  );
}
