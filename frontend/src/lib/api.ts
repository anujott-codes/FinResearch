export class ApiError extends Error {
  constructor(public status: number, public detail: unknown, public retryAfter: string | null) {
    super(`Request failed (${status})`);
  }

  get code() {
    return typeof this.detail === "object" && this.detail !== null && "code" in this.detail &&
      typeof this.detail.code === "string" ? this.detail.code : undefined;
  }
}

export function message(error: unknown) {
  if (!(error instanceof ApiError)) return "The request could not finish. Check your connection and try again.";
  if (error.code === "background_disabled") return "Report generation is off in this environment.";
  if (error.code === "use_query") return "Try this question under Financial question or Filing Q&A.";
  if (error.code === "use_research") return "This question requires a comparative report.";
  if (error.code === "clarify_scope") return "Specify the companies and fiscal years for this question.";
  if (error.code === "conflicting_filters") return "The requested scope conflicts with the selected filters.";
  if (error.code === "unsupported_question") {
    const detail = error.detail as { unsupported_items?: unknown };
    const labels = Array.isArray(detail.unsupported_items) ? detail.unsupported_items.flatMap(item =>
      item && (item.kind === "company" || item.kind === "metric") && typeof item.label === "string" ? [item.label] : [],
    ) : [];
    if (labels.length) return `Revise your question to remove unsupported items (${labels.join(", ")}).`;
    return "Ask about supported financial metrics or evidence from the selected SEC filings.";
  }
  if (error.code === "idempotency_conflict") return "This submission already has different input. Start a new report.";
  if (error.code === "stream_not_supported") return "Try again without live updates.";
  if (error.code === "private_pdf_embeddings_disabled") return "Hosted PDF indexing is off. Ask an operator to enable it, then retry.";
  if (error.code === "pdf_cleanup_pending") return "The PDF has been removed from future answers. Use Retry cleanup to finish deleting its stored data.";
  switch (error.status) {
    case 401: return "Your session has ended. Sign in to continue.";
    case 403: return "This request is unavailable from the current session.";
    case 404: return "This item is unavailable or outside the current workspace scope.";
    case 409: return "The change conflicts with existing data or work in progress.";
    case 413: return "This file or request exceeds the upload limit.";
    case 415: return "Choose a valid PDF file.";
    case 422: return "Check the highlighted inputs and try again.";
    case 429: return "Too many requests. Wait briefly and try again.";
    case 503: return "This service is temporarily unavailable or disabled.";
    default: return "The request could not finish. Try again.";
  }
}

export async function request(path: string, options: RequestInit = {}) {
  const response = await fetch(`/api/v1${path}`, { ...options, cache: "no-store", credentials: "same-origin" });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.detail, response.headers.get("Retry-After"));
  }
  return response;
}

export function jsonBody(body: unknown, method = "POST", headers?: Record<string, string>): RequestInit {
  return { method, headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) };
}

export function internalReturn(value: string | null) {
  return value && /^\/workspaces(?:\/|\?|$)/.test(value) && !/[\\\r\n]/.test(value) ? value : "/workspaces";
}

export function pause(milliseconds: number, signal: AbortSignal) {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, milliseconds);
    function abort() { clearTimeout(timer); reject(signal.reason); }
    signal.addEventListener("abort", abort, { once: true });
  });
}

export function retryAfterDeadline(header: string | null, now = Date.now()): number | undefined {
  const value = header?.trim();
  if (!value) return undefined;
  const deadline = /^\d+$/.test(value) ? now + Number(value) * 1000
    : /^[A-Za-z]{3,9}[ ,]/.test(value) ? Date.parse(value) : NaN;
  return Number.isSafeInteger(deadline) && Number.isFinite(new Date(deadline).getTime())
    ? Math.max(deadline, now) : undefined;
}

export function retryDelay(error: unknown, fallback: number) {
  if (!(error instanceof ApiError)) return fallback;
  const now = Date.now();
  return Math.max(fallback, (retryAfterDeadline(error.retryAfter, now) ?? now) - now);
}
