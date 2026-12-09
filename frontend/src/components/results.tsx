"use client";

import { type ReactNode } from "react";
import type { Answer, Gap, ResearchAnswer, Target, Value } from "@/lib/contracts";
import { describeGap, exactValue, metricNames } from "@/lib/research";
import { EvidenceDesk } from "./evidence";
import { Status, Table } from "./ui";

type Reference = (id: string) => ReactNode;

export function FilingAnswer({ workspaceId, answer, pdfOnly }: { workspaceId: string; answer: Answer; pdfOnly: boolean }) {
  return <EvidenceDesk key={answer.citations.map(item => item.evidence_id).join(":")} workspaceId={workspaceId} citations={answer.citations}>
    {reference => <section className="panel result"><h3>{pdfOnly ? "PDF answer" : "Filing answer"}</h3>
      {answer.status === "insufficient_evidence" ? <p>{pdfOnly
        ? "The indexed PDFs did not provide enough evidence for this question."
        : "The selected filings did not provide enough evidence. Try a narrower question or import more filings within scope."}</p>
        : <ol className="result-list">{answer.statements.map((item, index) => <li key={index}>
          <p>{item.text} <span className="references">{[...new Set(item.supports.map(support => support.evidence_id))].map(reference)}</span></p>
        </li>)}</ol>}
    </section>}
  </EvidenceDesk>;
}

export function ResearchResult({ workspaceId, answer }: { workspaceId: string; answer: ResearchAnswer }) {
  if (answer.kind === "clarification") return <section className="panel result" role="status"><h3>Refine your question</h3><p>{answer.message}</p></section>;
  const targets = new Map(answer.targets.map(item => [item.id, item]));
  return <EvidenceDesk key={answer.citations.map(item => item.id).join(":")} workspaceId={workspaceId} citations={answer.citations}>
    {reference => <section className="panel result"><div className="section-title"><h3>{answer.kind === "financial" ? "Financial answer" : "Filing excerpts"}</h3><Status value={answer.outcome} /></div>
      {answer.kind === "financial" ? <Values targets={targets} values={[...answer.facts, ...answer.calculations]} reference={reference} />
        : <div>{answer.excerpts.map((item, index) => <blockquote key={`${item.citation_id}:${index}`}>{item.text} {reference(item.citation_id)}</blockquote>)}</div>}
      <Gaps gaps={answer.gaps} targets={targets} />
    </section>}
  </EvidenceDesk>;
}

export function Values({ targets, values, reference, gaps = [] }: { targets: Map<number, Target>; values: Value[]; reference: Reference; gaps?: Gap[] }) {
  const rows = new Map(values.map(value => [value.target_id, value]));
  const missing = new Map(gaps.map(gap => [gap.target_id, gap]));
  const ids = [...targets.keys()].filter(id => rows.has(id) || missing.has(id));
  if (!ids.length) return null;
  return <Table label="Exact financial values" headings={["Company and period", "Metric", "Exact value", "Sources"]}>
    {ids.map(id => {
      const target = targets.get(id)!;
      const value = rows.get(id);
      return <tr key={id}><th scope="row">{target.ticker} FY{target.year}</th><td>{metricNames[target.metric]}{target.start_year ? ` from FY${target.start_year}` : ""}</td>
        <td className={value ? "numeric exact" : "numeric"}>{value ? exactValue(value) : describeGap(missing.get(id)?.code)}</td>
        <td>{value && <div className="table-sources">{value.citation_ids.map(reference)}</div>}</td></tr>;
    })}
  </Table>;
}

export function Gaps({ gaps, targets }: { gaps: Gap[]; targets: Map<number, Target> }) {
  if (!gaps.length) return null;
  return <section className="gaps"><h4>Evidence gaps</h4><ul>{gaps.map(gap => {
    const target = targets.get(gap.target_id);
    return <li key={gap.target_id}>{target && <strong>{target.ticker} FY{target.year} {metricNames[target.metric]}. </strong>}{describeGap(gap.code)}</li>;
  })}</ul></section>;
}
