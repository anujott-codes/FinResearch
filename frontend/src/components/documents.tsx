"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, jsonBody, pause, retryDelay } from "@/lib/api";
import type { Catalog, DocumentList, Job } from "@/lib/contracts";
import { useSession } from "./session";
import { dateLabel, Failure, Pending, safeSecUrl, Status, Table, useResource } from "./ui";
import { Pagination, useWorkspace, workspacePath } from "./workspaces";

const pdfLimit = 10 * 1024 * 1024;
const pageSize = 20;
const active = (job: Job) => job.status === "queued" || job.status === "processing";
const problem: Record<string, string> = {
  pending_publication: "Waiting for the background worker to receive this job.",
  private_pdf_embeddings_disabled: "An operator must enable hosted PDF indexing before you can retry.",
  unsupported_pdf: "This PDF is damaged, encrypted, or unsupported. Upload an unlocked, readable copy.",
  document_text_missing: "No extractable text was found. Upload a PDF with selectable text.",
  document_extraction_limit: "This document is too complex or large to extract. Try a shorter PDF.",
  document_unavailable: "The original is unavailable. Upload a new copy.",
  original_hash_mismatch: "The stored file differs from the original upload. Upload a new copy.",
  stored_original_invalid: "The stored file could not be read. Upload a new copy.",
  storage_unavailable: "Document storage is temporarily unavailable.",
  embedding_unavailable: "The embedding provider is temporarily unavailable.",
  embedding_rejected: "The embedding provider rejected the request. Ask an operator to check its configuration.",
  embedding_invalid_response: "The embedding provider returned an invalid result.",
  index_unavailable: "The document index is temporarily unavailable.",
  index_rebuild_required: "The document index needs to be rebuilt. Ask an operator for help.",
  index_configuration_mismatch: "The document index configuration has changed. Ask an operator for help.",
  missing_facts: "Some structured financial facts are unavailable for this filing.",
};

function jobProblem(job?: Job) {
  if (!job?.error_code) return undefined;
  return problem[job.error_code] ??
    (job.kind === "sec" ? "Import could not finish. Use Import SEC filings to retry." :
      "Indexing could not finish. Select this PDF and confirm hosted processing again to retry.");
}

export function Documents() {
  const { workspace } = useWorkspace();
  return <WorkspaceDocuments key={workspace.id} />;
}

