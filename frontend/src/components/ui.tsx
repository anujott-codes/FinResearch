"use client";

import { useEffect, useState, type ReactNode } from "react";
import { message } from "@/lib/api";

export interface Resource<T> {
  value?: T;
  error?: unknown;
}

export function useResource<T>(load: (signal: AbortSignal) => Promise<T>, key: string, revision = 0): Resource<T> {
  const [state, setState] = useState<Resource<T> & { requestKey: string }>({ requestKey: "" });
  const requestKey = `${key}:${revision}`;
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then(
      value => { if (!controller.signal.aborted) setState({ value, requestKey }); },
      error => { if (!controller.signal.aborted) setState({ error, requestKey }); },
    );
    return () => controller.abort();
  }, [load, requestKey]);
  return state.requestKey === requestKey ? state : {};
}

export function Pending({ children = "Loading…" }: { children?: ReactNode }) {
  return <p className="notice" role="status">{children}</p>;
}

export function Failure({ error, retry }: { error: unknown; retry?: () => void }) {
  return <div className="notice danger" role="alert">
    <span>{message(error)}</span>{retry && <button type="button" className="button secondary" onClick={retry}>Try again</button>}
  </div>;
}

const states: Record<string, string> = {
  pending: "Pending", processing: "Processing", ready: "Ready", partial: "Partial",
  failed: "Failed", queued: "Queued", not_requested: "Awaiting ingestion", indexed: "Indexed",
  succeeded: "Succeeded", running: "Running", completed: "Completed",
  complete: "Complete", insufficient_evidence: "Insufficient evidence", uploaded: "Uploaded",
  cleanup_pending: "Cleanup pending",
};

export function Status({ value }: { value: string }) {
  return <span className="status" data-status={value}>{states[value] ?? value.replaceAll("_", " ")}</span>;
}

export function Table({ label, headings, children }: { label: string; headings: string[]; children: ReactNode }) {
  return <div className="table-region" tabIndex={0} role="region" aria-label={label}>
    <table><thead><tr>{headings.map(heading => <th scope="col" key={heading}>{heading}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>;
}

export function dateLabel(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en", { dateStyle: "medium", timeZone: "UTC" }).format(date);
}

export function safeSecUrl(value?: string | null, anchor?: string | null) {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || !["www.sec.gov", "sec.gov"].includes(url.hostname) ||
      url.port || url.username || url.password || !url.pathname.startsWith("/Archives/edgar/data/")) return undefined;
    if (anchor) url.hash = encodeURIComponent(anchor);
    return url.href;
  } catch { return undefined; }
}
