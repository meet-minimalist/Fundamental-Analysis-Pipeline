import { useMemo } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { apiGet, type CompanyOverview, type Ownership, type PriceSeries } from "../../lib/api";
import { formatDate, formatIndian, formatMetric, formatPrice, formatRupees, formatScore, humanize } from "../../lib/format";
import { Chart } from "../../components/Chart";
import { Card, Loader } from "../../components/ui";

function PriceChart({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["prices", isin], queryFn: () => apiGet<PriceSeries>(`/companies/${isin}/prices`, { days: 730 }) });
  return (
    <Loader query={q}>
      {(d) =>
        d.points.length === 0 ? (
          <p className="empty">No prices yet.</p>
        ) : (
          <Chart
            height={260}
            option={{
              tooltip: { trigger: "axis", valueFormatter: (v: number) => formatPrice(v) },
              grid: { left: 60, right: 20, top: 10, bottom: 50 },
              xAxis: { type: "category", data: d.points.map((p) => p.trade_date) },
              yAxis: { type: "value", scale: true },
              dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 8 }],
              series: [{ type: "line", name: `Close (${d.exchange})`, showSymbol: false, data: d.points.map((p) => p.close) }],
            }}
          />
        )
      }
    </Loader>
  );
}

function ShareholdingChart({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["ownership", isin], queryFn: () => apiGet<Ownership>(`/companies/${isin}/ownership`) });
  return (
    <Loader query={q}>
      {(d) => {
        if (d.shareholding.length === 0) return <p className="empty">No shareholding data yet.</p>;
        const periods = Array.from(new Set(d.shareholding.map((s) => s.period_end))).sort();
        const cats = Array.from(new Set(d.shareholding.map((s) => s.category)));
        const value = (p: string, c: string) => d.shareholding.find((s) => s.period_end === p && s.category === c)?.pct ?? null;
        const pledge = new Map(d.pledges.map((p) => [p.as_of, p.pledged_pct_of_promoter]));
        return (
          <>
            <Chart
              height={260}
              option={{
                tooltip: { trigger: "axis", valueFormatter: (v: number) => (v === null ? "-" : `${v.toFixed(2)}%`) },
                legend: { bottom: 0 },
                grid: { left: 45, right: 20, top: 10, bottom: 40 },
                xAxis: { type: "category", data: periods, boundaryGap: false },
                yAxis: { type: "value", max: 100, axisLabel: { formatter: "{value}%" } },
                series: cats.map((c) => ({
                  type: "line",
                  name: humanize(c),
                  stack: "total",
                  areaStyle: {},
                  showSymbol: false,
                  data: periods.map((p) => value(p, c)),
                })),
              }}
            />
            {d.pledges.length > 0 && (
              <p className="small muted">
                Promoter pledge (latest): {formatMetric("pledge_pct", pledge.get(d.pledges[d.pledges.length - 1].as_of))} of promoter
                holding, as of {formatDate(d.pledges[d.pledges.length - 1].as_of)}.
              </p>
            )}
            {d.insider_trades.length > 0 && (
              <>
                <h3>Insider trades</h3>
                <table className="data">
                  <tbody>
                    {d.insider_trades.slice(0, 8).map((t) => (
                      <tr key={t.id}>
                        <td className="small">{formatDate(t.disclosed_on)}</td>
                        <td>{t.person_name ?? "-"}</td>
                        <td className="small muted">{t.person_category ?? ""}</td>
                        <td className={t.txn_type === "sell" ? "neg" : "pos"}>{t.txn_type}</td>
                        <td className="num">{formatIndian(t.shares, 0)} sh</td>
                        <td className="num">{formatRupees(t.value)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
            {d.deals.length > 0 && (
              <>
                <h3>Bulk and block deals</h3>
                <table className="data">
                  <tbody>
                    {d.deals.slice(0, 8).map((t) => (
                      <tr key={t.id}>
                        <td className="small">{formatDate(t.deal_date)}</td>
                        <td>{t.client_name ?? "-"}</td>
                        <td>{t.deal_type}</td>
                        <td className={t.side === "sell" ? "neg" : "pos"}>{t.side ?? "-"}</td>
                        <td className="num">{formatIndian(t.quantity, 0)} sh</td>
                        <td className="num">{formatPrice(t.price)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </>
        );
      }}
    </Loader>
  );
}

export function OverviewTab({ data }: { data: CompanyOverview }) {
  const c = data.company;
  const pillarOption = useMemo(
    () => ({
      tooltip: { trigger: "axis" },
      grid: { left: 150, right: 30, top: 10, bottom: 20 },
      xAxis: { type: "value", min: 0, max: 100 },
      yAxis: { type: "category", data: data.pillars.map((p) => humanize(p.pillar)), inverse: true },
      series: [
        {
          type: "bar",
          data: data.pillars.map((p) => p.value),
          label: { show: true, position: "right", formatter: (x: { value: number }) => formatScore(x.value) },
        },
      ],
    }),
    [data.pillars],
  );
  return (
    <div className="grid grid-2">
      <Card title="Price (2 years)">
        <PriceChart isin={c.isin} />
        <div className="kv">
          <div>
            <div className="k">Last close</div>
            <div className="v">
              {formatPrice(data.price?.close)} <span className="small muted">{formatDate(data.price?.trade_date)}</span>
            </div>
          </div>
          <div>
            <div className="k">52-week high / low</div>
            <div className="v">
              {formatPrice(data.high_52w)} / {formatPrice(data.low_52w)}
            </div>
          </div>
          <div>
            <div className="k">Market cap</div>
            <div className="v">{formatRupees(data.market_cap)}</div>
          </div>
          <div>
            <div className="k">Shares outstanding</div>
            <div className="v">{formatIndian(c.shares_outstanding, 0)}</div>
          </div>
        </div>
      </Card>
      <Card title={`Scores by pillar${data.score_as_of ? ` (as of ${formatDate(data.score_as_of)})` : ""}`}>
        {data.pillars.length === 0 ? (
          <p className="empty">No scores yet.</p>
        ) : (
          <>
            <Chart height={240} option={pillarOption} />
            <p className="small muted">
              Total score <b>{formatScore(data.total_score)}</b> / 100. Weights from config/scoring.yaml; scores are percentiles inside the
              industry.
            </p>
          </>
        )}
      </Card>
      <Card title="Key metrics (latest)">
        {data.key_metrics.length === 0 ? (
          <p className="empty">No metrics yet.</p>
        ) : (
          <div className="kv">
            {data.key_metrics.slice(0, 24).map((m) => (
              <div key={m.metric} title={`${m.period_type} ${m.basis} ${m.period_end}`}>
                <div className="k">{humanize(m.metric)}</div>
                <div className="v">
                  {formatMetric(m.metric, m.value)}
                  {m.peer_percentile !== null && <span className="small muted"> · p{m.peer_percentile.toFixed(0)}</span>}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
      <Card title="Shareholding">
        <ShareholdingChart isin={c.isin} />
      </Card>
      <Card title="Company">
        <div className="kv">
          {(
            [
              ["CIN", c.cin],
              ["Macro sector", c.industry_macro],
              ["Sector", c.industry_sector],
              ["Industry", c.industry],
              ["Basic industry", c.industry_basic],
              ["Accounting template", c.accounting_template],
              ["Face value", c.face_value !== null ? `₹${c.face_value}` : null],
              ["Status", c.status],
            ] as [string, string | null][]
          ).map(([k, v]) => (
            <div key={k}>
              <div className="k">{k}</div>
              <div className="v">{v ?? "-"}</div>
            </div>
          ))}
        </div>
      </Card>
      <Card title="Latest report">
        {data.latest_report ? (
          <>
            <p>
              <Link to={`/reports/${data.latest_report.id}`}>Report as of {formatDate(data.latest_report.as_of)}</Link>
            </p>
            <p className="small">{data.latest_report.summary}</p>
          </>
        ) : (
          <p className="empty">No report yet.</p>
        )}
      </Card>
    </div>
  );
}
