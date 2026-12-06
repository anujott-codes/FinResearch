"use client";

import type { Report } from "@/lib/contracts";
import { EvidenceDesk } from "./evidence";
import { ReportCharts } from "./report-chart";
import { Gaps, Values } from "./results";
import { dateLabel, Status } from "./ui";

export function ReportResults({ report }: { report: Report }) {
  const content = report.report;
  const targets = new Map(content.targets.map(item => [item.id, item]));
  const comparisonIds = new Set(content.comparison.map(item => item.target_id));
  return <EvidenceDesk workspaceId={report.workspace_id} citations={report.citations}>
    {reference => <article className="report">
      <header className="panel result"><div className="section-title"><h2>{content.title}</h2><Status value={report.outcome} /></div>
        <p className="muted">Saved {dateLabel(report.report_created_at)}</p></header>
      {content.comparison.length > 0 && <section className="panel result"><h3>Financial comparison</h3>
        <ReportCharts content={content} />
        <Values targets={targets} values={content.comparison.flatMap(cell => cell.value ? [cell.value] : [])}
          gaps={content.gaps.filter(item => comparisonIds.has(item.target_id))} reference={reference} />
      </section>}
      {content.excerpts.length > 0 && <section className="panel result"><h3>Filing evidence</h3>
        {content.excerpts.map((item, index) => <blockquote key={`${item.citation_id}:${index}`}>
          <p className="muted">{targets.get(item.target_id)?.ticker} FY{targets.get(item.target_id)?.year}</p>
          {item.text} {reference(item.citation_id)}
        </blockquote>)}</section>}
      {content.gaps.length > 0 && <section className="panel result"><Gaps gaps={content.gaps} targets={targets} /></section>}
    </article>}
  </EvidenceDesk>;
}
