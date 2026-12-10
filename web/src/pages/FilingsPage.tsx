import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { apiGet, type FilingList } from "../lib/api";
import { formatDateTime, humanize } from "../lib/format";
import { Badge, Card, CompanyLink, ExternalLink, Loader, Pager } from "../components/ui";

const PAGE_SIZE = 50;

export function FilingsPage() {
  const [type, setType] = useState("");
  const [text, setText] = useState("");
  const [watchlist, setWatchlist] = useState(false);
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["filings", type, text, watchlist, page],
    queryFn: () =>
      apiGet<FilingList>("/filings", { type, q: text, watchlist: watchlist ? true : undefined, page, page_size: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  const types = q.data?.types ?? {};
  return (
    <>
      <h1>Filings feed</h1>
      <Card>
        <div className="filters">
          <label>
            Type
            <select
              value={type}
              onChange={(e) => {
                setType(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All</option>
              {Object.entries(types).map(([t, n]) => (
                <option key={t} value={t}>
                  {humanize(t)} ({n})
                </option>
              ))}
            </select>
          </label>
          <label>
            Search
            <input
              value={text}
              placeholder="subject, company, symbol"
              onChange={(e) => {
                setText(e.target.value);
                setPage(1);
              }}
            />
          </label>
          <label className="row" style={{ flexDirection: "row" }}>
            <input type="checkbox" checked={watchlist} onChange={(e) => setWatchlist(e.target.checked)} /> Watchlist only
          </label>
        </div>
      </Card>
      <Card>
        <Loader query={q}>
          {(d) =>
            d.items.length === 0 ? (
              <p className="empty">No announcements yet.</p>
            ) : (
              <>
                <table className="data">
                  <thead>
                    <tr>
                      <th>Time (IST)</th>
                      <th>Company</th>
                      <th>Type</th>
                      <th>Subject</th>
                      <th>Document</th>
                      <th>Link</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.items.map((a) => (
                      <tr key={a.id}>
                        <td className="small">
                          {formatDateTime(a.announced_at)}
                          <div className="muted">{a.exchange}</div>
                        </td>
                        <td>{a.company ? <CompanyLink company={a.company} tab="timeline" /> : (a.symbol ?? "-")}</td>
                        <td>
                          {a.classified_type ? (
                            <Badge value="info" label={humanize(a.classified_type)} />
                          ) : (
                            <span className="muted small">{a.category ?? "-"}</span>
                          )}
                        </td>
                        <td>{a.subject ?? a.category ?? "-"}</td>
                        <td>{a.parse_status ? <Badge value={a.parse_status} /> : <span className="muted">-</span>}</td>
                        <td>
                          <ExternalLink href={a.attachment_url}>PDF ↗</ExternalLink>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <Pager page={page} pageSize={PAGE_SIZE} total={d.total} onPage={setPage} />
              </>
            )
          }
        </Loader>
      </Card>
    </>
  );
}
