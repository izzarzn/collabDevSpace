import { Avatar, Button, HighlightedIcon, Icon, SegmentedButton, SegmentedButtonGroup, TextArea, TextField } from "@ceridianhcm/components";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "./api";
import { Empty, formatDate, initials, InlineAlert, SuggestionBadge, TeamsLink } from "./components";
import type { DiscussionItem, DiscussionKind, Me, RunEvent, RunView, SuggestionDecision } from "./types";

type Entry = { kind: "item"; at: string; item: DiscussionItem } | { kind: "teams"; at: string; event: RunEvent };

function SuggestionControls({ runId, item }: { runId: string; item: DiscussionItem }) {
  const client = useQueryClient();
  const [rejecting, setRejecting] = useState(false);
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: ({ decision, note }: { decision: SuggestionDecision; note: string }) => api.decideSuggestion(runId, item.id, decision, note),
    onSuccess: () => {
      setRejecting(false);
      setNote("");
      void client.invalidateQueries({ queryKey: ["run", runId] });
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });
  if (item.status === "approved" || item.status === "rejected") return null;
  const id = `suggestion-${item.id}`;

  return (
    <div className="br-suggestion__controls">
      {rejecting ? (
        <div className="br-suggestion__reject">
          <TextField id={`${id}-note`} label="Why is this rejected?" required value={note} onChange={setNote} maxLength={1000} />
          <div className="br-inline-actions">
            <Button id={`${id}-reject-confirm`} size="small" variant="primary" label="Reject" disabled={!note.trim() || decide.isPending}
              onClick={() => decide.mutate({ decision: "rejected", note })} />
            <Button id={`${id}-reject-cancel`} size="small" variant="tertiaryNeutral" label="Cancel" onClick={() => setRejecting(false)} />
          </div>
        </div>
      ) : (
        <div className="br-inline-actions">
          <Button id={`${id}-approve`} size="small" variant="primary" startIcon="check" label="Approve and replan" disabled={decide.isPending}
            onClick={() => decide.mutate({ decision: "approved", note: "" })} />
          {item.status === "proposed" && (
            <Button id={`${id}-progress`} size="small" variant="secondaryNeutral" startIcon="inProgress" label="In progress" disabled={decide.isPending}
              onClick={() => decide.mutate({ decision: "in_progress", note: "" })} />
          )}
          <Button id={`${id}-reject`} size="small" variant="tertiaryNeutral" startIcon="x" label="Reject" disabled={decide.isPending}
            onClick={() => setRejecting(true)} />
        </div>
      )}
      {decide.isError && <InlineAlert tone="error" onDismiss={() => decide.reset()}>{(decide.error as Error).message}</InlineAlert>}
    </div>
  );
}

