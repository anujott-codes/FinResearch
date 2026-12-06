import type { ReportContent } from "@/lib/contracts";
import { compareSeries, metricNames } from "@/lib/research";

export function ReportCharts({ content }: { content: ReportContent }) {
  return <div className="charts" aria-hidden="true">{compareSeries(content).map(group => {
    const years = [...new Set(group.points.map(point => point.target.year))].sort();
    const tickers = [...new Set(group.points.map(point => point.target.ticker))].sort();
    const numbers = group.points.flatMap(point => point.number === null ? [] : [point.number]);
    if (!numbers.length) return null;
    const minimum = Math.min(0, ...numbers);
    const maximum = Math.max(0, ...numbers);
    const range = maximum - minimum || 1;
    const baseline = -minimum / range * 100;
    return <figure className="chart" key={`${group.metric}:${group.unit}`}>
      <figcaption>{metricNames[group.metric]} <span className="muted">({group.unit === "percent" ? "%" : group.unit})</span></figcaption>
      <div className="chart-plot">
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
      </div>
      <div className="chart-legend">{tickers.map((ticker, index) => <span key={ticker}><i data-series={index} />{ticker}</span>)}</div>
    </figure>;
  })}</div>;
}
