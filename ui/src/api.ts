import type {
  AttachmentMeta,
  DiscussionItem,
  DiscussionKind,
  Me,
  Pipeline,
  PreviewInfo,
  RepoBranches,
  RunSummary,
  RunView,
  StartRunInput,
  SuggestionDecision,
  UiSettings,
} from "./types";

const TOKEN_KEY = "br_token";
const SIGNED_IN_KEY = "br_signed_in_at";
export const SIGNED_OUT = "br:signed-out";

export const session = {
  token: () => sessionStorage.getItem(TOKEN_KEY),
  signedInAt: () => sessionStorage.getItem(SIGNED_IN_KEY),
  save: (token: string) => {
    sessionStorage.setItem(TOKEN_KEY, token);
    sessionStorage.setItem(SIGNED_IN_KEY, new Date().toISOString());
  },
  clear: () => {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(SIGNED_IN_KEY);
    window.dispatchEvent(new Event(SIGNED_OUT));
  },
};

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

const authHeader = () => ({ Authorization: `Bearer ${session.token() ?? ""}` });

function errorMessage(body: unknown, status: number): string {
  const b = body as { error?: unknown; detail?: { loc?: unknown[]; msg?: string }[] };
  if (typeof b?.error === "string") return b.error;
  const first = Array.isArray(b?.detail) ? b.detail[0] : undefined;
  if (first?.msg) {
    const field = (first.loc ?? []).slice(1).join(".");
    return field ? `${field}: ${first.msg}` : first.msg;
  }
  return `Request failed (${status}).`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeader(), ...init.headers },
  });
  if (res.status === 401) {
    session.clear();
    throw new ApiError("Your session ended. Sign in again.", 401);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(errorMessage(body, res.status), res.status);
  return body as T;
}

const post = <T>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
const runPath = (id: string) => `/api/runs/${encodeURIComponent(id)}`;

export const viewUrl = (runId: string, name: string) => `${runPath(runId)}/views/${encodeURIComponent(name)}`;
export const artifactUrl = (runId: string, ref: string) =>
  `${runPath(runId)}/artifacts/${ref.split("/").map(encodeURIComponent).join("/")}`;
export const attachmentUrl = (runId: string, name: string) =>
  `${runPath(runId)}/attachments/${encodeURIComponent(name)}`;

function toBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  });
}

async function fetchFile(url: string): Promise<Response> {
  const res = await fetch(url, { headers: authHeader() });
  if (res.status === 401) session.clear();
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(errorMessage(body, res.status), res.status);
  }
  return res;
}

export const api = {
  signup: async (email: string, password: string): Promise<{ name: string; role: string; agent_token: string }> => {
    const res = await fetch("/api/auth/signup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(errorMessage(body, res.status), res.status);
    session.save((body as { token: string }).token);
    return body as { name: string; role: string; agent_token: string };
  },
  login: async (email: string, password: string): Promise<void> => {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new ApiError(errorMessage(body, res.status), res.status);
    session.save((body as { token: string }).token);
  },
  logout: async (): Promise<void> => {
    await fetch("/api/auth/logout", { method: "POST", headers: authHeader() }).catch(() => undefined);
    session.clear();
  },
  me: () => request<Me>("/api/me"),
  settings: () => request<UiSettings>("/api/settings"),
  branches: (url: string) => request<RepoBranches>(`/api/repos/branches?url=${encodeURIComponent(url)}`),
  pipeline: () => request<Pipeline>("/api/pipeline"),
  runs: () => request<RunSummary[]>("/api/runs"),
  run: (id: string) => request<RunView>(runPath(id)),
  preview: (id: string) => request<PreviewInfo>(`${runPath(id)}/preview`),
  startRun: (body: StartRunInput) => post<RunSummary>("/api/runs", body),
  upload: async (id: string, file: File) =>
    post<AttachmentMeta>(`${runPath(id)}/attachments`, { name: file.name, content_base64: await toBase64(file) }),
  postDiscussion: (id: string, kind: DiscussionKind, text: string) =>
    post<DiscussionItem>(`${runPath(id)}/discussion`, { kind, text }),
  decideSuggestion: (id: string, itemId: number, decision: SuggestionDecision, note: string) =>
    post<{ item: DiscussionItem }>(`${runPath(id)}/discussion/${itemId}/decision`, { decision, note }),
  decideApproval: (approvalId: number, decision: "approve" | "reject", comment: string) =>
    post<unknown>(`/api/approvals/${approvalId}/decision`, { decision, comment: comment || null }),
  resume: (id: string) => post<unknown>(`${runPath(id)}/resume`, { note: "" }),
  submitClarifications: (id: string, answers: { question_id: string; answer: string }[]) =>
    post<unknown>(`${runPath(id)}/clarifications`, { answers }),
  cancel: (id: string, reason: string) => post<unknown>(`${runPath(id)}/cancel`, { reason }),
  pause: (id: string) => post<unknown>(`${runPath(id)}/pause`, {}),
  unpause: (id: string, note: string) => post<unknown>(`${runPath(id)}/unpause`, { note }),
  text: async (url: string) => (await fetchFile(url)).text(),
  download: async (url: string, name: string) => {
    const blob = await (await fetchFile(`${url}${url.includes("?") ? "&" : "?"}download=1`)).blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = name.split("/").pop() ?? name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  },
};

/** Opens a server-sent event stream with fetch, so the token travels in a header instead of the URL. */
export async function readStream(path: string, signal: AbortSignal, onEvent: (type: string, data: string) => void) {
  const res = await fetch(path, { headers: authHeader(), signal });
  if (res.status === 401) session.clear();
  if (!res.ok || !res.body) throw new ApiError(`Stream failed (${res.status}).`, res.status);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() ?? "";
    for (const part of parts) {
      const lines = part.split("\n");
      const data = lines.filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
      if (!data) continue;
      const typeLine = lines.find((l) => l.startsWith("event: "));
      onEvent(typeLine ? typeLine.slice(7) : "message", data);
    }
  }
}
