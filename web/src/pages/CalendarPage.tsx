import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet, type CalendarItem, type MetaOut } from "../lib/api";
import { formatDate, humanize, todayIso } from "../lib/format";
import { Badge, Card, CompanyLink, Loader } from "../components/ui";

function groupByDay(items: CalendarItem[]): [string, CalendarItem[]][] {
  const days = new Map<string, CalendarItem[]>();
  items.forEach((e) => {
    const key = e.effective_date ?? "undated";
    days.set(key, [...(days.get(key) ?? []), e]);
  });
  return [...days.entries()];
}

export function CalendarPage() {
  const [from, setFrom] = useState(todayIso(-7));
  const [to, setTo] = useState(todayIso(75));
  const [status, setStatus] = useState("");
  const [eventType, setEventType] = useState("");
  const [watchlist, setWatchlist] = useState(false);
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => apiGet<MetaOut>("/meta") });
  const q = useQuery({
    queryKey: ["calendar", from, to, status, eventType, watchlist],
    queryFn: () =>
      apiGet<CalendarItem[]>("/calendar", { from, to, status, event_type: eventType, watchlist: watchlist ? true : undefined }),
  });
  return (
    <>
      <h1>Filing calendar</h1>
      <Card>
        <div className="filters">
          <label>
            From
            <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label>
            To
            <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
          </label>
          <label>
            Status
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All</option>
              {(meta.data?.event_statuses ?? []).map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label>
            Event
            <select value={eventType} onChange={(e) => setEventType(e.target.value)}>
              <option value="">All</option>
              {(meta.data?.event_types ?? []).map((s) => (
                <option key={s} value={s}>
                  {humanize(s)}
                </option>
              ))}
            </select>
          </label>
          <label className="row" style={{ flexDirection: "row" }}>
            <input type="checkbox" checked={watchlist} onChange={(e) => setWatchlist(e.target.checked)} /> Watchlist only
          </label>
        </div>
      </Card>
      <Card>
        <Loader query={q}>
          {(items) =>
            items.length === 0 ? (
              <p className="empty">No expected events in this period.</p>
            ) : (
              groupByDay(items).map(([day, evs]) => (
                <div className="calendar-day" key={day}>
                  <h4>
                    {formatDate(day)} {day === todayIso() && <Badge value="announced" label="today" />}
                  </h4>
                  <table className="data">
                    <tbody>
                      {evs.map((e) => (
                        <tr key={e.id}>
                          <td style={{ width: "28%" }}>
                            <CompanyLink company={e.company} tab="timeline" />
                          </td>
                          <td style={{ width: "16%" }}>{humanize(e.event_type)}</td>
                          <td className="small">Period ending {formatDate(e.period_end)}</td>
                          <td className="small muted">
                            due {formatDate(e.due_date)}
                            {e.scheduled_date ? ` · scheduled ${formatDate(e.scheduled_date)}` : ""}
                          </td>
                          <td>
                            <Badge value={e.status} />
                          </td>
                          <td className="small muted">{e.notes ?? ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ))
            )
          }
        </Loader>
      </Card>
    </>
  );
}
