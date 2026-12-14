import {
  Button, ContentContainer, ContentContainerHeader, ContentContainerSection, Divider, HighlightedIcon, IconButton,
  Omnibar, SearchField, SimpleFilterControlGroup, SimpleFilterToggle, Tab, TabGroup, Tag, TextArea, TextField,
} from "@ceridianhcm/components";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "./api";
import { Badge, Empty, ExternalLink, formatSize, InlineAlert, PageState, plural, StatusBadge, TeamsLink, timeAgo, titleCase, upperFirst } from "./components";
import { useMe, usePipeline, useSettings } from "./hooks";
import type { LinkInput, RepoInput, RunStatus } from "./types";

const ACCEPT = ".md,.txt,.json,.csv,.yaml,.yml,.log,.feature,.pdf,.docx,.xlsx,.png,.jpg,.jpeg";
const MAX_FILES = 10;
const JIRA_KEY = /\b([A-Z][A-Z0-9]{1,15}-\d{1,7})\b/;
type Attaching = "repo" | "jira" | "link" | null;
const MAX_REFERENCES = 5;
// crypto.randomUUID only exists on https or localhost.
const clientKey = () => crypto.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

function PageOmnibar() {
  return (
    <div className="br-page-header">
      <Omnibar
        id="home-omnibar"
        startSection={
          <div className="br-omnibar-title">
            <HighlightedIcon id="home-omnibar-icon" iconName="home" fill="blue" size="sm" />
            <div><h1 className="evrHeading3">Build Space</h1><p className="evrCaptionText">Describe a feature, attach its context, and follow every build</p></div>
          </div>
        }
      />
    </div>
  );
}

