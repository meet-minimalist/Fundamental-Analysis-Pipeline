import { useQuery } from "@tanstack/react-query";
import { apiGet, type DocRef, type ManagementOut } from "../../lib/api";
import { formatDate, formatPct, humanize } from "../../lib/format";
import { Chart } from "../../components/Chart";
import { Badge, Card, ExternalLink, Loader, Stat } from "../../components/ui";

export function SourceRef({ doc, page }: { doc: DocRef | null; page: number | null }) {
  if (!doc) return <span className="muted">-</span>;
  return (
    <span className="small">
      <ExternalLink href={doc.source_url}>{humanize(doc.doc_type)}</ExternalLink>
      {page !== null && ` p.${page}`}
    </span>
  );
}

export function ManagementTab({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["management", isin], queryFn: () => apiGet<ManagementOut>(`/companies/${isin}/management`) });
  return (
    <Loader query={q}>
      {(d) => {
        const toneScores = d.tone
          .filter((t) => t.key === "tone_score" && typeof t.value.score === "number" && t.period_end)
          .sort((a, b) => (a.period_end! < b.period_end! ? -1 : 1));
        return (
          <>
            <div className="stats">
              <Stat label="Say-do hit rate" value={d.hit_rate === null ? "-" : formatPct(d.hit_rate * 100, 0)} />
              {["met", "partly_met", "missed", "dropped", "pending", "unverifiable"].map((s) => (
                <Stat key={s} label={humanize(s)} value={d.status_counts[s] ?? 0} />
              ))}
            </div>
            <Card title="Guidance ledger (say-do)">
              {d.guidance.length === 0 ? (
                <p className="empty">No guidance extracted yet.</p>
              ) : (
                <table className="data">
                  <thead>
                    <tr>
                      <th>Made on</th>
                      <th>Promise</th>
                      <th>Due</th>
                      <th>Status</th>
                      <th>Quote</th>
                      <th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.guidance.map((g) => (
                      <tr key={g.id}>
                        <td className="small">
                          {formatDate(g.made_on)}
                          <div className="muted">{g.speaker ?? ""}</div>
                        </td>
                        <td>
                          {g.target_text}
                          <div className="small muted">{humanize(g.metric)}</div>
                        </td>
                        <td className="small">{formatDate(g.due_period_end)}</td>
                        <td>
                          <Badge value={g.status} />
                          {g.resolved_on && <div className="small muted">{formatDate(g.resolved_on)}</div>}
                        </td>
                        <td className="quote small">{g.quote}</td>
                        <td>
                          <SourceRef doc={g.document} page={g.page} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <p className="small muted">Hit rate = (met + half of partly met) / resolved promises (met, partly met, missed, dropped).</p>
            </Card>
            <Card title="Management tone">
              {toneScores.length > 1 && (
                <Chart
                  height={220}
                  option={{
                    tooltip: { trigger: "axis" },
                    grid: { left: 40, right: 20, top: 10, bottom: 30 },
                    xAxis: { type: "category", data: toneScores.map((t) => t.period_end) },
                    yAxis: { type: "value", min: -1, max: 1 },
                    series: [{ type: "line", name: "Tone score", data: toneScores.map((t) => t.value.score) }],
                  }}
                />
              )}
              {d.tone.length === 0 ? (
                <p className="empty">No tone analysis yet.</p>
              ) : (
                <table className="data">
                  <thead>
                    <tr>
                      <th>Period</th>
                      <th>Item</th>
                      <th>Value</th>
                      <th>Quote</th>
                      <th>Checked</th>
                      <th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.tone.map((t) => (
                      <tr key={t.id}>
                        <td className="small">{formatDate(t.period_end)}</td>
                        <td>{humanize(t.key)}</td>
                        <td className="small">
                          {Object.entries(t.value)
                            .map(([k, v]) => `${humanize(k)}: ${String(v)}`)
                            .join(" · ")}
                        </td>
                        <td className="quote small">{t.quote ?? "-"}</td>
                        <td>
                          {t.validated ? <Badge value="confirmed" label="quote found" /> : <Badge value="needs_review" label="not verified" />}
                          {t.validation_note && <div className="small muted">{t.validation_note}</div>}
                        </td>
                        <td>
                          <SourceRef doc={t.document} page={t.page} />
                          <div className="small muted">{t.model}</div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
          </>
        );
      }}
    </Loader>
  );
}
