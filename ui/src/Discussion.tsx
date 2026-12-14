import { Avatar, Button, HighlightedIcon, Icon, SegmentedButton, SegmentedButtonGroup, TextArea, TextField } from "@ceridianhcm/components";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "./api";
import { Empty, formatDate, initials, InlineAlert, SuggestionBadge } from "./components";
import type { DiscussionItem, DiscussionKind, Me, RunEvent, RunView, SuggestionDecision } from "./types";

type Entry = { kind: "item"; at: string; item: DiscussionItem } | { kind: "teams"; at: string; event: RunEvent };

const dayLabel = (at: string) => new Date(at).toLocaleDateString(undefined, { dateStyle: "medium" });
const timeLabel = (at: string) => new Date(at).toLocaleTimeString(undefined, { timeStyle: "short" });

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
            <Button id={`${id}-reject-cancel`} size="small" variant="secondary" label="Cancel" onClick={() => setRejecting(false)} />
          </div>
        </div>
      ) : (
        <div className="br-inline-actions">
          <Button id={`${id}-approve`} size="small" variant="primary" startIcon="check" label="Approve" disabled={decide.isPending}
            onClick={() => decide.mutate({ decision: "approved", note: "" })} />
          <Button id={`${id}-reject`} size="small" variant="secondary" startIcon="x" label="Reject" disabled={decide.isPending}
            onClick={() => setRejecting(true)} />
        </div>
      )}
      {decide.isError && <InlineAlert tone="error" onDismiss={() => decide.reset()}>{(decide.error as Error).message}</InlineAlert>}
    </div>
  );
}

function ItemCard({ item, runId, isOwner, mine }: { item: DiscussionItem; runId: string; isOwner: boolean; mine: boolean }) {
  const suggestion = item.kind === "suggestion";
  return (
    <li className={`br-message${mine ? " br-message--mine" : ""}`}>
      {!mine && <Avatar id={`avatar-${item.id}`} size="sm" initials={initials(item.by)} title={item.by} />}
      <div className="br-message__stack">
        <span className="br-message__meta evrCaptionText">
          {!mine && <strong>{item.by}</strong>}
          <time dateTime={item.at} title={formatDate(item.at)}>{timeLabel(item.at)}</time>
        </span>
        <div className="br-message__bubble">
          {suggestion && (
            <span className="br-message__kind evrCaptionText">
              <Icon name="sparkle" size="sm" fill="--evr-content-primary-lowemp" />Suggestion #{item.id}
              {item.status && <SuggestionBadge status={item.status} />}
            </span>
          )}
          <p className="br-message__text evrBodyText2">{item.text}</p>
          {suggestion && item.note && (
            <p className="br-message__note evrCaptionText" title={item.decided_at ? formatDate(item.decided_at) : undefined}>“{item.note}”</p>
          )}
          {suggestion && isOwner && <SuggestionControls runId={runId} item={item} />}
        </div>
      </div>
    </li>
  );
}

function TeamsCard({ event }: { event: RunEvent }) {
  return (
    <li className="br-message br-message--system">
      <HighlightedIcon id={`teams-${event.id}`} iconName="chatBubbles" fill="blue" size="xs" />
      <span className="evrCaptionText">
        <span className="br-sr-only">Teams notification: </span>
        <strong>{String(event.payload.title ?? "")}</strong>{event.payload.subtitle ? ` · ${String(event.payload.subtitle)}` : ""}
        {" · "}<time dateTime={event.created_at} title={formatDate(event.created_at)}>{timeLabel(event.created_at)}</time>
      </span>
    </li>
  );
}

export function Discussion({ view, me }: { view: RunView; me: Me }) {
  const client = useQueryClient();
  const run = view.run;
  const isOwner = run.owner === me.name;
  const canPost = me.permissions.includes("comment");
  const [kind, setKind] = useState<DiscussionKind>("comment");
  const postKind: DiscussionKind = isOwner ? "comment" : kind;
  const [text, setText] = useState("");

  const post = useMutation({
    mutationFn: () => api.postDiscussion(run.id, postKind, text.trim()),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: ["run", run.id] });
      void client.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  const items = run.data.discussion ?? [];
  const entries: Entry[] = [
    ...items.map((item) => ({ kind: "item" as const, at: item.at, item })),
    ...view.events.filter((e) => e.type === "teams_notified").map((event) => ({ kind: "teams" as const, at: event.created_at, event })),
  ].sort((a, b) => a.at.localeCompare(b.at));

  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [entries.length]);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (text.trim()) post.mutate();
  }

  return (
    <section className="br-discussion" aria-label="Discussion">
      <div className="br-discussion__scroll" ref={scrollRef}>
        <div className="br-discussion__head">
          <p className="evrCaptionText">
            {isOwner ? "You own this build: comment here, and approve or reject the team's suggestions. Approving rebuilds the plan." : `Only the owner (${run.owner}) can approve or reject suggestions.`}
          </p>
        </div>
        {entries.length === 0 ? (
          <Empty title="No messages yet" subtitle="Start the discussion below." />
        ) : (
          <ul className="br-messages">
            {entries.map((e, i) => {
              const day = dayLabel(e.at);
              return (
                <Fragment key={e.kind === "item" ? `i${e.item.id}` : `t${e.event.id}`}>
                  {(i === 0 || dayLabel(entries[i - 1].at) !== day) && <li className="br-messages__day evrCaptionText">{day}</li>}
                  {e.kind === "item"
                    ? <ItemCard item={e.item} runId={run.id} isOwner={isOwner} mine={e.item.by === me.name} />
                    : <TeamsCard event={e.event} />}
                </Fragment>
              );
            })}
          </ul>
        )}
      </div>
      {canPost && (
        <form className="br-discussion__composer" onSubmit={submit}>
          {!isOwner && (
            <div className="br-kind-switch">
              <SegmentedButtonGroup id="discussion-kind" ariaLabel="Message type" selectedOption={`discussion-kind-${kind}`}
                onChange={(id) => setKind(id.endsWith("suggestion") ? "suggestion" : "comment")}>
                <SegmentedButton id="discussion-kind-comment" label="Comment" icon="chatBubble" />
                <SegmentedButton id="discussion-kind-suggestion" label="Suggestion" icon="sparkle" />
              </SegmentedButtonGroup>
            </div>
          )}
          <TextArea id="discussion-text" label={postKind === "suggestion" ? "Your suggestion" : "Your comment"} value={text} onChange={setText} charLimit={2000}
            helpText={postKind === "suggestion" ? "Suggest a change to the plan. The owner can approve it to replan." : "Share a thought with the team."} />
          {postKind === "suggestion" && (run.status === "completed" || run.status === "cancelled") && <InlineAlert tone="info">This build is finished. Start a new build for further changes.</InlineAlert>}
          {post.isError && <InlineAlert tone="error" onDismiss={() => post.reset()}>{(post.error as Error).message}</InlineAlert>}
          <div className="br-inline-actions br-inline-actions--end">
            <Button id="discussion-send" type="submit" size="small" variant="primary" startIcon="send" label={postKind === "suggestion" ? "Suggest" : "Post"}
              disabled={!text.trim() || post.isPending || (postKind === "suggestion" && (run.status === "completed" || run.status === "cancelled"))} />
          </div>
        </form>
      )}
    </section>
  );
}
