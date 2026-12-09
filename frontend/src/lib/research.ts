import { z } from "zod";
import type { ReportContent, Target, Value } from "./contracts";

const uuid = z.uuid();
const timestamp = z.iso.datetime({ offset: true });
const baseRun = z.object({ run_id: uuid, workspace_id: uuid, created_at: timestamp });
const outcome = z.enum(["complete", "partial", "insufficient_evidence"]);
export const runEvent = z.union([
  baseRun.extend({ status: z.enum(["queued", "running"]), attempts: z.number().int().nonnegative() }),
  baseRun.extend({ status: z.literal("failed"), finished_at: timestamp, error: z.object({ code: z.string() }) }),
  baseRun.extend({ status: z.literal("completed"), report_id: uuid, outcome, completed_at: timestamp }),
]);
export const runProgress = z.object({
  stage: z.enum(["planning", "retrieving", "verifying", "saving"]), generation: z.number().int().positive(),
});
export const answerProgress = z.object({ stage: z.enum(["retrieving", "generating", "verifying"]) });
export const streamError = z.object({ code: z.string() });
const passage = z.object({
  evidence_id: uuid, document_id: uuid, document_type: z.enum(["sec_10k", "uploaded_pdf"]),
  ticker: z.string().nullable(), fiscal_year: z.number().int().nullable(), section: z.string().nullable(),
  content: z.string(),
  source: z.object({
    url: z.string().nullable().optional(), anchor: z.string().nullable().optional(),
    filename: z.string().nullable().optional(), page: z.number().int().nullable().optional(),
  }),
});
export const answerResult = z.object({
  status: z.enum(["answered", "insufficient_evidence"]),
  mode: z.enum(["dense", "hybrid", "reranked"]),
  index_version: z.number().int(),
  statements: z.array(z.object({ text: z.string(), supports: z.array(z.object({ evidence_id: uuid, quote: z.string() })).min(1) })),
  citations: z.array(passage),
}).refine(result => {
  const evidence = new Set(result.citations.map(item => item.evidence_id));
  return result.statements.every(item => item.supports.every(support => evidence.has(support.evidence_id)));
});

export const metricNames: Record<Target["metric"], string> = {
  revenue: "Revenue", net_income: "Net income", operating_income: "Operating income",
  total_assets: "Total assets", total_liabilities: "Total liabilities",
  revenue_yoy: "Year-over-year revenue growth", net_profit_margin: "Net profit margin",
  operating_margin: "Operating margin", revenue_cagr: "Revenue CAGR", document: "Filing evidence",
};
export function exactValue(value: Value) {
  const [integer, decimal] = value.value.split(".");
  const exact = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (decimal ? `.${decimal}` : "");
  return value.unit === "USD" ? `${exact} USD` : `${exact}%`;
}

const gapNames: Record<string, string> = {
  missing_fact: "The filing data has no matching figure.",
  conflicting_fact: "Reported figures conflict.",
  incompatible_inputs: "The inputs use incompatible units or periods.",
  invalid_domain: "The calculation is undefined for these values.",
  out_of_scope: "This item is outside the selected workspace scope.",
  prior_period_outside_dataset: "The previous fiscal year is outside the dataset.",
  no_passage: "No matching filing passage was found.",
  insufficient_evidence: "The available sources do not support an answer.",
  budget_exhausted: "The run reached its research limit.",
  dependency_unavailable: "A research dependency was unavailable.",
  unsupported_document_type: "This workflow does not support that document type.",
};
export const describeGap = (code?: string) => (code && gapNames[code]) || "No verified value is available.";

export function compareSeries(content: ReportContent) {
  const targets = new Map(content.targets.map(target => [target.id, target]));
  const groups = new Map<string, { metric: Target["metric"]; unit: Value["unit"]; points: { target: Target; number: number | null }[] }>();
  for (const series of content.chart_series) {
    const key = `${series.metric}:${series.unit}`;
    const group = groups.get(key) ?? { metric: series.metric, unit: series.unit, points: [] };
    for (const point of series.points) {
      const target = targets.get(point.target_id);
      if (!target || target.ticker !== series.ticker || target.metric !== series.metric) continue;
      const number = point.value?.unit === series.unit ? Number(point.value.value) : NaN;
      group.points.push({ target, number: Number.isFinite(number) ? number : null });
    }
    groups.set(key, group);
  }
  return [...groups.values()];
}

export function trendSegments(points: ReturnType<typeof compareSeries>[number]["points"], ticker: string, years: number[]) {
  const byYear = new Map(points.filter(point => point.target.ticker === ticker).map(point => [point.target.year, point.number]));
  const segments: { index: number; value: number }[][] = [];
  let segment: { index: number; value: number }[] = [];
  for (const [index, year] of years.entries()) {
    const value = byYear.get(year);
    if (value == null) {
      segment = [];
    } else {
      if (!segment.length) segments.push(segment);
      segment.push({ index, value });
    }
  }
  return segments;
}
