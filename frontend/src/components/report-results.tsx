"use client";

import type { ReactNode } from "react";
import type { Report, ReportContent, Target } from "@/lib/contracts";
import { describeGap, exactValue, metricNames } from "@/lib/research";
import { EvidenceDesk } from "./evidence";
import { ReportCharts } from "./report-chart";
import { Gaps } from "./results";
import { dateLabel, Status, Table } from "./ui";

type Reference = (id: string) => ReactNode;

function FinancialTable({ content, targets, reference }: {
  content: ReportContent; targets: Map<number, Target>; reference: Reference;
}) {
  const gaps = new Map(content.gaps.map(gap => [gap.target_id, gap]));
  const periods = new Map<string, { target: Target; cells: Map<Target["metric"], ReportContent["comparison"][number]> }>();
  const metrics = new Set<Target["metric"]>();
  for (const cell of content.comparison) {
    const target = targets.get(cell.target_id);
    if (!target) continue;
    const key = `${target.ticker}:${target.year}`;
    const row = periods.get(key) ?? { target, cells: new Map() };
    row.cells.set(target.metric, cell);
    periods.set(key, row);
    metrics.add(target.metric);
  }
  if (!periods.size) return null;
  return <Table label="Exact financial values" headings={["Company and fiscal year", ...[...metrics].map(metric => metricNames[metric])]}>
    {[...periods.values()].map(({ target, cells }) => {
      const periodEnd = [...cells.values()].find(cell => cell.value)?.value?.period_end;
      return <tr key={`${target.ticker}:${target.year}`}>
        <th scope="row">{target.ticker} FY{target.year}{periodEnd && <div className="muted">{dateLabel(periodEnd)}</div>}</th>
        {[...metrics].map(metric => {
          const cell = cells.get(metric);
          const value = cell?.value;
          return <td key={metric} className={value ? "numeric exact" : undefined}>
            {value ? <>{exactValue(value)}{targets.get(value.target_id)?.start_year && <> from FY{targets.get(value.target_id)?.start_year}</>}
              <div className="table-sources">{value.citation_ids.map(reference)}</div></>
              : cell ? describeGap(gaps.get(cell.target_id)?.code) : "—"}
          </td>;
        })}
      </tr>;
    })}
  </Table>;
}

export function ReportResults({ report }: { report: Report }) {
  const content = report.report;
  const targets = new Map(content.targets.map(item => [item.id, item]));
  const companies = [...new Set(content.targets.map(item => item.ticker))];
  const years = [...new Set(content.targets.map(item => item.year))].sort();
  return <EvidenceDesk workspaceId={report.workspace_id} citations={report.citations}>
    {reference => <article className="report">
      <header className="panel result"><div className="section-title"><h2>{content.title}</h2><Status value={report.outcome} /></div>
        <p className="muted">Saved {dateLabel(report.report_created_at)}</p></header>
      {content.sections.map(section => {
        const findings = content.findings?.filter(finding => finding.section === section.title) ?? [];
        const excerpts = content.excerpts.filter(item => section.target_ids.includes(item.target_id));
        const isEvidence = ["Filing evidence", "Business performance", "Business risks"].includes(section.title);
        return <section className="panel result" key={section.title}>
          <h3>{section.title}</h3>
          {section.title === "Executive summary" && <p>{companies.join(" and ")} across {years.map(year => `FY${year}`).join(", ")}.
            {content.gaps.length > 0 && <> {content.gaps.length} requested {content.gaps.length === 1 ? "item has" : "items have"} an evidence gap.</>}
          </p>}
          {findings.length > 0 && <ul className="report-findings">{findings.map(finding =>
            <li key={`${finding.target_ids.join(",")}:${finding.text}`}>{finding.text} {finding.citation_ids.map(reference)}</li>
          )}</ul>}
          {section.title === "Financial comparison" && <>
            <FinancialTable content={content} targets={targets} reference={reference} />
            <ReportCharts content={content} kind={content.sections.some(item => item.title === "Multi-year trends") ? "bar" : undefined} />
          </>}
          {section.title === "Multi-year trends" && <ReportCharts content={content} kind="line" />}
          {isEvidence && (excerpts.length ? excerpts.map((item, index) => <blockquote key={`${item.citation_id}:${index}`}>
            <p className="muted">{targets.get(item.target_id)?.ticker} FY{targets.get(item.target_id)?.year}</p>
            {item.text} {reference(item.citation_id)}
          </blockquote>) : <p>No verified excerpts were available for this section.</p>)}
          {section.title === "Growth and profitability" && !findings.length && <p>See the financial table for available growth rates and margins by fiscal year.</p>}
        </section>;
      })}
      {content.gaps.length > 0 && <section className="panel result"><Gaps gaps={content.gaps} targets={targets} /></section>}
    </article>}
  </EvidenceDesk>;
}