function ItemCard({ item, runId, isOwner }: { item: DiscussionItem; runId: string; isOwner: boolean }) {
  const suggestion = item.kind === "suggestion";
  return (
    <li className={`br-message${suggestion ? " br-message--suggestion" : ""}`}>
      <Avatar id={`avatar-${item.id}`} size="sm" initials={initials(item.by)} title={item.by} />
      <div className="br-message__body">
        <div className="br-message__meta">
          <strong className="evrBodyText2 evrDemiBold">{item.by}</strong>
          {suggestion && <span className="br-message__kind evrCaptionText"><Icon name="sparkle" size="sm" />Suggestion #{item.id}</span>}
          <time className="evrCaptionText" dateTime={item.at}>{formatDate(item.at)}</time>
          {suggestion && item.status && <SuggestionBadge status={item.status} />}
        </div>
        <p className="br-message__text evrBodyText2">{item.text}</p>
        {suggestion && item.decided_by && (
          <p className="br-message__decision evrCaptionText">
            {item.status === "in_progress" ? "Picked up" : item.status === "approved" ? "Approved" : "Rejected"} by {item.decided_by}
            {item.decided_at ? ` · ${formatDate(item.decided_at)}` : ""}
            {item.note ? ` · “${item.note}”` : ""}
            {item.status === "approved" ? " · the plan is being rebuilt" : ""}
          </p>
        )}
        {suggestion && isOwner && <SuggestionControls runId={runId} item={item} />}
      </div>
    </li>
  );
}

function TeamsCard({ event, teamsUrl }: { event: RunEvent; teamsUrl: string | null | undefined }) {
  return (
    <li className="br-message br-message--system">
      <HighlightedIcon id={`teams-${event.id}`} iconName="chatBubbles" fill="blue" size="xs" />
      <div className="br-message__body">
        <div className="br-message__meta">
          <strong className="evrBodyText2 evrDemiBold">Teams notification</strong>
          <time className="evrCaptionText" dateTime={event.created_at}>{formatDate(event.created_at)}</time>
          <TeamsLink url={teamsUrl} />
        </div>
        <p className="br-message__text evrBodyText2"><strong>{String(event.payload.title ?? "")}</strong>{event.payload.subtitle ? ` · ${String(event.payload.subtitle)}` : ""}</p>
      </div>
    </li>
  );
}

export function Discussion({ view, me, teamsUrl }: { view: RunView; me: Me; teamsUrl: string | null | undefined }) {
  const client = useQueryClient();
  const run = view.run;
  const isOwner = run.owner === me.name;
  const canPost = me.permissions.includes("comment");
  const [kind, setKind] = useState<DiscussionKind>("comment");
  const [text, setText] = useState("");
  const [filter, setFilter] = useState<"all" | "open">("all");

  const post = useMutation({
    mutationFn: () => api.postDiscussion(run.id, kind, text.trim()),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: ["run", run.id] });
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  const items = run.data.discussion ?? [];
  const open = items.filter((i) => i.status === "proposed" || i.status === "in_progress");
  const entries: Entry[] = [
    ...(filter === "open" ? open : items).map((item) => ({ kind: "item" as const, at: item.at, item })),
    ...(filter === "all" ? view.events.filter((e) => e.type === "teams_notified").map((event) => ({ kind: "teams" as const, at: event.created_at, event })) : []),
  ].sort((a, b) => a.at.localeCompare(b.at));

  function submit(event: FormEvent) {
    event.preventDefault();
    if (text.trim()) post.mutate();
  }

  return (
    <section className="br-discussion" aria-label="Discussion">
      <div className="br-discussion__head">
        <SegmentedButtonGroup id="discussion-filter" ariaLabel="Show" selectedOption={`discussion-filter-${filter}`}
          onChange={(id) => setFilter(id.endsWith("open") ? "open" : "all")}>
          <SegmentedButton id="discussion-filter-all" label={`All (${items.length})`} />
          <SegmentedButton id="discussion-filter-open" label={`Open suggestions (${open.length})`} />
        </SegmentedButtonGroup>
        <p className="evrCaptionText">
          {isOwner ? "You own this build: approve or reject suggestions. Approving rebuilds the plan." : `Only the owner (${run.owner}) can approve or reject suggestions.`}
        </p>
      </div>
      {entries.length === 0 ? (
        <Empty title={filter === "open" ? "No open suggestions" : "No messages yet"} subtitle={filter === "open" ? undefined : "Start the discussion below."} />
      ) : (
        <ul className="br-messages">
          {entries.map((e) => e.kind === "item"
            ? <ItemCard key={`i${e.item.id}`} item={e.item} runId={run.id} isOwner={isOwner} />
            : <TeamsCard key={`t${e.event.id}`} event={e.event} teamsUrl={teamsUrl} />)}
        </ul>
      )}
      {canPost && (
        <form className="br-discussion__composer" onSubmit={submit}>
          <SegmentedButtonGroup id="discussion-kind" ariaLabel="Message type" selectedOption={`discussion-kind-${kind}`}
            onChange={(id) => setKind(id.endsWith("suggestion") ? "suggestion" : "comment")}>
            <SegmentedButton id="discussion-kind-comment" label="Comment" icon="chatBubble" />
            <SegmentedButton id="discussion-kind-suggestion" label="Suggestion" icon="sparkle" />
          </SegmentedButtonGroup>
          <TextArea id="discussion-text" label={kind === "suggestion" ? "Your suggestion" : "Your comment"} value={text} onChange={setText} charLimit={2000}
            helpText={kind === "suggestion" ? "Suggest a change to the plan. The owner can approve it to replan." : "Share a thought with the team."} />
          {kind === "suggestion" && run.status === "completed" && <InlineAlert tone="info">This build is finished. Start a new build for further changes.</InlineAlert>}
          {post.isError && <InlineAlert tone="error" onDismiss={() => post.reset()}>{(post.error as Error).message}</InlineAlert>}
          <div className="br-inline-actions br-inline-actions--end">
            <Button id="discussion-send" type="submit" size="small" variant="primary" startIcon="send" label={kind === "suggestion" ? "Suggest" : "Post"}
              disabled={!text.trim() || post.isPending || (kind === "suggestion" && run.status === "completed")} />
          </div>
        </form>
      )}
    </section>
  );
}