function Composer() {
  const navigate = useNavigate();
  const me = useMe();
  const settings = useSettings();
  const fileInput = useRef<HTMLInputElement>(null);
  const [title, setTitle] = useState("");
  const [idea, setIdea] = useState("");
  const [repos, setRepos] = useState<RepoInput[]>([]);
  const target = repos.find((r) => r.role === "target");
  const references = repos.filter((r) => r.role === "reference");
  const [jira, setJira] = useState<string[]>([]);
  const [links, setLinks] = useState<LinkInput[]>([]);
  const [files, setFiles] = useState<File[]>([]);
  const [attaching, setAttaching] = useState<Attaching>(null);
  const [draft, setDraft] = useState({ url: "", branch: "main", key: "", title: "", refUrl: "", refBranch: "main" });
  const [notice, setNotice] = useState<string | null>(null);
  const [uploadErrors, setUploadErrors] = useState<{ runId: string; errors: string[] } | null>(null);
  const maxBytes = settings.data?.max_attachment_bytes ?? 5 * 1024 * 1024;
  const canStart = me.data?.permissions.includes("start_run") ?? false;

  const start = useMutation({
    mutationFn: async () => {
      const run = await api.startRun({ title: title.trim(), idea: idea.trim(), repos: [...(target ? [target] : []), ...references], jira, links, client_key: clientKey() });
      const errors: string[] = [];
      for (const file of files) {
        try {
          await api.upload(run.id, file);
        } catch (e) {
          errors.push(`${file.name}: ${(e as Error).message}`);
        }
      }
      return { run, errors };
    },
    onSuccess: ({ run, errors }) => {
      setTitle(""); setIdea(""); setRepos([]); setJira([]); setLinks([]); setFiles([]);
      if (errors.length) setUploadErrors({ runId: run.id, errors });
      else navigate(`/builds/${run.id}`);
    },
  });

  function addRepo(role: "target" | "reference") {
    setNotice(null);
    const raw = role === "target" ? draft.url : draft.refUrl;
    const url = raw.trim().replace(/\.git$/, "");
    if (!/^https:\/\/[^\s]+\/[^\s]+$/.test(url)) return setNotice("Use the repository's https URL, e.g. https://github.com/org/repo.");
    if (repos.some((r) => r.url === url && !(role === "target" && r.role === "target"))) return setNotice("That repository is already attached.");
    const branch = (role === "target" ? draft.branch : draft.refBranch).trim() || "main";
    // A new target replaces the old one: there is only one place to raise the pull request.
    setRepos(role === "target" ? [{ url, branch, role }, ...references] : [...repos, { url, branch, role }]);
    setDraft(role === "target" ? { ...draft, url, branch } : { ...draft, refUrl: "", refBranch: "main" });
  }

  function addAttachment() {
    setNotice(null);
    if (attaching === "jira") {
      const key = draft.key.trim().toUpperCase().match(JIRA_KEY)?.[1];
      if (!key) return setNotice("Enter a Jira key like DF-1234 or paste the ticket URL.");
      if (!jira.includes(key)) setJira([...jira, key]);
    } else if (attaching === "link") {
      const url = draft.url.trim();
      if (!/^https:\/\/\S+$/.test(url)) return setNotice("Links must start with https://.");
      setLinks([...links, { url, title: draft.title.trim() }]);
    }
    setDraft({ url: "", branch: "main", key: "", title: "", refUrl: "", refBranch: "main" });
    setAttaching(null);
  }

  function pickFiles(list: FileList | null) {
    setNotice(null);
    const picked = Array.from(list ?? []);
    const tooBig = picked.filter((f) => f.size > maxBytes);
    if (tooBig.length) setNotice(`Skipped (over ${formatSize(maxBytes)}): ${tooBig.map((f) => f.name).join(", ")}`);
    setFiles((current) => [...current, ...picked.filter((f) => f.size <= maxBytes && f.size > 0)].slice(0, MAX_FILES));
    if (fileInput.current) fileInput.current.value = "";
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    // Only the Start build button may start a build, never another button in the form.
    if ((event.nativeEvent as SubmitEvent).submitter?.id !== "start-build") return;
    if (title.trim().length < 3 || idea.trim().length < 5) return setNotice("Add a title (3+ characters) and describe the feature (5+ characters).");
    if (!target) return setNotice("Attach a target repository: agents build on its branch and raise the pull request there.");
    start.mutate();
  }

  const toggle = (kind: Attaching) => {
    setNotice(null);
    if (kind === "repo") setDraft((d) => ({ ...d, url: target?.url ?? "", branch: target?.branch ?? "main" }));
    else setDraft((d) => ({ ...d, url: "", title: "", key: "" }));
    setAttaching(attaching === kind ? null : kind);
  };
  const hasContext = repos.length + jira.length + links.length + files.length > 0;

  return (
    <form onSubmit={submit} aria-label="Start a build"
      onKeyDown={(e) => { if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault(); }}>
      <ContentContainer id="composer" density="standard">
        <ContentContainerSection id="composer-body">
          <ContentContainerHeader
            id="composer-header"
            title="What Should We Build?"
            subtitle="The agents scope, plan, build, test and open a pull request. Your team approves every gate."
            media={<HighlightedIcon id="composer-icon" iconName="sparkle" fill="purple" size="md" />}
            mediaAlignment="top"
          />
          <div className="br-stack">
            <TextField id="composer-title" label="Feature title" required value={title} onChange={setTitle} maxLength={120}
              helpText="Short, specific name, for example: Leave balance widget" />
            <TextArea id="composer-idea" label="Describe the feature" required value={idea} onChange={setIdea} charLimit={4000}
              helpText="Who it is for, what should change, the rules, and what done looks like." />

            {hasContext && (
              <ul className="br-chips" aria-label="Attached context">
                {repos.map((r, i) => (
                  <li key={r.url}><Tag id={`chip-repo-${i}`} label={`${r.role === "target" ? "Target" : "Reference"}: ${r.url.replace(/^https:\/\//, "")} @${r.branch}`}
                    startIcon={r.role === "target" ? "merge" : "branch"} status={r.role === "target" ? "success" : "info"}
                    removeButtonAriaLabel={`Remove ${r.url}`} onRemove={() => setRepos(repos.filter((_, j) => j !== i))} /></li>
                ))}
                {jira.map((k) => (
                  <li key={k}><Tag id={`chip-jira-${k}`} label={k} startIcon="ticket" status="info"
                    removeButtonAriaLabel={`Remove ${k}`} onRemove={() => setJira(jira.filter((j) => j !== k))} /></li>
                ))}
                {links.map((l, i) => (
                  <li key={`${l.url}-${i}`}><Tag id={`chip-link-${i}`} label={l.title || l.url} startIcon="link" status="info"
                    removeButtonAriaLabel={`Remove ${l.url}`} onRemove={() => setLinks(links.filter((_, j) => j !== i))} /></li>
                ))}
                {files.map((f, i) => (
                  <li key={`${f.name}-${i}`}><Tag id={`chip-file-${i}`} label={`${f.name} (${formatSize(f.size)})`} startIcon="file" status="info"
                    removeButtonAriaLabel={`Remove ${f.name}`} onRemove={() => setFiles(files.filter((_, j) => j !== i))} /></li>
                ))}
              </ul>
            )}

            {attaching === "repo" && (
              <div className="br-attach-form br-repo-form">
                <IconButton id="attach-repo-close" type="button" iconName="x" variant="tertiaryNeutral" ariaLabel="Close" className="br-repo-form__close" onClick={() => setAttaching(null)} />
                <section className="br-repo-form__row" aria-labelledby="repo-target-title">
                  <h3 id="repo-target-title" className="evrBodyText1 evrDemiBold">Target repository <span className="br-required" aria-hidden="true">*</span>
                    <span className="evrCaptionText br-muted"> · code changes and the pull request go here</span></h3>
                  <div className="br-repo-form__fields">
                    {/* No native `required`: the form's Start build checks the saved target instead. */}
                    <div className="br-attach-form__grow"><TextField id="attach-target-url" label="Repository URL" value={draft.url} onChange={(v) => setDraft({ ...draft, url: v })}
                      helpText={target ? "Saved as the target. Edit and select Update to change it." : "https://github.com/org/repo"} /></div>
                    <div className="br-attach-form__short"><TextField id="attach-target-branch" label="Base branch" value={draft.branch} onChange={(v) => setDraft({ ...draft, branch: v })} /></div>
                    <div className="br-attach-form__actions">
                      <Button id="attach-target-add" type="button" variant="secondary" size="medium" startIcon={target ? "refresh" : "add"} label={target ? "Update" : "Set target"} onClick={() => addRepo("target")} />
                    </div>
                  </div>
                </section>
                <Divider variant="lowEmp" className="br-divider" />
                <section className="br-repo-form__row" aria-labelledby="repo-ref-title">
                  <h3 id="repo-ref-title" className="evrBodyText1 evrDemiBold">Reference repositories
                    <span className="evrCaptionText br-muted"> · optional, read-only code to learn from ({references.length}/{MAX_REFERENCES})</span></h3>
                  <div className="br-repo-form__fields">
                    <div className="br-attach-form__grow"><TextField id="attach-ref-url" label="Repository URL" value={draft.refUrl} onChange={(v) => setDraft({ ...draft, refUrl: v })}
                      helpText="https://github.com/org/shared-library" disabled={references.length >= MAX_REFERENCES} /></div>
                    <div className="br-attach-form__short"><TextField id="attach-ref-branch" label="Branch" value={draft.refBranch} onChange={(v) => setDraft({ ...draft, refBranch: v })}
                      disabled={references.length >= MAX_REFERENCES} /></div>
                    <div className="br-attach-form__actions">
                      <Button id="attach-ref-add" type="button" variant="secondary" size="medium" startIcon="add" label="Add reference" disabled={references.length >= MAX_REFERENCES} onClick={() => addRepo("reference")} />
                    </div>
                  </div>
                </section>
              </div>
            )}

            {attaching && attaching !== "repo" && (
              <div className="br-attach-form">
                {attaching === "jira" && (
                  <div className="br-attach-form__grow"><TextField id="attach-jira" label="Jira ticket" value={draft.key} onChange={(v) => setDraft({ ...draft, key: v })} helpText="DF-1234 or the ticket URL" /></div>
                )}
                {attaching === "link" && <>
                  <div className="br-attach-form__grow"><TextField id="attach-link-url" label="Document URL" value={draft.url} onChange={(v) => setDraft({ ...draft, url: v })} helpText="Confluence, Figma, SharePoint (https)" /></div>
                  <div className="br-attach-form__short"><TextField id="attach-link-title" label="Title" value={draft.title} onChange={(v) => setDraft({ ...draft, title: v })} /></div>
                </>}
                <div className="br-attach-form__actions">
                  <Button id="attach-add" type="button" variant="secondary" size="medium" startIcon="add" label="Add" onClick={addAttachment} />
                  <IconButton id="attach-cancel" type="button" iconName="x" variant="tertiaryNeutral" ariaLabel="Cancel" onClick={() => setAttaching(null)} />
                </div>
              </div>
            )}

            {notice && <InlineAlert tone="warning" onDismiss={() => setNotice(null)}>{notice}</InlineAlert>}
            {start.isError && <InlineAlert tone="error" onDismiss={() => start.reset()}>{(start.error as Error).message}</InlineAlert>}
            {uploadErrors && (
              <InlineAlert tone="warning" onDismiss={() => setUploadErrors(null)}>
                The build started, but some files were not attached: {uploadErrors.errors.join("; ")}{" "}
                <Link className="evrHyperlink" to={`/builds/${uploadErrors.runId}`}>Open the build</Link>
              </InlineAlert>
            )}
            {!canStart && me.data && <InlineAlert tone="info">Your role ({me.data.role}) can follow and discuss builds, but cannot start one.</InlineAlert>}
          </div>
        </ContentContainerSection>
        <Divider variant="lowEmp" className="br-divider" />
        <div className="br-card-footer">
          <div className="br-card-footer__start" role="group" aria-label="Attach context">
            <Button id="attach-repo" type="button" variant="tertiary" size="small" startIcon="branch" label="Repository" onClick={() => toggle("repo")} />
            <Button id="attach-jira-btn" type="button" variant="tertiary" size="small" startIcon="ticket" label="Jira ticket" onClick={() => toggle("jira")} />
            <Button id="attach-link" type="button" variant="tertiary" size="small" startIcon="link" label="Document link" onClick={() => toggle("link")} />
            <Button id="attach-files" type="button" variant="tertiary" size="small" startIcon="attach" label="Files" disabled={files.length >= MAX_FILES} onClick={() => fileInput.current?.click()} />
            <input ref={fileInput} type="file" multiple hidden accept={ACCEPT} onChange={(e) => pickFiles(e.target.files)} />
          </div>
          <Button id="start-build" type="submit" variant="primary" endIcon="arrowRight" label={start.isPending ? "Starting…" : "Start build"} disabled={!canStart || start.isPending} />
        </div>
        <p className="br-card-note evrCaptionText">
          Files: Markdown, text, JSON, CSV, YAML, PDF, Word, Excel or images, up to {formatSize(maxBytes)} each, {MAX_FILES} per build. Never attach secrets or real employee data.
        </p>
      </ContentContainer>
    </form>
  );
}