function WorkspaceDocuments() {
  const { call } = useSession();
  const { workspace, refresh } = useWorkspace();
  const root = workspacePath(workspace.id);
  const [revision, setRevision] = useState(0);
  const [offset, setOffset] = useState(0);
  const [snapshot, setSnapshot] = useState<{ offset: number; value: DocumentList }>();
  const [selected, setSelected] = useState<string[]>([]);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [fileError, setFileError] = useState("");
  const [pollError, setPollError] = useState<unknown>();
  const [deleting, setDeleting] = useState<{ id: string; filename: string }>();
  const dialog = useRef<HTMLDialogElement>(null);
  const lastJobs = useRef<string | undefined>(undefined);
  const retryAt = useRef(0);
  const mounted = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    mounted.current = controller;
    return () => controller.abort();
  }, [root]);
  const loadCatalog = useCallback((signal: AbortSignal) => call<Catalog>("/companies", { signal }), [call]);
  const companies = useResource(loadCatalog, "companies");
  const documents = snapshot?.offset === offset ? snapshot.value : undefined;
  const jobs = documents?.jobs ?? [];
  const jobsByDocument = new Map(jobs.map(job => [job.document_id, job]));
  const awaitingOriginal = jobs.filter(job => job.kind === "sec" && !job.document_available
    && !documents?.items.some(item => item.id === job.document_id));
  const refreshDocuments = useCallback(() => {
    setRevision(value => value + 1);
  }, []);
  const showPreviousPage = offset > 0 && documents?.items.length === 0;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function poll() {
      let delay = 2000;
      while (!signal.aborted) {
        if (document.visibilityState !== "hidden") {
          const remaining = retryAt.current - Date.now();
          if (remaining > 0) await pause(remaining, signal);
          try {
            const value = await call<DocumentList>(
              `${root}/documents?limit=${pageSize + 1}&offset=${offset}`, { signal }
            );
            if (signal.aborted) return;
            setSnapshot({ offset, value });
            setPollError(undefined);
            const fingerprint = value.jobs.map(job => `${job.id}:${job.status}`).join(",");
            if (fingerprint !== lastJobs.current) {
              lastJobs.current = fingerprint;
              refresh();
            }
            delay = value.jobs.some(active) ? 2000 : 10000;
          } catch (error) {
            if (signal.aborted) return;
            setPollError(error);
            if (error instanceof ApiError && [401, 404].includes(error.status)) {
              setSnapshot(undefined);
              refresh();
              return;
            }
            delay = retryDelay(error, Math.min(delay * 2, 15000));
            retryAt.current = Date.now() + delay;
          }
        }
        await pause(delay, signal);
      }
    }
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshDocuments();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    void poll().catch(() => undefined);
    return () => {
      controller.abort();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [call, root, offset, revision, refresh, refreshDocuments]);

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
      await call(`${root}/ingest`, {
        ...jsonBody({ include_sec: includeSec, document_ids: documentIds }), signal,
      });
      if (signal?.aborted) return;
      if (!includeSec) { setConsent(false); setSelected([]); }
    } catch (error) { if (!signal?.aborted) setError(error); }
    finally { if (!signal?.aborted) { setBusy(false); refreshDocuments(); } }
  }

  function closeDelete() {
    dialog.current?.close();
    setDeleting(undefined);
  }

  async function remove(documentId: string) {
    const signal = mounted.current?.signal;
    setBusy(true);
    setError(undefined);
    try {
      await call(`${root}/documents/${documentId}`, { method: "DELETE", signal });
      if (signal?.aborted) return;
      if (offset && documents?.items.length === 1) setOffset(Math.max(0, offset - pageSize));
    } catch (error) {
      if (!signal?.aborted) setError(error);
    } finally {
      if (!signal?.aborted) {
        setSelected(ids => ids.filter(id => id !== documentId));
        setConsent(false);
        closeDelete();
        setBusy(false);
        refreshDocuments();
      }
    }
  }

  return <section aria-labelledby="documents-title">
    <div className="page-title compact"><div><h2 id="documents-title">Documents</h2>
      <p>Import annual filings for the companies and fiscal years in this workspace.</p></div>
      <button className="button" disabled={busy} onClick={() => void ingest(true)}>Import SEC filings</button>
    </div>
    {error ? <Failure error={error} /> : null}
    {pollError ? <Failure error={pollError} retry={refreshDocuments} /> : null}
    {jobs.length > 0 && <section className="panel" aria-labelledby="progress-title">
      <h3 id="progress-title">Ingestion progress</h3>
      <ul className="job-list" aria-live="polite">{jobs.map(job => <li key={job.id}>
        <div><strong>{job.ticker ? `${job.ticker} FY${job.fiscal_year}` :
          documents?.items.flatMap(item =>
            item.id === job.pdf_id && item.document_type === "uploaded_pdf" ? [item.filename] : []
          )[0] ?? "Private PDF"}</strong>
          <Status value={job.status} /></div>
        {job.error_code && <p className="muted">{jobProblem(job)}</p>}
        {job.missing_metrics.length > 0 && <p className="muted">Missing metrics: {job.missing_metrics.join(", ").replaceAll("_", " ")}</p>}
        {job.conflict_warnings.length > 0 && <p className="muted">Fact conflicts: {job.conflict_warnings.join(", ")}</p>}
      </li>)}</ul>
    </section>}
    {!documents ? !pollError && <Pending>Loading documents…</Pending>
      : documents.items.length || awaitingOriginal.length || showPreviousPage ? <>
        <Table label="Workspace documents" headings={["Document", "Added or filed", "Ingestion", "Select PDF", "Actions"]}>
          {offset === 0 && awaitingOriginal.map(job => <tr key={job.id}>
            <th scope="row">{job.ticker} FY{job.fiscal_year} 10-K</th>
            <td>—</td><td><Status value={job.status} />{jobProblem(job) && <p>{jobProblem(job)}</p>}</td>
            <td /><td />
          </tr>)}
          {documents.items.slice(0, pageSize).map(item => {
            const link = item.document_type === "sec_10k" ? safeSecUrl(item.source_url) : undefined;
            const cik = link?.match(/\/data\/(\d+)\//)?.[1];
            const company = companies.value?.companies.find(entry => Number(entry.cik) === Number(cik));
            const title = item.document_type === "uploaded_pdf" ? item.filename : `${company?.ticker ?? "SEC"} FY${item.fiscal_year} 10-K`;
            const cleanupPending = item.document_type === "uploaded_pdf" && !!item.deletion_started_at;
            const detail = jobProblem(jobsByDocument.get(item.id));
            return <tr key={item.id}><th scope="row">{link ? <a href={link}>{title}</a> : title}</th>
              <td>{dateLabel(item.document_type === "sec_10k" ? item.filed_date : item.created_at)}</td>
              <td><Status value={cleanupPending ? "cleanup_pending" : item.ingestion_status} />{detail && <p>{detail}</p>}</td>
              <td>{item.document_type === "uploaded_pdf" && !cleanupPending && <label className="compact-check"><input type="checkbox" aria-label={`Select ${title} for hosted ingestion`}
                checked={selected.includes(item.id)} disabled={busy || !selected.includes(item.id) && selected.length >= 20}
                onChange={event => {
                  const checked = event.target.checked;
                  setConsent(false);
                  setSelected(current => checked ? [...current, item.id] : current.filter(id => id !== item.id));
                }} /></label>}</td>
              <td>{item.document_type === "uploaded_pdf" && <button type="button" className="button secondary"
                aria-label={`${cleanupPending ? "Retry cleanup for" : "Delete"} ${title}`} disabled={busy}
                onClick={() => {
                  if (cleanupPending) void remove(item.id);
                  else {
                    setDeleting({ id: item.id, filename: item.filename });
                    dialog.current?.showModal();
                  }
                }}>{cleanupPending ? "Retry cleanup" : "Delete"}</button>}</td>
            </tr>;
          })}
        </Table>
        <Pagination offset={offset} size={pageSize} more={documents.items.length > pageSize} change={setOffset} />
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
    <dialog ref={dialog} aria-labelledby="delete-pdf-title" onCancel={event => {
      event.preventDefault();
      if (!busy) closeDelete();
    }}>
      <h3 id="delete-pdf-title">Delete {deleting?.filename}?</h3>
      <p>This removes the PDF from this workspace and from future answers.</p>
      <div className="actions">
        <button type="button" className="button secondary" autoFocus disabled={busy} onClick={closeDelete}>Cancel</button>
        <button type="button" className="button" disabled={busy || !deleting}
          onClick={() => { if (deleting) void remove(deleting.id); }}>{busy ? "Deleting…" : "Delete PDF"}</button>
      </div>
    </dialog>
  </section>;
}
