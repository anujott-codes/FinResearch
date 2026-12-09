import assert from "node:assert/strict";
import test from "node:test";
import { ApiError, internalReturn, message, retryAfterDeadline } from "../src/lib/api";
import type { ReportContent } from "../src/lib/contracts";
import { compareSeries, exactValue, runEvent, trendSegments } from "../src/lib/research";
import { frames } from "../src/lib/sse";

test("SSE handles heartbeat, multibyte split, CRLF and multiple messages", async () => {
  const raw = new TextEncoder().encode(': heartbeat\r\n\r\nevent: progress\r\ndata: {"stage":"checking €"}\r\n\r\nevent: result\ndata: {\ndata: "ready":true}\n\n');
  const body = new ReadableStream<Uint8Array>({ start(controller) {
    for (const byte of raw) controller.enqueue(Uint8Array.of(byte));
    controller.close();
  } });
  const events = [];
  for await (const message of frames(new Response(body, { headers: { "content-type": "text/event-stream" } }))) {
    events.push(message);
  }
  assert.deepEqual(events, [
    { event: "progress", data: { stage: "checking €" } }, { event: "result", data: { ready: true } },
  ]);
});

test("run frames reject incomplete terminal state", () => {
  assert.equal(runEvent.safeParse({ status: "completed", run_id: crypto.randomUUID() }).success, false);
});

test("report rejection names each unsupported item", () => {
  const detail = { code: "unsupported_question", unsupported_items: [
    { kind: "metric", label: "EPS" }, { kind: "company", label: "Tesla" },
  ] };
  assert.match(message(new ApiError(422, detail, null)), /EPS, Tesla/);
  assert.match(message(new ApiError(422, { code: detail.code }, null)), /supported financial metrics/);
});

test("chart gap and exact decimals use structured data", () => {
  const content: ReportContent = {
    schema_version: 1, title: "Compare", sections: [], facts: [], calculations: [], comparison: [],
    excerpts: [], gaps: [{ target_id: 2, code: "missing_fact" }],
    targets: [
      { id: 1, ticker: "AAPL", year: 2022, metric: "revenue" },
      { id: 2, ticker: "AAPL", year: 2023, metric: "revenue" },
    ],
    chart_series: [{ ticker: "AAPL", metric: "revenue", unit: "USD", points: [
      { target_id: 1, value: { target_id: 1, value: "9007199254740993.005", unit: "USD", citation_ids: [], period_end: "2022-09-24" }, gap_target_id: null },
      { target_id: 2, value: null, gap_target_id: 2 },
    ] }],
  };
  assert.equal(compareSeries(content)[0].points[1].number, null);
  assert.equal(exactValue(content.chart_series[0].points[0].value!), "9,007,199,254,740,993.005 USD");
});

test("trend keeps zero values and breaks at a missing year", () => {
  const points = [
    { target: { id: 1, ticker: "AAPL", year: 2022, metric: "revenue_yoy" }, number: 0 },
    { target: { id: 2, ticker: "AAPL", year: 2023, metric: "revenue_yoy" }, number: null },
    { target: { id: 3, ticker: "AAPL", year: 2024, metric: "revenue_yoy" }, number: -2.8 },
  ] as const;
  assert.deepEqual(trendSegments([...points], "AAPL", [2022, 2023, 2024]), [
    [{ index: 0, value: 0 }], [{ index: 2, value: -2.8 }],
  ]);
});

test("auth return paths stay within the workspace application", () => {
  assert.equal(internalReturn("/workspaces/id/reports/report"), "/workspaces/id/reports/report");
  assert.equal(internalReturn("//outside.example"), "/workspaces");
  assert.equal(internalReturn("/workspaces\\outside.example"), "/workspaces");
});


test("Retry-After accepts seconds and HTTP dates and rejects invalid values", () => {
  const now = Date.UTC(2026, 11, 6, 12, 0);
  assert.equal(retryAfterDeadline("60", now), now + 60_000);
  assert.equal(retryAfterDeadline("Sun, 06 Dec 2026 12:01:00 GMT", now), now + 60_000);
  assert.equal(retryAfterDeadline("Sun, 06 Dec 2026 11:00:00 GMT", now), now);
  assert.equal(retryAfterDeadline("-30", now), undefined);
  assert.equal(retryAfterDeadline("1.5", now), undefined);
  assert.equal(retryAfterDeadline(null, now), undefined);
});
