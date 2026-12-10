import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet, type FinancialTable, type MetricSeriesResult } from "../../lib/api";
import { CRORE, formatDate, formatIndian, formatPct, humanize, toCrore } from "../../lib/format";
import { Chart } from "../../components/Chart";
import { Card, Loader } from "../../components/ui";

// Line items used for the revenue / profit chart, first match wins (keys of stockintel.xbrl.taxonomy).
const REVENUE_KEYS = ["revenue_from_operations", "total_revenue", "revenue", "total_income"];
const PROFIT_KEYS = ["profit_after_tax", "net_profit", "profit_attributable_owners", "profit_for_period"];

const STATEMENTS: Record<string, string> = {
  pl: "Profit and loss",
  bs: "Balance sheet",
  cf: "Cash flow",
  segment: "Segments",
  other: "Other",
};
const PERIODS: Record<string, string> = { Q: "Quarterly", H: "Half-yearly", "9M": "Nine months", FY: "Yearly", I: "Point in time" };

const pick = (t: FinancialTable, keys: string[]) => {
  for (const k of keys) {
    const row = t.rows.find((r) => r.line_item === k && r.dimension === "");
    if (row) return row;
  }
  return undefined;
};

function RevenueProfitChart({ isin, basis, periodType }: { isin: string; basis: string; periodType: string }) {
  const q = useQuery({
    queryKey: ["financials", isin, basis, "pl", periodType],
    queryFn: () => apiGet<FinancialTable>(`/companies/${isin}/financials`, { basis, statement: "pl", period_type: periodType, limit: 12 }),
  });
  return (
    <Loader query={q}>
      {(t) => {
        const rev = pick(t, REVENUE_KEYS);
        const pat = pick(t, PROFIT_KEYS);
        if (!rev && !pat) return <p className="empty">No revenue or profit line items for this view.</p>;
        const cr = (vals: (number | null)[] | undefined) => (vals ?? []).map((v) => (v === null ? null : Math.round((v / CRORE) * 100) / 100));
        return (
          <Chart
            option={{
              tooltip: { trigger: "axis", valueFormatter: (v: number) => (v === null ? "-" : `₹${formatIndian(v, 1)} Cr`) },
              legend: { bottom: 0 },
              grid: { left: 70, right: 20, top: 10, bottom: 40 },
              xAxis: { type: "category", data: t.periods },
              yAxis: { type: "value", name: "₹ Cr" },
              series: [
                { type: "bar", name: humanize(rev?.line_item ?? "revenue"), data: cr(rev?.values) },
                { type: "bar", name: humanize(pat?.line_item ?? "profit"), data: cr(pat?.values) },
              ],
            }}
          />
        );
      }}
    </Loader>
  );
}

function MarginChart({ isin, basis, periodType }: { isin: string; basis: string; periodType: string }) {
  const metricType = periodType === "I" ? "FY" : periodType;
  const q = useQuery({
    queryKey: ["metrics", isin, basis, metricType],
    queryFn: () => apiGet<MetricSeriesResult>(`/companies/${isin}/metrics`, { basis, period_type: metricType }),
  });
  return (
    <Loader query={q}>
      {(d) => {
        const series = d.series.filter((s) => s.metric.includes("margin"));
        if (series.length === 0) return <p className="empty">No margin metrics for this view.</p>;
        const periods = Array.from(new Set(series.flatMap((s) => s.points.map((p) => p.period_end)))).sort();
        return (
          <Chart
            option={{
              tooltip: { trigger: "axis", valueFormatter: (v: number) => formatPct(v, 1) },
              legend: { bottom: 0 },
              grid: { left: 50, right: 20, top: 10, bottom: 40 },
              xAxis: { type: "category", data: periods },
              yAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
              series: series.map((s) => ({
                type: "line",
                name: humanize(s.metric),
                data: periods.map((p) => s.points.find((x) => x.period_end === p)?.value ?? null),
              })),
            }}
          />
        );
      }}
    </Loader>
  );
}

export function FinancialsTab({ isin }: { isin: string }) {
  const [sel, setSel] = useState<{ basis?: string; statement?: string; period_type?: string }>({});
  const q = useQuery({
    queryKey: ["financials", isin, sel.basis, sel.statement, sel.period_type],
    queryFn: () => apiGet<FinancialTable>(`/companies/${isin}/financials`, { ...sel, limit: 12 }),
  });
  return (
    <Loader query={q}>
      {(t) => {
        if (t.available.length === 0) return <Card><p className="empty">No financial statements yet for this company.</p></Card>;
        const bases = Array.from(new Set(t.available.map((a) => a.basis)));
        const statements = Array.from(new Set(t.available.filter((a) => a.basis === t.basis).map((a) => a.statement)));
        const periodTypes = t.available.filter((a) => a.basis === t.basis && a.statement === t.statement).map((a) => a.period_type);
        const inr = t.unit === "INR";
        const chartPeriod = t.statement === "pl" || t.statement === "segment" ? (t.period_type ?? "Q") : "FY";
        return (
          <>
            <Card>
              <div className="row">
                <select value={t.basis ?? ""} onChange={(e) => setSel({ basis: e.target.value })}>
                  {bases.map((b) => (
                    <option key={b} value={b}>
                      {humanize(b)}
                    </option>
                  ))}
                </select>
                <select value={t.statement ?? ""} onChange={(e) => setSel({ basis: t.basis ?? undefined, statement: e.target.value })}>
                  {statements.map((s) => (
                    <option key={s} value={s}>
                      {STATEMENTS[s] ?? s}
                    </option>
                  ))}
                </select>
                <select
                  value={t.period_type ?? ""}
                  onChange={(e) => setSel({ basis: t.basis ?? undefined, statement: t.statement ?? undefined, period_type: e.target.value })}
                >
                  {periodTypes.map((p) => (
                    <option key={p} value={p}>
                      {PERIODS[p] ?? p}
                    </option>
                  ))}
                </select>
                <span className="muted small">{inr ? "Values in ₹ crore" : `Unit: ${t.unit ?? "-"}`}</span>
              </div>
            </Card>
            <div className="grid grid-2">
              <Card title="Revenue and profit">
                <RevenueProfitChart isin={isin} basis={t.basis ?? "consolidated"} periodType={chartPeriod} />
              </Card>
              <Card title="Margins">
                <MarginChart isin={isin} basis={t.basis ?? "consolidated"} periodType={chartPeriod} />
              </Card>
            </div>
            <Card title={`${STATEMENTS[t.statement ?? ""] ?? t.statement} · ${humanize(t.basis)} · ${PERIODS[t.period_type ?? ""] ?? t.period_type}`}>
              {t.rows.length === 0 ? (
                <p className="empty">No rows.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Line item</th>
                        {t.periods.map((p) => (
                          <th key={p} className="num">
                            {formatDate(p)}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {t.rows.map((r) => (
                        <tr key={`${r.line_item}|${r.dimension}`}>
                          <td>
                            {humanize(r.line_item)}
                            {r.dimension && <span className="muted"> · {r.dimension}</span>}
                          </td>
                          {r.values.map((v, i) => (
                            <td key={i} className="num">
                              {inr ? toCrore(v) : formatIndian(v, 2)}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </>
        );
      }}
    </Loader>
  );
}
