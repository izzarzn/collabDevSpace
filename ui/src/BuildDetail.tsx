import {
  Avatar, Button, ContentContainer, Icon, IconButton, Modal, ModalBody, ModalFooter, ModalHeader, NotificationBanner, NotificationBannerBody,
  NotificationBannerFooter, NotificationBannerFooterActions, NotificationBannerHeader, Omnibar, TextField, Tooltip,
} from "@ceridianhcm/components";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, artifactUrl, attachmentUrl } from "./api";
import {
  CopyButton, Empty, ExternalLink, FileRow, capitalize, formatSize, InlineAlert, initials, PageState, PreviewDialog, safeHref, StatusBadge, timeAgo, upperFirst,
} from "./components";
import { Discussion } from "./Discussion";
import { actorLabel, describeEvent } from "./events";
import { REPORTS, ReportRow } from "./Report";
import { useManifest, useMe, useSettings } from "./hooks";
import { StagePanel, type Preview } from "./StagePanels";
import type { Manifest, Me, RunEvent, RunView } from "./types";
import { defaultStage, type SideView, STEPS, StepHeader, stepOf, SubStageTabs, WorkflowNav } from "./Workflow";

const TEXT_TYPES = new Set(["md", "txt", "json", "csv", "yaml", "yml", "log", "feature"]);

