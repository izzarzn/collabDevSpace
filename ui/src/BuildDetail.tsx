import {
  Avatar, Button, ContentContainer, FormStepper, Icon, IconButton, NotificationBanner, NotificationBannerBody,
  NotificationBannerFooter, NotificationBannerFooterActions, NotificationBannerHeader, Omnibar, Tab, TabGroup,
  type TFormStepperStep,
} from "@ceridianhcm/components";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, artifactUrl, attachmentUrl, viewUrl } from "./api";
import {
  CopyButton, Empty, ExternalLink, FileRow, formatSize, initials, PageState, PreviewDialog, StatusBadge, TeamsLink, timeAgo,
} from "./components";
import { Discussion } from "./Discussion";
import { useManifest, useMe, useSettings } from "./hooks";
import { StagePanel, type Preview } from "./StagePanels";
import type { Manifest, Me, RunEvent, RunView } from "./types";

const TEXT_TYPES = new Set(["md", "txt", "json", "csv", "yaml", "yml", "log", "feature"]);

const DESCRIBE: Record<string, (p: Record<string, any>) => string> = {
  run_started: () => "build started",
  stage_started: (p) => `stage started: ${p.title ?? ""}`,
  stage_completed: (p) => `stage completed${p.summary ? `: ${p.summary}` : ""}`,
  repo_scanned: (p) => `repo scanned: ${(p.stack ?? []).join(", ")}`,
  conventions_recorded: () => "repo conventions recorded",
  feature_context_retrieved: (p) => `Knowledge Graph: ${p.status}${p.files_verified != null ? `, ${p.files_verified} files verified` : ""}${p.reason ? ` (${p.reason})` : ""}`,
  feature_context_recorded: (p) => `feature context recorded from ${p.source}: ${p.files?.length ?? 0} files, ${p.files_inspected} inspected`,
  scope_assessed: (p) => `scope check: ${p.decision}`,
  clarifications_recorded: () => "clarifications recorded",
  spec_submitted: (p) => `spec submitted (${p.acceptance_criteria?.length ?? 0} criteria)`,
  plan_submitted: (p) => `plan submitted (${p.tasks?.length ?? 0} tasks)`,
  approval_requested: (p) => `approval requested: ${p.gate}`,
  approval_approved: (p) => `approved: ${p.gate}`,
  approval_rejected: (p) => `rejected: ${p.gate} - ${p.comment}`,
  checks_completed: (p) => `checks ${p.passed ? "passed" : "failed"} (attempt ${p.attempt})`,
  entries_superseded: (p) => `superseded ${(p.entries ?? []).join(", ")}`,
  review_passed: () => "AI review passed",
  review_failed: () => "AI review found issues",
  pull_request_recorded: (p) => `pull request #${p.number} recorded`,
  change_requested: () => "change requested",
  discussion_posted: (p) => `${p.kind === "suggestion" ? "suggestion" : "comment"} posted`,
  suggestion_decided: (p) => `suggestion #${p.item_id} ${String(p.decision).replace("_", " ")}`,
  attachment_added: (p) => `file attached: ${p.name}`,
  run_escalated: (p) => `escalated: ${p.reason}`,
  run_resumed: () => "build resumed",
  run_completed: () => "build completed",
  agent_note: (p) => String(p.message ?? ""),
  action_blocked: (p) => `blocked: ${p.action}`,
  teams_notified: (p) => `Teams notified: ${p.title}`,
  teams_failed: () => "Teams notification failed",
  teams_gave_up: () => "Teams notification gave up",
};

function Activity({ events }: { events: RunEvent[] }) {
  if (!events.length) return <Empty title="No activity yet" />;
  return (
    <ol className="br-activity">
      {events.slice().reverse().slice(0, 200).map((e) => (
        <li key={e.id} className="br-activity__item">
          {e.actor_kind === "human"
            ? <Avatar id={`act-${e.id}`} size="xs" initials={initials(e.actor)} title={e.actor} />
            : <span className="br-activity__icon" aria-hidden><Icon name={e.actor_kind === "agent" ? "bots" : "settings"} size="sm" /></span>}
          <div>
            <strong className="evrBodyText2 evrDemiBold">{e.actor}</strong>
            <p className="evrCaptionText">{(DESCRIBE[e.type] ?? (() => e.type.replace(/_/g, " ")))(e.payload ?? {})}</p>
            <small className="evrCaptionText br-muted" title={e.created_at}>{timeAgo(e.created_at)}</small>
          </div>
        </li>
      ))}
    </ol>
  );
}

