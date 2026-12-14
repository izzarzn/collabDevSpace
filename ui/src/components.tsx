import {
  Avatar, Button, EmptyState, HighlightedIcon, Icon, IconButton, Modal, ModalBody, ModalHeader, NotificationBanner,
  NotificationBannerBody, Popover, PopoverBody, PopoverFooter, PopoverHeader, Spinner, Tag, Tooltip, type TTagStatus,
} from "@ceridianhcm/components";
import { useId, useRef, useState, type ReactNode } from "react";
import { api, session } from "./api";
import type { Me, RunStatus, SuggestionStatus } from "./types";

export type Tone = "success" | "info" | "warning" | "error" | "neutral";

/** Everest components need plain string ids; React's useId contains colons. */
export function useEvrId(prefix: string): string {
  return `${prefix}-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

const TAG_STATUS: Record<Tone, TTagStatus> = { success: "success", info: "info", warning: "warning", error: "error", neutral: "default" };

const RUN_STATUS: Record<RunStatus, { label: string; tone: Tone }> = {
  active: { label: "In progress", tone: "info" },
  waiting_approval: { label: "Waiting for approval", tone: "warning" },
  escalated: { label: "Needs help", tone: "error" },
  paused: { label: "Paused", tone: "neutral" },
  completed: { label: "Completed", tone: "success" },
  cancelled: { label: "Terminated", tone: "neutral" },
  triage: { label: "Routing feedback", tone: "info" },
};

const SUGGESTION_STATUS: Record<SuggestionStatus, { label: string; tone: Tone }> = {
  proposed: { label: "Proposed", tone: "neutral" },
  in_progress: { label: "In progress", tone: "info" },
  approved: { label: "Approved", tone: "success" },
  rejected: { label: "Rejected", tone: "error" },
};

/** "run_started" -> "Run started". */
export function sentenceCase(value: string): string {
  const text = value.replace(/_/g, " ").trim().toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** First letter upper case, the rest untouched (keeps names, ids and paths intact). */
export function capitalize(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1);
}

export function plural(count: number, word: string, many = `${word}s`): string {
  return `${count} ${count === 1 ? word : many}`;
}

export const upperFirst = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);

const CHECK_NAMES: Record<string, string> = { build: "Build", test: "Tests", lint: "Lint", typecheck: "Type check", secrets: "Secret scan", install: "Install" };
/** Quality check name for people, e.g. "typecheck" -> "Type check". */
export const checkName = (name: string) => CHECK_NAMES[name] ?? sentenceCase(name);

const MINOR_WORDS = new Set(["a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "the", "to", "via"]);
/** Title Case for navigation, page and section titles (Dayforce menus), e.g. "Plan and tasks" -> "Plan and Tasks". */
export const titleCase = (value: string) =>
  value.replace(/[A-Za-z][\w'’-]*/g, (word, offset: number) =>
    offset > 0 && MINOR_WORDS.has(word.toLowerCase()) ? word.toLowerCase() : word.charAt(0).toUpperCase() + word.slice(1));

export function Badge({ tone, label }: { tone: Tone; label: string }) {
  return <Tag id={useEvrId("tag")} label={label} status={TAG_STATUS[tone]} />;
}

export const StatusBadge = ({ status }: { status: RunStatus }) => {
  const s = RUN_STATUS[status] ?? { label: status, tone: "neutral" as Tone };
  return <Badge tone={s.tone} label={s.label} />;
};

export const SuggestionBadge = ({ status }: { status: SuggestionStatus }) => (
  <Badge tone={SUGGESTION_STATUS[status].tone} label={SUGGESTION_STATUS[status].label} />
);

/** Only https links from the server are rendered as links. */
export const safeHref = (url: string | null | undefined) => (url && /^https:\/\//i.test(url) ? url : undefined);

export function ExternalLink({ href, children, className }: { href: string | null | undefined; children: ReactNode; className?: string }) {
  const safe = safeHref(href);
  if (!safe) return <span className={className}>{children}</span>;
  return <a className={`evrHyperlink ${className ?? ""}`} href={safe} target="_blank" rel="noopener noreferrer">{children}</a>;
}

export function TeamsLink({ url, label = "Open Teams channel" }: { url: string | null | undefined; label?: string }) {
  const id = useEvrId("teams");
  const safe = safeHref(url);
  const text = safe ? label : "Teams channel not configured (set TEAMS_CHANNEL_URL)";
  return (
    <Tooltip id={`${id}-tooltip`} title={text} placement="bottomLeft">
      <IconButton
        id={id}
        iconName="chatBubbles"
        variant="tertiaryNeutral"
        size="small"
        ariaLabel={text}
        disabled={!safe}
        onClick={() => safe && window.open(safe, "_blank", "noopener,noreferrer")}
      />
    </Tooltip>
  );
}

export function CopyButton({ text, label }: { text: string; label: string }) {
  const id = useEvrId("copy");
  const [copied, setCopied] = useState(false);
  return (
    <Button
      id={id}
      size="small"
      variant="secondaryNeutral"
      startIcon={copied ? "check" : "copy"}
      label={copied ? "Copied" : label}
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    />
  );
}

export function InlineAlert({ tone, children, onDismiss }: { tone: "error" | "warning" | "info" | "success"; children: ReactNode; onDismiss?: () => void }) {
  const id = useEvrId("alert");
  return (
    <NotificationBanner id={id} status={tone} onCloseButtonClick={onDismiss} textMap={{ closeButtonAriaLabel: "Dismiss" }}>
      <NotificationBannerBody id={`${id}-body`}>{children}</NotificationBannerBody>
    </NotificationBanner>
  );
}

export function PageState({ loading, error, children }: { loading: boolean; error: unknown; children: ReactNode }) {
  const id = useEvrId("loading");
  if (loading) return <div className="br-page-state"><Spinner id={id} ariaLabel="Loading" size="md" /></div>;
  if (error) return <InlineAlert tone="error">{error instanceof Error ? error.message : "Something went wrong."}</InlineAlert>;
  return <>{children}</>;
}

export function Empty({ title, subtitle }: { title: string; subtitle?: string }) {
  return <EmptyState id={useEvrId("empty")} size="sm" title={title} subtitle={subtitle} />;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function timeAgo(value: string | null | undefined): string {
  const seconds = value ? (Date.now() - new Date(value).getTime()) / 1000 : NaN;
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  const m = s / 60;
  if (m < 60) return `${Math.round(m)}m`;
  const h = m / 60;
  return h < 24 ? `${h.toFixed(1)}h` : `${(h / 24).toFixed(1)}d`;
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function initials(name: string): string {
  return name.split(/[\s._-]+/).filter(Boolean).slice(0, 2).map((p) => p[0]?.toUpperCase()).join("") || "?";
}

/** "My account" avatar panel (Dayforce standard), shown at the end of the global header. */
export function ProfileMenu({ me }: { me: Me }) {
  const id = useEvrId("profile");
  const trigger = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const role = me.role.replace(/_/g, " ");
  const roleLabel = role.charAt(0).toUpperCase() + role.slice(1);
  const signedInAt = session.signedInAt();
  const tint = { color: "var(--evr-interactive-primary-default)", backgroundColor: "var(--evr-surfaces-status-informative-lowemp)" };
  return (
    <>
      <Avatar ref={trigger} id={`${id}-trigger`} size="md" initials={initials(me.name)} title={me.name} {...tint}
        ariaLabel={`My account, ${me.name}`} onClick={() => setOpen(!open)} />
      <Popover id={`${id}-popover`} className="br-profile" open={open} triggerRef={trigger} onClose={() => setOpen(false)}
        ariaLabelledBy={`${id}-name`} anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }} offset={{ vertical: "1.25rem", horizontal: "0.75rem" }}>
        <PopoverHeader id={`${id}-header`} className="br-profile__header" closeButtonAriaLabel="Close my account"
          onCloseButtonClick={() => setOpen(false)}>
          <span className="br-profile__eyebrow evrCaptionText evrDemiBold"><Icon name="profile" size="sm" />My Account</span>
        </PopoverHeader>
        <PopoverBody id={`${id}-body`} className="br-profile__body">
          <div className="br-profile__identity">
            <Avatar id={`${id}-avatar`} size="xl" initials={initials(me.name)} {...tint} />
            <h2 id={`${id}-name`} className="evrHeading3">{me.name}</h2>
            <Tag id={`${id}-role`} label={roleLabel} status="info" />
          </div>
          <dl className="br-profile__rows">
            <div className="br-profile__row">
              <HighlightedIcon id={`${id}-role-icon`} iconName="personShield" fill="blue" size="sm" />
              <div><dt className="evrCaptionText evrDemiBold">Role</dt><dd className="evrBodyText2">{roleLabel}</dd></div>
            </div>
            {signedInAt && (
              <div className="br-profile__row">
                <HighlightedIcon id={`${id}-login-icon`} iconName="timeUndo" fill="blue" size="sm" />
                <div><dt className="evrCaptionText evrDemiBold">Last login</dt><dd className="evrBodyText2">{formatDate(signedInAt)}</dd></div>
              </div>
            )}
          </dl>
        </PopoverBody>
        <PopoverFooter id={`${id}-footer`} className="br-profile__footer">
          <Button id={`${id}-logout`} variant="primary" startIcon="logout" label="Log out" onClick={() => void api.logout()} />
        </PopoverFooter>
      </Popover>
    </>
  );
}

/** A file row with preview (text only) and download, used for reports, artifacts and attachments. */
export function FileRow({ name, url, meta, previewable = true, onPreview }: {
  name: string; url: string; meta?: string; previewable?: boolean; onPreview: (name: string, url: string) => void;
}) {
  const id = useEvrId("file");
  const [error, setError] = useState<string | null>(null);
  return (
    <li className="br-file-row">
      <code className="br-file-row__name">{name}</code>
      {meta && <span className="evrCaptionText">{meta}</span>}
      <span className="br-file-row__actions">
        {previewable && (
          <Button id={`${id}-preview`} size="small" variant="tertiary" startIcon="view" label="Preview" onClick={() => onPreview(name, url)} />
        )}
        <Button id={`${id}-download`} size="small" variant="tertiary" startIcon="fileDownload" label="Download"
          onClick={() => api.download(url, name).catch((e: Error) => setError(e.message))} />
      </span>
      {error && <span className="br-error-text">{error}</span>}
    </li>
  );
}

export function PreviewDialog({ preview, onClose }: { preview: { name: string; text: string } | null; onClose: () => void }) {
  const id = useEvrId("preview");
  return (
    <Modal id={id} size="lg" open={Boolean(preview)} onClose={onClose} ariaLabelledBy={`${id}-header`}>
      <ModalHeader id={`${id}-header`} title={preview?.name ?? ""} onCloseButtonClick={onClose} closeButtonAriaLabel="Close preview" />
      <ModalBody id={`${id}-body`}>
        <pre className="br-preview">{preview?.text}</pre>
      </ModalBody>
    </Modal>
  );
}
