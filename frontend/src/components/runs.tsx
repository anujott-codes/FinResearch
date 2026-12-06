"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ApiError, pause, retryDelay } from "@/lib/api";
import type { Progress, Report, Run, RunHistory } from "@/lib/contracts";
import { runEvent, runProgress, streamError } from "@/lib/research";
import { frames } from "@/lib/sse";
import { useSession } from "./session";
import { dateLabel, Failure, Pending, Status, Table, useResource } from "./ui";
import { Pagination, useWorkspace, workspacePath } from "./workspaces";

const stages: Record<Progress["stage"], string> = {
  planning: "Planning the comparison", retrieving: "Retrieving facts and filings", verifying: "Verifying sources", saving: "Saving the report",
};
const stageOrder = Object.keys(stages);

export function History() {
  const { call } = useSession();
  const { workspace } = useWorkspace();
  const root = workspacePath(workspace.id);
  const [view, setView] = useState<"all" | "reports">("all");
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const load = useCallback((signal: AbortSignal) => call<RunHistory>(`${root}/research?view=${view}&offset=${offset}&limit=20`, { signal }), [call, root, view, offset]);
  const history = useResource(load, `${root}:${view}:${offset}`, revision);
  return <section aria-labelledby="history-title">
    <div className="page-title compact"><div><h2 id="history-title">Research history</h2><p>Reopen a comparative report or check a run in progress.</p></div>
      <button className="button secondary" onClick={() => setRevision(value => value + 1)}>Refresh history</button></div>
    <div className="actions filters" aria-label="History view">
      <button className="button secondary" aria-pressed={view === "all"} onClick={() => { setView("all"); setOffset(0); }}>All runs</button>
      <button className="button secondary" aria-pressed={view === "reports"} onClick={() => { setView("reports"); setOffset(0); }}>Saved reports</button>
    </div>
    {history.error ? <Failure error={history.error} retry={() => setRevision(value => value + 1)} /> : !history.value ? <Pending>Loading history…</Pending>
      : history.value.items.length ? <Table label="Research history" headings={["Created", "Status", "Result"]}>
        {history.value.items.map(run => <tr key={run.run_id}><th scope="row">{dateLabel(run.created_at)}</th>
          <td><Status value={run.status === "completed" ? run.outcome : run.status} /></td>
          <td>{run.status === "completed" ? <Link href={`${root}/reports/${run.report_id}`}>Open report</Link>
            : <Link href={`${root}/runs/${run.run_id}`}>View run</Link>}</td></tr>)}
      </Table> : <p className="empty">{view === "reports" ? "No saved reports are available for this scope." : "No comparative runs yet."} <Link href={`${root}/research`}>Go to research</Link></p>}
    {history.value && <Pagination offset={offset} size={20} more={history.value.has_more} change={setOffset} />}
  </section>;
}

export function RunView({ runId }: { runId: string }) {
  const { workspace } = useWorkspace();
  const { call, stream } = useSession();
  const root = workspacePath(workspace.id);
  const [run, setRun] = useState<Run>();
  const [progress, setProgress] = useState<Progress>();
  const [error, setError] = useState<unknown>();
  const [revision, setRevision] = useState(0);
  const path = `/research/${encodeURIComponent(runId)}`;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let current: Run | undefined;
    let streamingFailures = 0;
    let readFailures = 0;
    const update = (next: Run) => {
      if (next.workspace_id !== workspace.id || next.run_id !== runId) throw new ApiError(404, null, null);
      current = next;
      if (!signal.aborted) {
        setRun(next);
        if (next.status !== "running") setProgress(undefined);
        setError(undefined);
      }
      return next.status === "completed" || next.status === "failed";
    };
    async function follow() {
      while (!signal.aborted) {
        try {
          if (update(await call<Run>(path, { signal }))) return;
          readFailures = 0;
        } catch (error) {
          if (signal.aborted) return;
          setError(error);
          readFailures++;
          if (error instanceof ApiError && [401, 404].includes(error.status) || readFailures >= 4) return;
          await pause(retryDelay(error, Math.min(2000 * readFailures, 15000)), signal);
          continue;
        }
        if (streamingFailures < 2) {
          try {
            const response = await stream(`${path}/events`, { signal, headers: { Accept: "text/event-stream" } });
            for await (const frame of frames(response)) {
              if (signal.aborted) return;
              if (["status", "completed", "failed"].includes(frame.event)) {
                if (update(runEvent.parse(frame.data))) return;
              } else if (frame.event === "progress" && current?.status === "running") {
                const next = runProgress.parse(frame.data);
                setProgress(previous => !previous || next.generation > previous.generation ||
                  next.generation === previous.generation && stageOrder.indexOf(next.stage) >= stageOrder.indexOf(previous.stage) ? next : previous);
              } else if (frame.event === "error") {
                throw new ApiError(503, streamError.parse(frame.data), null);
              }
            }
            streamingFailures++;
          } catch (error) {
            if (signal.aborted) return;
            streamingFailures++;
            await pause(retryDelay(error, 2000), signal);
          }
        } else {
          await pause(5000, signal);
        }
      }
    }
    void follow().catch(() => undefined);
    return () => controller.abort();
  }, [call, path, revision, runId, stream, workspace.id]);

  return <section className="panel run-view"><h2>Comparative research</h2>
    <Link href={`${root}/history`}>Back to history</Link>
    {run && !(error instanceof ApiError && [401, 404].includes(error.status)) && <div className="run-state" aria-live="polite">
      <Status value={run.status} />
      {run.status === "queued" && <p>The report is queued. You can leave this page and return from History.</p>}
      {run.status === "running" && <p>{progress ? stages[progress.stage] : "The report is running."} You can return from History at any time.</p>}
      {run.status === "failed" && <p>The report failed ({run.error.code.replaceAll("_", " ")}). <Link href={`${root}/research`}>Start a new report</Link>.</p>}
      {run.status === "completed" && <Link className="button" href={`${root}/reports/${run.report_id}`}>Open report</Link>}
    </div>}
    {error ? <Failure error={error} retry={() => setRevision(value => value + 1)} /> : !run ? <Pending>Checking run status…</Pending> : null}
  </section>;
}

export function useSavedReport(id: string) {
  const { call } = useSession();
  const { workspace } = useWorkspace();
  const [revision, setRevision] = useState(0);
  const load = useCallback(async (signal: AbortSignal) => {
    const report = await call<Report>(`/reports/${encodeURIComponent(id)}`, { signal });
    if (report.workspace_id !== workspace.id || report.report_id !== id) throw new ApiError(404, null, null);
    return report;
  }, [call, id, workspace.id]);
  return { ...useResource(load, id, revision), retry: () => setRevision(value => value + 1) };
}