function Evidence({ view, manifest, onPreview }: { view: RunView; manifest: Manifest | null; onPreview: Preview }) {
  const files = view.run.data.inputs?.files ?? [];
  return (
    <div className="br-evidence">
      <h3 className="evrHeading4">Reports</h3>
      <ul className="br-file-list">
        <FileRow name="stakeholder_summary.md" url={viewUrl(view.run.id, "stakeholder_summary.md")} onPreview={onPreview} />
        <FileRow name="dev_report.md" url={viewUrl(view.run.id, "dev_report.md")} onPreview={onPreview} />
      </ul>
      <h3 className="evrHeading4">Artifacts</h3>
      {manifest?.artifacts.length ? (
        <ul className="br-file-list">{manifest.artifacts.map((ref) => <FileRow key={ref} name={ref} url={artifactUrl(view.run.id, ref)} onPreview={onPreview} />)}</ul>
      ) : <p className="evrBodyText2 br-muted">No artifacts yet.</p>}
      <h3 className="evrHeading4">Attachments</h3>
      {files.length ? (
        <ul className="br-file-list">{files.map((f) => <FileRow key={f.name} name={f.name} url={attachmentUrl(view.run.id, f.name)} meta={formatSize(f.size)} previewable={TEXT_TYPES.has(f.type)} onPreview={onPreview} />)}</ul>
      ) : <p className="evrBodyText2 br-muted">No files attached.</p>}
    </div>
  );
}

function EscalationBanner({ view, me }: { view: RunView; me: Me }) {
  const client = useQueryClient();
  const resume = useMutation({
    mutationFn: () => api.resume(view.run.id),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["run", view.run.id] }),
  });
  if (view.run.status !== "escalated") return null;
  const reason = view.events.filter((e) => e.type === "run_escalated").pop()?.payload.reason;
  const canResume = me.permissions.includes("resume_run") && !resume.isPending;
  return (
    <NotificationBanner id="escalation" status="error">
      <NotificationBannerHeader id="escalation-header"><span className="evrBodyText1 evrDemiBold">The build stopped and needs help</span></NotificationBannerHeader>
      <NotificationBannerBody id="escalation-body">{String(reason ?? "")}{resume.isError ? ` (${(resume.error as Error).message})` : ""}</NotificationBannerBody>
      {canResume && (
        <NotificationBannerFooter id="escalation-footer">
          <NotificationBannerFooterActions id="escalation-actions" primaryAction={{ id: "escalation-resume", label: "Resume build", onClick: () => resume.mutate() }} />
        </NotificationBannerFooter>
      )}
    </NotificationBanner>
  );
}