const STATUS_TABS: { id: "all" | RunStatus; label: string }[] = [
  { id: "all", label: "All" },
  { id: "active", label: "In progress" },
  { id: "waiting_approval", label: "Waiting for approval" },
  { id: "escalated", label: "Needs help" },
  { id: "paused", label: "Paused" },
  { id: "completed", label: "Completed" },
  { id: "cancelled", label: "Terminated" },
];

function BuildHistory() {
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  const pipeline = usePipeline();
  const settings = useSettings();
  const me = useMe();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState<"all" | RunStatus>("all");
  const [mine, setMine] = useState(false);
  const [params] = useSearchParams();
  const focused = params.get("build");

  // Opened from "Recent builds": clear the filters so the row is visible, then bring it into view.
  useEffect(() => {
    if (!focused) return;
    setQuery("");
    setTab("all");
    setMine(false);
  }, [focused]);
  useEffect(() => {
    if (focused && runs.data) document.getElementById(`history-row-${focused}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [focused, runs.data]);

  const stageTitle = useMemo(() => {
    const titles = new Map(pipeline.data?.stages.map((s) => [s.id, titleCase(s.title)]) ?? []);
    return (id: string) => titles.get(id) ?? id;
  }, [pipeline.data]);

  const list = runs.data ?? [];
  const tabOf = (r: { status: RunStatus }) => (r.status === "triage" ? "active" : r.status);
  const count = (s: "all" | RunStatus) => (s === "all" ? list.length : list.filter((r) => tabOf(r) === s).length);
  const myCount = list.filter((r) => r.owner === me.data?.name).length;
  const filtered = list.filter((r) => {
    const text = `${r.title} ${r.id} ${r.owner} ${r.jira.join(" ")}`.toLowerCase();
    return (!query || text.includes(query.toLowerCase())) && (tab === "all" || tabOf(r) === tab) && (!mine || r.owner === me.data?.name);
  });

  return (
    <ContentContainer id="history" density="standard">
      <ContentContainerSection id="history-body">
        <ContentContainerHeader
          id="history-header"
          title={`Build History (${list.length})`}
          subtitle="Every feature build, its stage, discussion and pull request"
          media={<HighlightedIcon id="history-icon" iconName="list" fill="teal" size="md" />}
          mediaAlignment="top"
        />
        <div className="br-stack">
          <TabGroup
            id="history-tabs"
            activeId={`history-tab-${tab}`}
            onActiveIdChange={(id) => setTab(id.replace("history-tab-", "") as "all" | RunStatus)}
            textMap={{ ariaLabel: "Filter builds by status", viewAllAriaLabel: "View all statuses", overflowButtonPrevAriaLabel: "Previous", overflowButtonNextAriaLabel: "Next" }}
          >
            {STATUS_TABS.map((t) => <Tab key={t.id} id={`history-tab-${t.id}`} label={`${t.label} (${count(t.id)})`} />)}
          </TabGroup>
          <div className="br-filterbar">
            <div className="br-filterbar__search">
              <SearchField id="history-search" placeholder="Search by title, owner or Jira key" inputValue={query} onInputValueChange={setQuery}
                onClear={() => setQuery("")} textMap={{ ariaLabel: "Search builds", clearButtonAriaLabel: "Clear search" }} />
            </div>
            <SimpleFilterControlGroup id="history-filters" ariaLabel="Build filters">
              <SimpleFilterToggle id="history-mine" selected={mine} onClick={() => setMine(!mine)}>{`My builds (${myCount})`}</SimpleFilterToggle>
            </SimpleFilterControlGroup>
          </div>
          <PageState loading={runs.isLoading} error={runs.error}>
            {filtered.length === 0 ? (
              <Empty title={list.length ? "No builds match these filters" : "No builds yet"} subtitle={list.length ? "Try another tab or search." : "Describe a feature above to start the first one."} />
            ) : (
              <div className="br-table-wrap">
                <table className="br-table">
                  <thead>
                    <tr><th scope="col">Build</th><th scope="col">Owner</th><th scope="col">Stage</th><th scope="col" className="br-col-inset">Status</th><th scope="col">Discussion</th><th scope="col">Updated</th><th scope="col"><span className="br-sr-only">Links</span></th></tr>
                  </thead>
                  <tbody>
                    {filtered.map((r) => (
                      <tr key={r.id} id={`history-row-${r.id}`} className={r.id === focused ? "is-focused" : undefined} onClick={() => navigate(`/builds/${r.id}`)}>
                        <td>
                          <Link className="br-table__title evrBodyText2 evrDemiBold" to={`/builds/${r.id}`} onClick={(e) => e.stopPropagation()}>{upperFirst(r.title)}</Link>
                          <div className="br-table__meta"><code className="evrCaptionText">{r.id}</code>{r.jira.map((k) => <Badge key={k} tone="neutral" label={k} />)}
                            {r.attachments > 0 && <span className="evrCaptionText">{r.attachments} file{r.attachments > 1 ? "s" : ""}</span>}</div>
                        </td>
                        <td>{r.owner}</td>
                        <td>{stageTitle(r.current_stage)}</td>
                        <td><StatusBadge status={r.status} /></td>
                        <td>
                          <span className="evrCaptionText">{r.comments} message{r.comments === 1 ? "" : "s"}</span>
                          {r.open_suggestions > 0 && <> <Badge tone="warning" label={plural(r.open_suggestions, "open suggestion")} /></>}
                        </td>
                        <td className="br-nowrap" title={r.updated_at}>{timeAgo(r.updated_at)}</td>
                        <td className="br-table__links" onClick={(e) => e.stopPropagation()}>
                          {r.pull_request_url && <ExternalLink href={r.pull_request_url}>PR</ExternalLink>}
                          <TeamsLink url={settings.data?.teams_channel_url} label={`Teams notifications for ${r.title}`} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </PageState>
        </div>
      </ContentContainerSection>
    </ContentContainer>
  );
}

export function Home() {
  return (
    <div className="br-page">
      <PageOmnibar />
      <Composer />
      <BuildHistory />
    </div>
  );
}