function Activity({ events, view }: { events: RunEvent[]; view: RunView }) {
  if (!events.length) return <Empty title="No activity yet" />;
  return (
    <ol className="br-activity">
      {events.slice().reverse().slice(0, 200).map((e) => (
        <li key={e.id} className="br-activity__item">
          {e.actor_kind === "human"
            ? <Avatar id={`act-${e.id}`} size="xs" initials={initials(e.actor)} title={e.actor} />
            : <span className="br-activity__icon" aria-hidden><Icon name={e.actor_kind === "agent" ? "bots" : "settings"} size="sm" /></span>}
          <div>
            <strong className="evrBodyText2 evrDemiBold">{actorLabel(e, view)}</strong>
            <p className="evrCaptionText">{capitalize(describeEvent(e))}</p>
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
        {REPORTS.map((r) => <ReportRow key={r.file} runId={view.run.id} report={r} />)}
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

function TerminatedBanner({ view }: { view: RunView }) {
  if (view.run.status !== "cancelled") return null;
  const event = view.events.filter((e) => e.type === "run_cancelled").pop();
  const reason = String(event?.payload.reason ?? "");
  return (
    <NotificationBanner id="terminated" status="info">
      <NotificationBannerHeader id="terminated-header"><span className="evrBodyText1 evrDemiBold">This build was terminated{event ? ` by ${event.actor}` : ""}</span></NotificationBannerHeader>
      <NotificationBannerBody id="terminated-body">{reason || "No agent will pick it up again. Start a new build to continue the work."}</NotificationBannerBody>
    </NotificationBanner>
  );
}

function TerminateButton({ view, me }: { view: RunView; me: Me }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const terminate = useMutation({
    mutationFn: () => api.cancel(view.run.id, reason.trim()),
    onSuccess: () => {
      setOpen(false);
      setReason("");
      void client.invalidateQueries({ queryKey: ["run", view.run.id] });
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });
  const finished = view.run.status === "completed" || view.run.status === "cancelled";
  if (finished || view.run.owner !== me.name) return null;
  const close = () => { setOpen(false); terminate.reset(); };
  return (
    <>
      <Button id="build-terminate" variant="secondaryNeutral" size="small" label="Terminate build" onClick={() => setOpen(true)} />
      <Modal id="terminate-dialog" size="sm" open={open} onClose={close} ariaLabelledBy="terminate-dialog-header">
        <ModalHeader id="terminate-dialog-header" title="Terminate build" onCloseButtonClick={close} closeButtonAriaLabel="Close" />
        <ModalBody id="terminate-dialog-body">
          <div className="br-dialog-form">
            <p className="evrBodyText2">Are you sure you want to terminate this build?</p>
            <TextField id="terminate-reason" label="Reason (optional)" value={reason} onChange={setReason} maxLength={1000} />
            {terminate.isError && <InlineAlert tone="error" onDismiss={() => terminate.reset()}>{(terminate.error as Error).message}</InlineAlert>}
          </div>
        </ModalBody>
        <ModalFooter id="terminate-dialog-footer">
          <div className="br-inline-actions br-inline-actions--split">
            <Button id="terminate-cancel" variant="secondaryNeutral" label="Cancel" onClick={close} />
            <Button id="terminate-confirm" variant="primary" label="Terminate" disabled={terminate.isPending} onClick={() => terminate.mutate()} />
          </div>
        </ModalFooter>
      </Modal>
    </>
  );
}

function PauseButton({ view, me }: { view: RunView; me: Me }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const paused = view.run.status === "paused";
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["run", view.run.id] });
    void client.invalidateQueries({ queryKey: ["runs"] });
  };
  const pause = useMutation({ mutationFn: () => api.pause(view.run.id), onSuccess: refresh });
  const resume = useMutation({
    mutationFn: () => api.unpause(view.run.id, note.trim()),
    onSuccess: () => {
      setOpen(false);
      setNote("");
      refresh();
    },
  });
  const canToggle = paused || ["active", "waiting_approval", "triage"].includes(view.run.status);
  if (!canToggle || view.run.owner !== me.name) return null;
  const close = () => { setOpen(false); resume.reset(); };
  return (
    <>
      <Button id="build-pause" variant="secondaryNeutral" size="small" label={paused ? "Resume" : "Pause build"}
        disabled={pause.isPending} onClick={() => (paused ? setOpen(true) : pause.mutate())} />
      {pause.isError && <InlineAlert tone="error" onDismiss={() => pause.reset()}>{(pause.error as Error).message}</InlineAlert>}
      <Modal id="resume-dialog" size="sm" open={open} onClose={close} ariaLabelledBy="resume-dialog-header">
        <ModalHeader id="resume-dialog-header" title="Resume build" onCloseButtonClick={close} closeButtonAriaLabel="Close" />
        <ModalBody id="resume-dialog-body">
          <div className="br-dialog-form">
            <TextField id="resume-note" label="Comments (optional)" value={note} onChange={setNote} maxLength={1000} />
            {resume.isError && <InlineAlert tone="error" onDismiss={() => resume.reset()}>{(resume.error as Error).message}</InlineAlert>}
          </div>
        </ModalBody>
        <ModalFooter id="resume-dialog-footer">
          <div className="br-inline-actions br-inline-actions--split">
            <Button id="resume-cancel" variant="secondaryNeutral" label="Cancel" onClick={close} />
            <Button id="resume-confirm" variant="primary" label="Resume" disabled={resume.isPending} onClick={() => resume.mutate()} />
          </div>
        </ModalFooter>
      </Modal>
    </>
  );
}

function SummaryStrip({ view }: { view: RunView }) {
  const run = view.run;
  return (
    <dl className="br-summary-strip">
      <div><dt className="evrCaptionText">Repository</dt><dd className="evrBodyText2"><Icon name="branch" size="sm" /><ExternalLink href={run.repo_url}>{run.repo_url.replace(/^https:\/\//, "")}</ExternalLink></dd></div>
      <div><dt className="evrCaptionText">Base branch</dt><dd className="evrBodyText2"><code>{run.base_branch}</code></dd></div>
      <div><dt className="evrCaptionText">Owner</dt><dd className="evrBodyText2">{run.owner}</dd></div>
      <div><dt className="evrCaptionText">Build ID</dt><dd className="evrBodyText2"><code>{run.id}</code></dd></div>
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
  const [preview, setPreview] = useState<{ name: string; text: string } | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const seenKey = `br_discussion_seen_${id}`;
  const [seen, setSeen] = useState(() => Number(localStorage.getItem(seenKey) ?? 0));
  const messageCount = view.data
    ? (view.data.run.data.discussion?.length ?? 0) + view.data.events.filter((e) => e.type === "teams_notified").length
    : 0;
  const unread = Math.max(messageCount - seen, 0);

  useEffect(() => {
    setSeen(Number(localStorage.getItem(seenKey) ?? 0));
  }, [seenKey]);

  // Everything is read while the window is open, including messages that arrive live.
  useEffect(() => {
    if (!chatOpen || !view.data) return;
    localStorage.setItem(seenKey, String(messageCount));
    setSeen(messageCount);
  }, [chatOpen, messageCount, seenKey, view.data]);
  const teamsUrl = settings.data?.teams_channel_url;

  const openPreview: Preview = (name, url) => {
    api.text(url).then((text) => setPreview({ name, text })).catch((e: Error) => setPreview({ name, text: e.message }));
  };

  return (
    <div className="br-page br-page--wide br-page--fill">
      <PageState loading={view.isLoading || me.isLoading} error={view.error ?? me.error}>
        {view.data && me.data && (() => {
          const v = view.data;
          const run = v.run;
          const currentStage = v.stages.find((s) => s.state === "current")?.id ?? v.stages[0]?.id;
          const requested = v.stages.find((s) => s.id === params.get("stage"))?.id;
          const selectedStage = requested ?? (run.status === "completed" ? "done" : currentStage);
          const selectedStep = stepOf(selectedStage) ?? STEPS[0];
          const sideView = params.get("view") === "activity" || params.get("view") === "evidence" ? params.get("view") as SideView : null;
          const evidenceCount = 2 + (manifest?.artifacts.length ?? 0) + (run.data.inputs?.files?.length ?? 0);
          const open = (run.data.discussion ?? []).filter((i) => i.status === "proposed" || i.status === "in_progress").length;

          return (
            <>
              <div className="br-page-header">
              <Omnibar
                id="build-omnibar"
                startSection={
                  <div className="br-omnibar-title">
                    <IconButton id="build-back" iconName="arrowLeft" variant="secondaryNeutral" ariaLabel="Back to Build Space" onClick={() => navigate("/")} />
                    <h1 className="evrHeading3">{upperFirst(run.title)}</h1>
                  </div>
                }
                endSection={
                  <div className="br-omnibar-actions">
                    <StatusBadge status={run.status} />
                    <PauseButton view={v} me={me.data} />
                    <TerminateButton view={v} me={me.data} />
                    {run.data.pull_request && (
                      <Button id="build-pr" variant="secondary" size="small" endIcon="linkNewWindow" label={`PR #${run.data.pull_request.number}`}
                        onClick={() => window.open(run.data.pull_request!.url, "_blank", "noopener,noreferrer")} />
                    )}
                  </div>
                }
              />
              </div>

              <SummaryStrip view={v} />
              <EscalationBanner view={v} me={me.data} />
              <TerminatedBanner view={v} />
              {run.current_stage === "intake" && run.status === "active" && (
                <div className="br-callout">
                  <Icon name="information" size="md" fill="--evr-content-status-informative-default" />
                  <span className="evrBodyText2">Agents run in VS Code. Ask the Conductor to pick this build up:</span>
                  <code>@conductor continue Build Room run {run.id}</code>
                  <CopyButton text={`@conductor continue Build Room run ${run.id}`} label="Copy" />
                </div>
              )}

              <div className={`br-workflow${chatOpen ? " br-workflow--chat" : ""}`}>
                <WorkflowNav
                  view={v}
                  selectedStep={selectedStep.id}
                  activeView={sideView}
                  evidenceCount={evidenceCount}
                  onSelectStep={(step) => setParams({ stage: step.id === selectedStep.id && !sideView ? selectedStage : defaultStage(v, step) }, { replace: true })}
                  onSelectView={(view) => setParams({ view }, { replace: true })}
                />

                <ContentContainer id="workflow-stage" density="spacious" className="br-workflow__main">
                  <div className="br-workflow__main-inner br-step-panel" key={sideView ?? selectedStep.id}>
                    {sideView === "activity" ? (
                      <>
                        <header className="br-step-head"><h2 className="evrHeading3">Activity Log</h2></header>
                        <Activity events={v.events} view={v} />
                      </>
                    ) : sideView === "evidence" ? (
                      <>
                        <header className="br-step-head"><h2 className="evrHeading3">Evidence</h2></header>
                        <Evidence view={v} manifest={manifest} onPreview={openPreview} />
                      </>
                    ) : (
                      <>
                        <StepHeader view={v} step={selectedStep} />
                        <SubStageTabs view={v} step={selectedStep} active={selectedStage} onChange={(stage) => setParams({ stage }, { replace: true })}>
                          {(stage) => <StagePanel key={stage.id} view={v} stage={stage} me={me.data} onPreview={openPreview} />}
                        </SubStageTabs>
                      </>
                    )}
                  </div>
                </ContentContainer>

                {chatOpen && (
                  <section id="discussion-window" className="br-chat" aria-label="Discussion">
                    <header className="br-chat__head">
                      <h2 className="evrHeading3">{open ? `Discussion (${open})` : "Discussion"}</h2>
                      <div className="br-chat__actions">
                        {safeHref(teamsUrl) && (
                          <ExternalLink href={teamsUrl} className="br-chat__teams evrBodyText2">
                            Teams channel<Icon name="linkNewWindow" size="sm" />
                          </ExternalLink>
                        )}
                        <IconButton id="discussion-close" iconName="x" variant="tertiaryNeutral" size="small" ariaLabel="Close discussion" onClick={() => setChatOpen(false)} />
                      </div>
                    </header>
                    <div className="br-chat__body">
                      <Discussion view={v} me={me.data} />
                    </div>
                  </section>
                )}
              </div>

              {!chatOpen && (
                <div className="br-chat-launcher">
                  <Tooltip id="discussion-open-tooltip" title={unread ? `Open discussion, ${unread} unread` : "Open discussion"} placement="leftCenter">
                    <IconButton id="discussion-open" iconName="chatBubbles" variant="primary" size="large" ariaLabel={unread ? `Open discussion, ${unread} unread` : "Open discussion"}
                      onClick={() => setChatOpen(true)} />
                  </Tooltip>
                  {unread > 0 && <span className="br-chat-launcher__count evrCaptionText evrBold" aria-hidden="true">{unread > 99 ? "99+" : unread}</span>}
                </div>
              )}
            </>
          );
        })()}
      </PageState>
      <PreviewDialog preview={preview} onClose={() => setPreview(null)} />
    </div>
  );
}
