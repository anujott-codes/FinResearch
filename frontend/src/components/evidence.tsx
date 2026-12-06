"use client";

import { useCallback, useId, useRef, useState, type ReactNode } from "react";
import type { Passage, ReportCitation } from "@/lib/contracts";
import { useSession } from "./session";
import { dateLabel, Failure, Pending, safeSecUrl, useResource } from "./ui";
import { workspacePath } from "./workspaces";

type Evidence = ReportCitation | Passage;
const idOf = (source: Evidence) => "kind" in source ? source.id : source.evidence_id;
type Reference = (id: string) => ReactNode;

export function EvidenceDesk({ workspaceId, citations, children }: {
  workspaceId: string; citations: Evidence[]; children: (reference: Reference) => ReactNode;
}) {
  const [selected, setSelected] = useState<string>();
  const trigger = useRef<HTMLElement>(null);
  const panel = useRef<HTMLElement>(null);
  const heading = useId();
  const active = citations.find(item => idOf(item) === selected);
  const lookup = new Map(citations.map((item, index) => [idOf(item), index + 1]));

  function reference(id: string) {
    const number = lookup.get(id);
    if (!number) return null;
    return <button className="citation" type="button" key={id} aria-label={`Inspect source ${number}`} onClick={event => {
      trigger.current = event.currentTarget;
      setSelected(id);
      requestAnimationFrame(() => panel.current?.focus());
    }}>{number}</button>;
  }

  return <div className="reading-layout">
    <div className="reading-body">{children(reference)}</div>
    {citations.length > 0 && <aside className="source-pane" ref={panel} tabIndex={-1} aria-labelledby={heading}>
      <h3 id={heading}>Sources <span className="muted">({citations.length})</span></h3>
      {active ? <>
        <p className="source-index">Source {lookup.get(idOf(active))}</p>
        {"kind" in active ? <SavedSource source={active} /> : <PassageSource id={active.evidence_id} workspaceId={workspaceId} />}
        <button className="button secondary" onClick={() => { setSelected(undefined); trigger.current?.focus(); }}>Back to result</button>
      </> : <p className="muted">Select a source number beside a figure or excerpt to inspect its evidence.</p>}
    </aside>}
  </div>;
}

function SavedSource({ source }: { source: ReportCitation }) {
  const link = safeSecUrl(source.url, source.kind === "chunk" ? source.anchor : null);
  return <>
    <p><strong>{source.ticker} FY{source.fiscal_year} {source.kind === "fact" ? source.form : "10-K"}</strong></p>
    {source.kind === "fact" ? <dl>
      <dt>Reporting period</dt><dd>{source.period_start ? `${dateLabel(source.period_start)} to ` : ""}{dateLabel(source.period_end)}</dd>
      <dt>Filed</dt><dd>{dateLabel(source.filed_date)}</dd>
      <dt>Accession</dt><dd>{source.accession}</dd>
      <dt>XBRL concept</dt><dd>{source.taxonomy}:{source.concept}</dd>
    </dl> : source.section && <p>{source.section}</p>}
    {link && <a href={link} target="_blank" rel="noreferrer">Open SEC filing ↗</a>}
  </>;
}

function PassageSource({ id, workspaceId }: { id: string; workspaceId: string }) {
  const { call } = useSession();
  const [revision, setRevision] = useState(0);
  const load = useCallback((signal: AbortSignal) => call<Passage>(`${workspacePath(workspaceId)}/evidence/${encodeURIComponent(id)}`, { signal }), [call, id, workspaceId]);
  const source = useResource(load, id, revision);
  if (source.error) return <Failure error={source.error} retry={() => setRevision(value => value + 1)} />;
  if (!source.value) return <Pending>Loading source…</Pending>;
  const item = source.value;
  const link = safeSecUrl(item.source.url, item.source.anchor);
  return <>
    <p><strong>{item.document_type === "sec_10k" ? `${item.ticker ?? "SEC"} FY${item.fiscal_year} 10-K` : item.source.filename ?? "Private PDF"}</strong></p>
    {item.section && <p>{item.section}</p>}{item.source.page != null && <p>Page {item.source.page}</p>}
    <blockquote>{item.content}</blockquote>
    {link && <a href={link} target="_blank" rel="noreferrer">Open SEC filing ↗</a>}
  </>;
}
