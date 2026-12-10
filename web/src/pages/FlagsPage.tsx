import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { apiGet, type FlagList } from "../lib/api";
import { formatDateTime, humanize } from "../lib/format";
import { Badge, Card, CompanyLink, Loader, Pager } from "../components/ui";
import { EvidenceText } from "../components/Evidence";

const PAGE_SIZE = 100;

export function FlagsPage() {
  const [severity, setSeverity] = useState("");
  const [rule, setRule] = useState("");
  const [status, setStatus] = useState("open");
  const [text, setText] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["flags", severity, rule, status, text, page],
    queryFn: () => apiGet<FlagList>("/flags", { severity, rule_id: rule, status, q: text, page, page_size: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  const reset = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    setPage(1);
  };
  return (
    <>
      <h1>Red flags</h1>
      <Card>
        <div className="filters">
          <label>
            Status
            <select value={status} onChange={(e) => reset(setStatus)(e.target.value)}>
              <option value="open">Open</option>
              <option value="closed">Closed</option>
              <option value="all">All</option>
            </select>
          </label>
          <label>
            Severity
            <select value={severity} onChange={(e) => reset(setSeverity)(e.target.value)}>
              <option value="">All</option>
              {Object.entries(q.data?.by_severity ?? {}).map(([s, n]) => (
                <option key={s} value={s}>
                  {s} ({n})
                </option>
              ))}
            </select>
          </label>
          <label>
            Rule
            <select value={rule} onChange={(e) => reset(setRule)(e.target.value)}>
              <option value="">All</option>
              {Object.entries(q.data?.by_rule ?? {}).map(([r, n]) => (
                <option key={r} value={r}>
                  {humanize(r)} ({n})
                </option>
              ))}
            </select>
          </label>
          <label>
            Search
            <input value={text} placeholder="company or title" onChange={(e) => reset(setText)(e.target.value)} />
          </label>
        </div>
      </Card>
      <Card>
        <Loader query={q}>
          {(d) =>
            d.items.length === 0 ? (
              <p className="empty">No flags match.</p>
            ) : (
              <>
                <table className="data">
                  <thead>
                    <tr>
                      <th>Severity</th>
                      <th>Company</th>
                      <th>Flag</th>
                      <th>Evidence</th>
                      <th>First seen</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.items.map((f) => (
                      <tr key={f.id}>
                        <td>
                          <Badge value={f.severity} />
                        </td>
                        <td>
                          <CompanyLink company={f.company} tab="flags" />
                        </td>
                        <td>
                          {f.title}
                          <div className="small muted">{f.rule_id}</div>
                        </td>
                        <td>
                          <EvidenceText evidence={f.evidence} />
                        </td>
                        <td className="small">{formatDateTime(f.first_seen)}</td>
                        <td>
                          <Badge value={f.status} />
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
