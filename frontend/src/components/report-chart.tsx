"use client";

import { useEffect, useRef } from "react";
import type { ReportContent } from "@/lib/contracts";
import { compareSeries, metricNames, trendSegments } from "@/lib/research";

const chartColors = ["#23639a", "#50677d"];

function TrendPlot({ group, years, tickers }: {
  group: ReturnType<typeof compareSeries>[number]; years: number[]; tickers: string[];
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const context = canvas.current?.getContext("2d");
    if (!context) return;
    const numbers = group.points.flatMap(point => point.number === null ? [] : [point.number]);
    const min = Math.min(0, ...numbers);
    const max = Math.max(0, ...numbers);
    const coordinate = (index: number, value: number) => [
      22 + index * 286 / (years.length - 1),
      114 - (value - min) * 96 / (max - min || 1),
    ] as const;
    context.clearRect(0, 0, 330, 130);
    context.strokeStyle = "#8795a2";
    context.setLineDash([]);
    context.beginPath();
    context.moveTo(...coordinate(0, 0));
    context.lineTo(...coordinate(years.length - 1, 0));
    context.stroke();
    tickers.forEach((ticker, index) => {
      const color = chartColors[index];
      context.lineWidth = 2;
      context.strokeStyle = color;
      context.fillStyle = color;
      for (const segment of trendSegments(group.points, ticker, years)) {
        const coordinates = segment.map(point => coordinate(point.index, point.value));
        context.setLineDash(index === 0 ? [] : [5, 4]);
        context.beginPath();
        coordinates.forEach(([x, y], offset) => offset ? context.lineTo(x, y) : context.moveTo(x, y));
        context.stroke();
        for (const [x, y] of coordinates) {
          context.beginPath();
          context.arc(x, y, 3, 0, 2 * Math.PI);
          context.fill();
        }
      }
    });
  }, [group, years, tickers]);
  return <><canvas ref={canvas} className="trend-plot" width={330} height={130} aria-hidden="true" />
    <div className="trend-years">{years.map(year => <span key={year}>FY{year}</span>)}</div></>;
}

export function ReportCharts({ content, kind }: { content: ReportContent; kind?: "bar" | "line" }) {
  return <div className="charts">{compareSeries(content).map(group => {
    const years = [...new Set(group.points.map(point => point.target.year))].sort();
    const tickers = [...new Set(group.points.map(point => point.target.ticker))].sort();
    const numbers = group.points.flatMap(point => point.number === null ? [] : [point.number]);
    if (!numbers.length) return null;
    const minimum = Math.min(0, ...numbers);
    const maximum = Math.max(0, ...numbers);
    const range = maximum - minimum || 1;
    const baseline = -minimum / range * 100;
    const line = years.length > 1;
    if (kind && (kind === "line") !== line) return null;
    const period = line ? Array.from(
      { length: years[years.length - 1] - years[0] + 1 }, (_, offset) => years[0] + offset,
    ) : years;
    return <figure className="chart" key={`${group.metric}:${group.unit}`}
      aria-label={`${metricNames[group.metric]} ${line ? "trend line chart" : "comparison bar chart"}`}>
      <figcaption>{metricNames[group.metric]} <span className="muted">({group.unit === "percent" ? "%" : group.unit})</span></figcaption>
      {line ? <TrendPlot group={group} years={period} tickers={tickers} /> : <div className="chart-plot" aria-hidden="true">
        <div className="zero-line" style={{ bottom: `${baseline}%` }} />
        {years.map(year => <div className="bar-group" key={year}>
          {tickers.map((ticker, index) => {
            const number = group.points.find(point => point.target.year === year && point.target.ticker === ticker)?.number;
            return <div key={ticker} className="bar-slot">{number != null && <span className="bar" data-series={index}
              title={`${ticker} FY${year}: ${number}`}
              style={{ bottom: `${Math.min(baseline, baseline + number / range * 100)}%`, height: `${Math.abs(number) / range * 100}%` }} />}</div>;
          })}
          <span className="axis-year">FY{year}</span>
        </div>)}
      </div>}
      <div className="chart-legend">{tickers.map((ticker, index) => <span key={ticker}><i data-series={index} />{ticker}</span>)}</div>
    </figure>;
  })}</div>;
}
