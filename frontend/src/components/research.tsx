"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, jsonBody } from "@/lib/api";
import type { AcceptedRun, Answer, ResearchAnswer } from "@/lib/contracts";
import { answerProgress, answerResult, streamError } from "@/lib/research";
import { frames } from "@/lib/sse";
import { FilingAnswer, ResearchResult } from "./results";
import { useAdmission, useSession } from "./session";
import { Failure, Pending } from "./ui";
import { useWorkspace, workspacePath } from "./workspaces";

type Mode = "financial" | "filing" | "report";
type Result = { kind: "filing"; answer: Answer } | { kind: "research"; answer: ResearchAnswer };

const modes = [
  { id: "financial", label: "Financial question", action: "Ask financial question" },
  { id: "filing", label: "Filing Q&A", action: "Ask about filings" },
  { id: "report", label: "Comparative report", action: "Generate report" },
] as const;
const stages: Record<string, string> = {
  retrieving: "Finding filing passages…", generating: "Preparing the answer…", verifying: "Checking evidence…",
};

export function Research() {
  const { call, stream } = useSession();
  const { workspace } = useWorkspace();
  const router = useRouter();
  const root = workspacePath(workspace.id);
  const [mode, setMode] = useState<Mode>("financial");
  const admission = useAdmission(mode);
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState("");
  const [pdfOnly, setPdfOnly] = useState(false);
  const [error, setError] = useState<unknown>();
  const [ambiguous, setAmbiguous] = useState(false);
  const [canRetryJson, setCanRetryJson] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const attempt = useRef<{ question: string; key: string } | null>(null);

  useEffect(() => () => controller.current?.abort(), [root]);

  async function execute(json = false, retry = false) {
    if (controller.current || !admission.allowed() || (ambiguous && !retry)) return;
    const question = (retry && attempt.current ? attempt.current.question : query).trim();
    if (!question) return;
    const request = new AbortController();
    controller.current = request;
    const { signal } = request;
    setBusy(true);
    setError(undefined);
    setResult(undefined);
    setAmbiguous(false);
    setCanRetryJson(false);
    setProgress(mode === "report" ? "Submitting report…" : "Checking the workspace…");
    const body = mode === "filing" && pdfOnly
      ? { query: question, filters: { document_type: "uploaded_pdf" } }
      : { query: question };

    try {
      if (mode === "report") {
        const key = retry && attempt.current ? attempt.current.key : crypto.randomUUID();
        attempt.current = { question, key };
        const accepted = await call<AcceptedRun>(`${root}/research`, { ...jsonBody(body, "POST", { "Idempotency-Key": key }), signal });
        if (accepted.workspace_id !== workspace.id) throw new Error("Unexpected run workspace");
        if (!signal.aborted) router.push(`${root}/runs/${encodeURIComponent(accepted.run_id)}`);
      } else if (mode === "financial") {
        const answer = await call<ResearchAnswer>(`${root}/query`, { ...jsonBody({ ...body, workflow: "research" }), signal });
        if (!signal.aborted) setResult({ kind: "research", answer });
      } else if (json) {
        const answer = answerResult.parse(await call(`${root}/query`, { ...jsonBody(body), signal }));
        if (!signal.aborted) setResult({ kind: "filing", answer });
      } else {
        const response = await stream(`${root}/query`, { ...jsonBody(body, "POST", { Accept: "text/event-stream" }), signal });
        for await (const frame of frames(response)) {
          if (signal.aborted) return;
          if (frame.event === "progress") {
            setProgress(stages[answerProgress.parse(frame.data).stage]);
          } else if (frame.event === "error") {
            throw new ApiError(503, streamError.parse(frame.data), null);
          } else if (frame.event === "result") {
            setResult({ kind: "filing", answer: answerResult.parse(frame.data) });
            return;
          }
        }
        throw new Error("The answer stream ended before a result arrived");
      }
    } catch (error) {
      if (signal.aborted) return;
      admission.record(error);
      setError(error);
      setAmbiguous(mode === "report" && (!(error instanceof ApiError) || error.status >= 500 || (retry && error.status === 429)));
      setCanRetryJson(mode === "filing" && !json && (!(error instanceof ApiError) || [406, 503].includes(error.status)));
    } finally {
      if (controller.current === request) {
        controller.current = null;
        if (!signal.aborted) { setBusy(false); setProgress(""); }
      }
    }
  }

  function submit(event: FormEvent) { event.preventDefault(); void execute(); }
  const example = mode === "financial"
    ? `What was ${workspace.companies.includes("AAPL") ? "Apple's" : "Microsoft's"} revenue in FY${workspace.fiscal_years.at(-1)}?`
    : mode === "filing" ? (pdfOnly ? "What are the main findings in the uploaded PDFs?" : "What major business risks did the companies report?")
      : "Compare Apple and Microsoft revenue growth, profitability and major business risks between FY2022 and FY2024.";
  const reportExample = workspace.companies.length === 2 && workspace.fiscal_years.length > 1
    ? "Compare revenue, profitability, and growth trends across the selected fiscal years."
    : "Compare financial performance across the selected workspace scope.";
  const reportScope = workspace.companies.length > 1 || workspace.fiscal_years.length > 1;
  const routeCode = error instanceof ApiError ? error.code : undefined;
  function switchMode(next: Mode) {
    setMode(next); setError(undefined); setResult(undefined); setAmbiguous(false); setCanRetryJson(false);
  }

  return <section aria-labelledby="research-title">
    <div className="page-title compact"><div><h2 id="research-title">Research</h2><p>Ask a question within your workspace scope. Open a source to verify the answer.</p></div></div>
    <form className="composer panel" onSubmit={submit}>
      <fieldset><legend>Research mode</legend><div className="mode-picker">{modes.map(item =>
        <label key={item.id}><input type="radio" name="mode" checked={mode === item.id} disabled={busy} onChange={() => {
          switchMode(item.id);
        }} />{item.label}</label>)}</div></fieldset>
      {mode === "filing" && <label className="checks"><input type="checkbox" checked={pdfOnly} disabled={busy} onChange={event => {
        setPdfOnly(event.target.checked); setError(undefined); setResult(undefined); setCanRetryJson(false);
      }} /> Search uploaded PDFs only</label>}
      <label htmlFor="question">Research question</label>
      <textarea id="question" name="query" required maxLength={1000} rows={3} value={query} onChange={event => {
        setQuery(event.target.value); setAmbiguous(false); setCanRetryJson(false);
      }} placeholder="Enter a question about your companies and fiscal years" disabled={busy} />
      <div className="actions">
        <button className="button" disabled={busy || admission.blocked || !query.trim() || ambiguous}>{modes.find(item => item.id === mode)?.action}</button>
        {(mode !== "report" || reportScope) && <button className="button secondary" type="button" disabled={busy} onClick={() => {
          setQuery(mode === "report" ? reportExample : example); setAmbiguous(false); setCanRetryJson(false);
        }}>Use example</button>}
        {busy && mode !== "report" && <button className="button secondary" type="button" onClick={() => {
          controller.current?.abort(); controller.current = null; setBusy(false); setProgress("");
        }}>Cancel request</button>}
        {ambiguous && <button className="button secondary" type="button" disabled={admission.blocked} onClick={() => void execute(false, true)}>Recover submission</button>}
        {canRetryJson && <button className="button secondary" type="button" disabled={admission.blocked} onClick={() => void execute(true)}>Retry without live updates</button>}
      </div>
    </form>
    {progress && <Pending>{progress}</Pending>}
    {admission.blocked && <Pending>Try again after {admission.time.toLocaleTimeString()}.</Pending>}
    {error ? <Failure error={error} /> : null}
    {routeCode === "use_research" && <button className="button secondary" type="button" onClick={() => switchMode("report")}>Switch to comparative report</button>}
    {routeCode === "use_query" && <div className="actions">
      <button className="button secondary" type="button" onClick={() => switchMode("financial")}>Switch to financial question</button>
      <button className="button secondary" type="button" onClick={() => switchMode("filing")}>Switch to filing Q&amp;A</button>
    </div>}
    {result?.kind === "research" && <ResearchResult workspaceId={workspace.id} answer={result.answer} />}
    {result?.kind === "filing" && <FilingAnswer workspaceId={workspace.id} answer={result.answer} pdfOnly={pdfOnly} />}
  </section>;
}
