"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, jsonBody, pause, retryDelay } from "@/lib/api";
import type { Catalog, DocumentItem, Job } from "@/lib/contracts";
import { useSession } from "./session";
import { dateLabel, Failure, Pending, safeSecUrl, Status, Table, useResource } from "./ui";
import { Pagination, useWorkspace, workspacePath } from "./workspaces";

const pdfLimit = 10 * 1024 * 1024;
const pageSize = 20;
const active = (job: Job) => job.status === "queued" || job.status === "processing";

export function Documents() {
  const { call } = useSession();
  const { workspace, refresh } = useWorkspace();
  const root = workspacePath(workspace.id);
  const [revision, setRevision] = useState(0);
  const [offset, setOffset] = useState(0);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [fileError, setFileError] = useState("");
  const [pollError, setPollError] = useState<unknown>();
  const [pollRevision, setPollRevision] = useState(0);
  const mounted = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    mounted.current = controller;
    return () => controller.abort();
  }, [root]);
  const load = useCallback((signal: AbortSignal) => call<{ items: DocumentItem[] }>(
    `${root}/documents?limit=${pageSize + 1}&offset=${offset}`, { signal }
  ), [call, root, offset]);
  const loadCatalog = useCallback((signal: AbortSignal) => call<Catalog>("/companies", { signal }), [call]);
  const documents = useResource(load, `${root}:${offset}`, revision);
  const companies = useResource(loadCatalog, "companies");
  const pendingIds = jobs.filter(active).map(job => job.id).sort().join(",");
  const refreshDocuments = useCallback(() => {
    setRevision(value => value + 1);
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (!pendingIds) return;
    const controller = new AbortController();
    const { signal } = controller;
    const ids = pendingIds.split(",");
    async function poll() {
      let delay = 1800;
      let failures = 0;
      while (!signal.aborted) {
        await pause(delay, signal);
        try {
          const latest = await Promise.all(ids.map(id => call<Job>(`/jobs/${id}`, { signal })));
          if (signal.aborted) return;
          setPollError(undefined);
          failures = 0;
          const updates = new Map(latest.map(item => [item.id, item]));
          setJobs(items => items.map(item => updates.get(item.id) ?? item));
          if (latest.some(item => !active(item))) { refreshDocuments(); return; }
          delay = 2200;
        } catch (error) {
          if (signal.aborted) return;
          setPollError(error);
          failures++;
          if (failures >= 4 || error instanceof ApiError && error.status === 404) return;
          delay = retryDelay(error, Math.min(delay * 2, 15000));
        }
      }
    }
    void poll().catch(() => undefined);
    return () => controller.abort();
  }, [call, pendingIds, pollRevision, refreshDocuments]);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = data.get("file");
    setFileError("");
    setError(undefined);
    if (!(file instanceof File) || !file.size || !file.name.toLowerCase().endsWith(".pdf")) {
      setFileError("Choose a non-empty PDF file.");
      return;
    }
    if (file.size > pdfLimit) { setFileError("Choose a PDF of 10 MiB or less."); return; }
    const signal = mounted.current?.signal;
    setBusy(true);
    try {
      await call(`${root}/documents`, { method: "POST", body: data, signal });
      if (signal?.aborted) return;
      form.reset();
      setOffset(0);
      refreshDocuments();
    } catch (error) {
      if (!signal?.aborted) { setError(error); refreshDocuments(); }
    } finally { if (!signal?.aborted) setBusy(false); }
  }

  async function ingest(includeSec: boolean, documentIds: string[] = []) {
    if (!includeSec && !consent) return;
    const signal = mounted.current?.signal;
    setBusy(true);
    setError(undefined);
    try {
      const result = await call<{ jobs: Job[] }>(`${root}/ingest`, {
        ...jsonBody({ include_sec: includeSec, document_ids: documentIds }), signal,
      });
      if (signal?.aborted) return;
      setJobs(items => [...new Map([...items, ...result.jobs].map(job => [job.id, job])).values()]);
      setPollError(undefined);
      setPollRevision(value => value + 1);
      if (!includeSec) { setConsent(false); setSelected([]); }
      refreshDocuments();
    } catch (error) { if (!signal?.aborted) setError(error); }
    finally { if (!signal?.aborted) setBusy(false); }
  }

  return <section aria-labelledby="documents-title">
    <div className="page-title compact"><div><h2 id="documents-title">Documents</h2>
      <p>Import annual filings for the companies and fiscal years in this workspace.</p></div>
      <button className="button" disabled={busy} onClick={() => void ingest(true)}>Import SEC filings</button>
    </div>
    {error ? <Failure error={error} /> : null}
    {pollError ? <Failure error={pollError} retry={() => setPollRevision(value => value + 1)} /> : null}
    {jobs.length > 0 && <section className="panel" aria-labelledby="progress-title">
      <h3 id="progress-title">Ingestion progress</h3>
      <ul className="job-list" aria-live="polite">{jobs.map(job => <li key={job.id}>
        <div><strong>{job.ticker ? `${job.ticker} FY${job.fiscal_year}` :
          documents.value?.items.flatMap(item =>
            item.id === job.pdf_id && item.document_type === "uploaded_pdf" ? [item.filename] : []
          )[0] ?? "Private PDF"}</strong>
          <Status value={job.status} /></div>
        {job.error_code && <p className="muted">{job.error_code.replaceAll("_", " ")}. {job.kind === "sec" ? "Use Import SEC filings to retry." : "Select this PDF and confirm hosted ingestion again to retry."}</p>}
        {job.missing_metrics.length > 0 && <p className="muted">Missing metrics: {job.missing_metrics.join(", ").replaceAll("_", " ")}</p>}
        {job.conflict_warnings.length > 0 && <p className="muted">Fact conflicts: {job.conflict_warnings.join(", ")}</p>}
      </li>)}</ul>
    </section>}
    {documents.error ? <Failure error={documents.error} retry={refreshDocuments} /> : !documents.value ? <Pending>Loading documents…</Pending>
      : documents.value.items.length ? <>
        <Table label="Workspace documents" headings={["Document", "Added or filed", "Ingestion", "Select PDF"]}>
          {documents.value.items.slice(0, pageSize).map(item => {
            const link = item.document_type === "sec_10k" ? safeSecUrl(item.source_url) : undefined;
            const cik = link?.match(/\/data\/(\d+)\//)?.[1];
            const company = companies.value?.companies.find(entry => Number(entry.cik) === Number(cik));
            const title = item.document_type === "uploaded_pdf" ? item.filename : `${company?.ticker ?? "SEC"} FY${item.fiscal_year} 10-K`;
            return <tr key={item.id}><th scope="row">{link ? <a href={link}>{title}</a> : title}</th>
              <td>{dateLabel(item.document_type === "sec_10k" ? item.filed_date : item.created_at)}</td>
              <td><Status value={item.ingestion_status} /></td>
              <td>{item.document_type === "uploaded_pdf" && <label className="compact-check"><input type="checkbox" aria-label={`Select ${title} for hosted ingestion`}
                checked={selected.includes(item.id)} disabled={!selected.includes(item.id) && selected.length >= 20}
                onChange={event => {
                  const checked = event.target.checked;
                  setConsent(false);
                  setSelected(current => checked ? [...current, item.id] : current.filter(id => id !== item.id));
                }} /></label>}</td></tr>;
          })}
        </Table>
        <Pagination offset={offset} size={pageSize} more={documents.value.items.length > pageSize} change={setOffset} />
      </> : <div className="empty"><h3>No documents yet</h3><p>Import SEC filings or upload a private PDF.</p></div>}
    <div className="two-panels">
      <section className="panel"><h3>Upload a private PDF</h3>
        <form onSubmit={upload} className="form">
          <label>PDF file <span className="muted">Up to 10 MiB</span><input name="file" type="file" accept=".pdf,application/pdf" required aria-invalid={!!fileError} aria-describedby={fileError ? "pdf-error" : undefined} /></label>
          {fileError && <p id="pdf-error" role="alert" className="notice danger">{fileError}</p>}
          <button className="button secondary" disabled={busy}>Upload PDF</button>
        </form>
      </section>
      <section className="panel"><h3>Index selected PDFs</h3>
        <p>Selected PDF text is sent to the hosted embedding provider. Only continue if you have permission to share it.</p>
        <label className="checks"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} disabled={!selected.length} /> Allow hosted processing for {selected.length} selected PDF{selected.length === 1 ? "" : "s"}</label>
        <button className="button secondary" disabled={busy || !consent || !selected.length} onClick={() => void ingest(false, selected)}>Index selected PDFs</button>
      </section>
    </div>
  </section>;
}
