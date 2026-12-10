import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { apiGet, type CalendarItem, type HomeOut } from "../lib/api";
import { formatDate, formatDateTime, formatPct, formatPrice, formatScore, humanize } from "../lib/format";
import { Badge, Card, CompanyLink, Loader, Stat } from "../components/ui";

function EventList({ items, empty }: { items: CalendarItem[]; empty: string }) {
  if (items.length === 0) return <p className="empty">{empty}</p>;
  return (
    <table className="data">
      <tbody>
        {items.map((e) => (
          <tr key={e.id}>
            <td>{formatDate(e.effective_date)}</td>
            <td>
              <CompanyLink company={e.company} tab="timeline" />
            </td>
            <td>{humanize(e.event_type)}</td>
            <td>
              <Badge value={e.status} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function HomePage() {
  const q = useQuery({ queryKey: ["home"], queryFn: () => apiGet<HomeOut>("/home", { limit: 10 }) });
  return (
    <Loader query={q}>
      {(d) => (
        <>
          <div className="stats">
            <Stat label="Companies" value={d.stats.companies} />
            <Stat label="Pilot" value={d.stats.pilot} />
            <Stat label="Watchlist" value={d.stats.watchlist} />
            <Stat label="Reports" value={d.stats.reports} />
            <Stat label="Open exclusion flags" value={d.stats.open_flags.exclude} tone={d.stats.open_flags.exclude ? "red" : ""} />
            <Stat label="Open warnings" value={d.stats.open_flags.warning} tone={d.stats.open_flags.warning ? "amber" : ""} />
          </div>
          <div className="grid grid-2">
            <Card title="Alerts (newest open flags)" actions={<Link to="/flags">All flags ›</Link>}>
              {d.alerts.length === 0 ? (
                <p className="empty">No open flags.</p>
              ) : (
                <table className="data">
                  <tbody>
                    {d.alerts.map((f) => (
                      <tr key={f.id}>
                        <td>
                          <Badge value={f.severity} />
                        </td>
                        <td>
                          <CompanyLink company={f.company} tab="flags" />
                          <div className="small muted">{f.title}</div>
                        </td>
                        <td className="small muted">{formatDateTime(f.first_seen)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
            <Card title="Top ideas (highest total score, no exclusion flag)" actions={<Link to="/screener?no_flag=exclude">Screener ›</Link>}>
              {d.top_ideas.length === 0 ? (
                <p className="empty">No scores yet.</p>
              ) : (
                <table className="data">
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Industry</th>
                      <th className="num">Price</th>
                      <th className="num">Score</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.top_ideas.map((r) => (
                      <tr key={r.isin}>
                        <td>
                          <CompanyLink company={r} />
                        </td>
                        <td className="small">{r.industry_basic ?? r.industry ?? r.industry_sector ?? "-"}</td>
                        <td className="num">
                          {formatPrice(r.price)}{" "}
                          <span className={(r.change_pct ?? 0) >= 0 ? "pos small" : "neg small"}>{formatPct(r.change_pct, 1, true)}</span>
                        </td>
                        <td className="num">
                          <b>{formatScore(r.total_score)}</b>
                          {d.min_total_score !== null && r.total_score !== null && r.total_score < d.min_total_score && (
                            <div className="small muted">below {d.min_total_score}</div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
            <Card title="Filings due this week" actions={<Link to="/calendar">Calendar ›</Link>}>
              <EventList items={d.due_this_week} empty="Nothing due in the next 7 days." />
            </Card>
            <Card title="Overdue filings">
              <EventList items={d.overdue} empty="No overdue filings." />
            </Card>
          </div>
        </>
      )}
    </Loader>
  );
}
