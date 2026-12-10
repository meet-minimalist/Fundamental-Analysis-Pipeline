import { useQuery } from "@tanstack/react-query";
import { apiGet, type SettingsOut } from "../lib/api";
import { humanize } from "../lib/format";
import { Chart } from "../components/Chart";
import { Badge, Card, CompanyLink, Loader } from "../components/ui";
import { WatchButton } from "../components/WatchButton";

const show = (v: unknown) => (typeof v === "object" && v !== null ? JSON.stringify(v) : String(v));

export function SettingsPage() {
  const q = useQuery({ queryKey: ["settings"], queryFn: () => apiGet<SettingsOut>("/settings") });
  return (
    <Loader query={q}>
      {(d) => (
        <>
          <h1>Settings</h1>
          <p className="muted">Read-only. Change the values in config/scoring.yaml, config/redflags.yaml and config/settings.yaml.</p>
          <div className="grid grid-2">
            <Card title="Pillar weights">
              <Chart
                height={240}
                option={{
                  tooltip: { trigger: "axis" },
                  grid: { left: 150, right: 20, top: 10, bottom: 20 },
                  xAxis: { type: "value", max: 0.3, axisLabel: { formatter: (v: number) => `${(v * 100).toFixed(0)}%` } },
                  yAxis: { type: "category", data: d.pillars.map((p) => humanize(p.name)), inverse: true },
                  series: [{ type: "bar", data: d.pillars.map((p) => p.weight ?? 0) }],
                }}
              />
              <table className="data">
                <thead>
                  <tr>
                    <th>Pillar / component</th>
                    <th>Direction</th>
                    <th className="num">Weight</th>
                  </tr>
                </thead>
                <tbody>
                  {d.pillars.flatMap((p) => [
                    <tr key={p.name}>
                      <td>
                        <b>{humanize(p.name)}</b>
                      </td>
                      <td />
                      <td className="num">
                        <b>{p.weight ?? "-"}</b>
                      </td>
                    </tr>,
                    ...p.components.map((c) => (
                      <tr key={`${p.name}.${c.name}`}>
                        <td style={{ paddingLeft: 24 }}>{humanize(c.name)}</td>
                        <td className="small">{humanize(c.direction)}</td>
                        <td className="num">{c.weight ?? "-"}</td>
                      </tr>
                    )),
                  ])}
                </tbody>
              </table>
            </Card>
            <div>
              <Card title="Universe and storage">
                <div className="kv">
                  {Object.entries({ ...d.universe, ...d.storage, min_peers: d.min_peers }).map(([k, v]) => (
                    <div key={k}>
                      <div className="k">{humanize(k)}</div>
                      <div className="v">{show(v)}</div>
                    </div>
                  ))}
                  {Object.entries(d.shortlist).map(([k, v]) => (
                    <div key={`s.${k}`}>
                      <div className="k">Shortlist: {humanize(k)}</div>
                      <div className="v">{show(v)}</div>
                    </div>
                  ))}
                </div>
              </Card>
              <Card title={`Watchlist (${d.watchlist.length})`}>
                {d.watchlist.length === 0 ? (
                  <p className="empty">No company on the watchlist. Use the star on the screener or a company page.</p>
                ) : (
                  <table className="data">
                    <tbody>
                      {d.watchlist.map((c) => (
                        <tr key={c.isin}>
                          <td>
                            <WatchButton isin={c.isin} value={c.is_watchlist} />
                          </td>
                          <td>
                            <CompanyLink company={c} />
                          </td>
                          <td className="small muted">{c.isin}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
            </div>
          </div>
          <Card title={`Red-flag rules (${d.redflag_rules.length})`}>
            <table className="data">
              <thead>
                <tr>
                  <th>Severity</th>
                  <th>Rule</th>
                  <th>Title</th>
                  <th>Thresholds</th>
                </tr>
              </thead>
              <tbody>
                {d.redflag_rules.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <Badge value={r.severity} />
                    </td>
                    <td className="small">{r.id}</td>
                    <td>{r.title ?? "-"}</td>
                    <td className="small">
                      {Object.entries(r.params)
                        .map(([k, v]) => `${humanize(k)}: ${show(v)}`)
                        .join(" · ") || "-"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}
    </Loader>
  );
}