function SummaryStrip({ view }: { view: RunView }) {
  const run = view.run;
  const checks = run.data.checks;
  const latest = Array.isArray(checks) ? checks[checks.length - 1] : undefined;
  return (
    <dl className="br-summary-strip">
      <div><dt className="evrCaptionText">Repository</dt><dd className="evrBodyText2"><Icon name="branch" size="sm" /><ExternalLink href={run.repo_url}>{run.repo_url.replace(/^https:\/\//, "")}</ExternalLink></dd></div>
      <div><dt className="evrCaptionText">Base branch</dt><dd className="evrBodyText2"><code>{run.base_branch}</code></dd></div>
      <div><dt className="evrCaptionText">Base SHA</dt><dd className="evrBodyText2"><code>{run.data.repo_profile?.base_sha?.slice(0, 12) ?? "Not analyzed"}</code></dd></div>
      <div><dt className="evrCaptionText">Latest source</dt><dd className="evrBodyText2"><code>{latest?.sha?.slice(0, 12) ?? "No commits checked"}</code></dd></div>
      <div><dt className="evrCaptionText">Updated</dt><dd className="evrBodyText2" title={run.updated_at}>{timeAgo(run.updated_at)}</dd></div>
    </dl>
  );
}

export function BuildDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const me = useMe();
  const settings = useSettings();
  const view = useQuery({ queryKey: ["run", id], queryFn: () => api.run(id), enabled: Boolean(id) });
  const manifest = useManifest(id);
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState("build-tab-discussion");
  const [preview, setPreview] = useState<{ name: string; text: string } | null>(null);
  const teamsUrl = settings.data?.teams_channel_url;

  const openPreview: Preview = (name, url) => {
    api.text(url).then((text) => setPreview({ name, text })).catch((e: Error) => setPreview({ name, text: e.message }));
  };

  return (
    <div className="br-page br-page--wide">
      <PageState loading={view.isLoading || me.isLoading} error={view.error ?? me.error}>
        {view.data && me.data && (() => {
          const v = view.data;
          const run = v.run;
          const currentIndex = Math.max(v.stages.findIndex((s) => s.state === "current"), 0);
          const requested = v.stages.findIndex((s) => s.id === params.get("stage"));
          const selectedIndex = requested >= 0 ? requested : run.status === "completed" ? v.stages.length - 1 : currentIndex;
          const selected = v.stages[selectedIndex];
          const open = (run.data.discussion ?? []).filter((i) => i.status === "proposed" || i.status === "in_progress").length;
          const steps: TFormStepperStep[] = v.stages.map((s) => ({
            id: `stage-step-${s.id}`,
            label: s.title,
            status: s.state === "done" || run.status === "completed" ? "complete" : s.state === "current" ? "partial" : "incomplete",
          }));

          return (
            <>
              <Omnibar
                id="build-omnibar"
                startSection={
                  <div className="br-omnibar-title">
                    <IconButton id="build-back" iconName="arrowLeft" variant="secondaryNeutral" ariaLabel="Back to Build space" onClick={() => navigate("/")} />
                    <div>
                      <h1 className="evrHeading3">{run.title}</h1>
                      <p className="evrCaptionText"><code>{run.id}</code> · owner {run.owner} · <code>{run.branch}</code></p>
                    </div>
                  </div>
                }
                endSection={
                  <div className="br-omnibar-actions">
                    <StatusBadge status={run.status} />
                    {run.data.pull_request && (
                      <Button id="build-pr" variant="secondary" size="small" endIcon="linkNewWindow" label={`PR #${run.data.pull_request.number}`}
                        onClick={() => window.open(run.data.pull_request!.url, "_blank", "noopener,noreferrer")} />
                    )}
                    <TeamsLink url={teamsUrl} label="Open Teams channel for notifications" />
                  </div>
                }
              />

              <SummaryStrip view={v} />
              <EscalationBanner view={v} me={me.data} />
              {run.current_stage === "intake" && run.status === "active" && (
                <div className="br-callout">
                  <Icon name="information" size="md" fill="--evr-content-status-informative-default" />
                  <span className="evrBodyText2">Agents run in VS Code. Ask the Conductor to pick this build up:</span>
                  <code>@conductor continue Build Room run {run.id}</code>
                  <CopyButton text={`@conductor continue Build Room run ${run.id}`} label="Copy" />
                </div>
              )}

              <div className="br-workflow">
                <ContentContainer id="workflow-rail" className="br-workflow__rail">
                  <div className="br-workflow__rail-inner">
                    <p className="evrCaptionText evrDemiBold br-rail-title">WORKFLOW · {v.stages.length} STAGES</p>
                    <FormStepper
                      id="stage-stepper"
                      variant="vertical"
                      steps={steps}
                      activeStepIndex={selectedIndex}
                      onActiveStepIndexChange={(i) => setParams({ stage: v.stages[i].id }, { replace: true })}
                      textMap={{ ariaLabel: "Build stages", stepXofY: "Stage {0} of {1}", incompleteLabel: "Pending", partialLabel: "In progress", completeLabel: "Passed" }}
                    />
                  </div>
                </ContentContainer>

                <ContentContainer id="workflow-stage" density="spacious" className="br-workflow__main">
                  <div className="br-workflow__main-inner">
                    <StagePanel key={selected.id} view={v} stage={selected} me={me.data} onPreview={openPreview} />
                  </div>
                </ContentContainer>

                <ContentContainer id="workflow-aside" className="br-workflow__aside">
                  <TabGroup
                    id="build-tabs"
                    activeId={tab}
                    onActiveIdChange={setTab}
                    textMap={{ ariaLabel: "Build conversation", viewAllAriaLabel: "View all tabs", overflowButtonPrevAriaLabel: "Previous", overflowButtonNextAriaLabel: "Next" }}
                  >
                    <Tab id="build-tab-discussion" label={open ? `Discussion (${open})` : "Discussion"}>
                      <Discussion view={v} me={me.data} teamsUrl={teamsUrl} />
                    </Tab>
                    <Tab id="build-tab-activity" label="Activity">
                      <Activity events={v.events} />
                    </Tab>
                    <Tab id="build-tab-evidence" label="Evidence">
                      <Evidence view={v} manifest={manifest} onPreview={openPreview} />
                    </Tab>
                  </TabGroup>
                </ContentContainer>
              </div>
            </>
          );
        })()}
      </PageState>
      <PreviewDialog preview={preview} onClose={() => setPreview(null)} />
    </div>
  );
}
