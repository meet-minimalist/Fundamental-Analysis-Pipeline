import { useState } from "react";
import { Link } from "react-router";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  apiGet,
  type DocumentPage,
  type FlagOut,
  type PersonRole,
  type Rating,
  type RegulatoryOut,
  type ReportOut,
  type TimelineItem,
} from "../../lib/api";
import { formatBytes, formatDate, formatDateTime, formatIndian, formatRupees, humanize } from "../../lib/format";
import { Badge, Card, ExternalLink, Loader, Pager } from "../../components/ui";
import { EvidenceText } from "../../components/Evidence";
import { ReportTable } from "../ReportsPage";

// ---------------------------------------------------------------- people

function PeopleTable({ rows }: { rows: PersonRole[] }) {
  return (
    <table className="data">
      <thead>
        <tr>
          <th>Name</th>
          <th>Role</th>
          <th>Tenure</th>
          <th>Profile</th>
          <th>Other companies</th>
          <th>Regulatory</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((p) => (
          <tr key={p.role_id}>
            <td>
              <b>{p.name}</b>
              <div className="small muted">{p.din ? `DIN ${p.din}` : ""}</div>
            </td>
            <td>
              {humanize(p.role)}
              <div className="small muted">{p.category ?? ""}</div>
            </td>
            <td className="small">
              {formatDate(p.start_date)} – {p.end_date ? formatDate(p.end_date) : "now"}
              {p.end_reason && <div className="muted">{p.end_reason}</div>}
            </td>
            <td className="small">
              {Object.entries(p.profile)
                .map(([k, v]) => `${humanize(k)}: ${String(v)}`)
                .join(" · ") || "-"}
            </td>
            <td className="small">
              {p.other_roles.length === 0
                ? "-"
                : p.other_roles.map((o) => (
                    <div key={`${o.isin}${o.role}`}>
                      <Link to={`/company/${o.isin}/people`}>{o.name}</Link> ({humanize(o.role)}
                      {o.current ? "" : ", past"})
                    </div>
                  ))}
            </td>
            <td className="small">
              {p.regulatory_actions.length === 0
                ? "-"
                : p.regulatory_actions.map((a) => (
                    <div key={a.id}>
                      <Badge value="exclude" label={a.regulator} /> <ExternalLink href={a.url}>{a.title}</ExternalLink>
                    </div>
                  ))}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function PeopleTab({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["people", isin], queryFn: () => apiGet<PersonRole[]>(`/companies/${isin}/people`) });
  return (
    <Loader query={q}>
      {(rows) => {
        const current = rows.filter((r) => r.current);
        const past = rows.filter((r) => !r.current);
        return (
          <>
            <Card title={`Current directors and key people (${current.length})`}>
              {current.length === 0 ? <p className="empty">No people data yet.</p> : <PeopleTable rows={current} />}
            </Card>
            {past.length > 0 && (
              <Card title={`Past roles (${past.length})`}>
                <PeopleTable rows={past} />
              </Card>
            )}
          </>
        );
      }}
    </Loader>
  );
}

// ---------------------------------------------------------------- flags and ratings

export function FlagsTab({ isin }: { isin: string }) {
  const flags = useQuery({ queryKey: ["cflags", isin], queryFn: () => apiGet<FlagOut[]>(`/companies/${isin}/flags`) });
  const ratings = useQuery({ queryKey: ["ratings", isin], queryFn: () => apiGet<Rating[]>(`/companies/${isin}/ratings`) });
  const reg = useQuery({ queryKey: ["regulatory", isin], queryFn: () => apiGet<RegulatoryOut>(`/companies/${isin}/regulatory`) });
  return (
    <>
      <Card title="Red flags">
        <Loader query={flags}>
          {(rows) =>
            rows.length === 0 ? (
              <p className="empty">No flags.</p>
            ) : (
              <table className="data">
                <thead>
                  <tr>
                    <th>Severity</th>
                    <th>Flag</th>
                    <th>Evidence</th>
                    <th>First / last seen</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((f) => (
                    <tr key={f.id}>
                      <td>
                        <Badge value={f.severity} />
                      </td>
                      <td>
                        {f.title}
                        <div className="small muted">{f.rule_id}</div>
                      </td>
                      <td>
                        <EvidenceText evidence={f.evidence} />
                      </td>
                      <td className="small">
                        {formatDateTime(f.first_seen)}
                        <div className="muted">{formatDateTime(f.last_seen)}</div>
                      </td>
                      <td>
                        <Badge value={f.status} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          }
        </Loader>
      </Card>
      <Card title="Credit rating history">
        <Loader query={ratings}>
          {(rows) =>
            rows.length === 0 ? (
              <p className="empty">No rating actions.</p>
            ) : (
              <table className="data">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Agency</th>
                    <th>Instrument</th>
                    <th className="num">Amount</th>
                    <th>Rating</th>
                    <th>Outlook</th>
                    <th>Action</th>
                    <th>Rationale</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id}>
                      <td className="small">{formatDate(r.action_date)}</td>
                      <td>{r.agency}</td>
                      <td className="small">{r.instrument ?? "-"}</td>
                      <td className="num">{r.amount_cr !== null ? `₹${formatIndian(r.amount_cr, 0)} Cr` : "-"}</td>
                      <td>
                        <b>{r.rating ?? "-"}</b>
                        {r.issuer_not_cooperating && <Badge value="warning" label="not cooperating" />}
                      </td>
                      <td>{r.outlook ?? "-"}</td>
                      <td>
                        <Badge value={r.action} />
                      </td>
                      <td>
                        <ExternalLink href={r.rationale_url} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          }
        </Loader>
      </Card>
      <Card title="Regulatory actions and surveillance">
        <Loader query={reg}>
          {(d) => (
            <>
              {d.actions.length === 0 ? (
                <p className="empty">No regulatory actions.</p>
              ) : (
                <table className="data">
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Regulator</th>
                      <th>Type</th>
                      <th>Title</th>
                      <th className="num">Amount</th>
                      <th>Match</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.actions.map((a) => (
                      <tr key={a.id}>
                        <td className="small">{formatDate(a.order_date)}</td>
                        <td>{a.regulator}</td>
                        <td>{humanize(a.action_type)}</td>
                        <td>
                          <ExternalLink href={a.url}>{a.title}</ExternalLink>
                        </td>
                        <td className="num">{formatRupees(a.amount)}</td>
                        <td>
                          <Badge value={a.match_status} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <h3 style={{ marginTop: 12 }}>Surveillance</h3>
              {d.surveillance.length === 0 ? (
                <p className="empty">Not on any surveillance list.</p>
              ) : (
                <table className="data">
                  <tbody>
                    {d.surveillance.map((s) => (
                      <tr key={s.id}>
                        <td>{s.exchange}</td>
                        <td>
                          <Badge value="warning" label={s.measure} />
                        </td>
                        <td>{s.stage ?? "-"}</td>
                        <td className="small">since {formatDate(s.start_date)}</td>
                        <td className="small muted">as of {formatDate(s.as_of)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </Loader>
      </Card>
    </>
  );
}

// ---------------------------------------------------------------- documents

export function DocumentsTab({ isin }: { isin: string }) {
  const [docType, setDocType] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["documents", isin, docType, page],
    queryFn: () => apiGet<DocumentPage>(`/companies/${isin}/documents`, { doc_type: docType, page, page_size: 50 }),
    placeholderData: keepPreviousData,
  });
  return (
    <Card
      title="Documents"
      actions={
        <select
          value={docType}
          onChange={(e) => {
            setDocType(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All types</option>
          {Object.entries(q.data?.doc_types ?? {}).map(([t, n]) => (
            <option key={t} value={t}>
              {humanize(t)} ({n})
            </option>
          ))}
        </select>
      }
    >
      <Loader query={q}>
        {(d) =>
          d.items.length === 0 ? (
            <p className="empty">No documents yet.</p>
          ) : (
            <>
              <table className="data">
                <thead>
                  <tr>
                    <th>Published</th>
                    <th>Type</th>
                    <th>Title</th>
                    <th>Period</th>
                    <th className="num">Pages</th>
                    <th className="num">Size</th>
                    <th>Parse status</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  {d.items.map((doc) => (
                    <tr key={doc.id}>
                      <td className="small">{formatDate(doc.published_at)}</td>
                      <td>{humanize(doc.doc_type)}</td>
                      <td>{doc.title ?? "-"}</td>
                      <td className="small">
                        {formatDate(doc.period_end)} {doc.period_type ?? ""}
                      </td>
                      <td className="num">{doc.pages ?? "-"}</td>
                      <td className="num">{formatBytes(doc.size_bytes)}</td>
                      <td>
                        <Badge value={doc.parse_status} />
                        {doc.parser && <div className="small muted">{doc.parser}</div>}
                      </td>
                      <td>
                        <ExternalLink href={doc.source_url}>{doc.source} ↗</ExternalLink>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <Pager page={page} pageSize={50} total={d.total} onPage={setPage} />
            </>
          )
        }
      </Loader>
    </Card>
  );
}

// ---------------------------------------------------------------- timeline

export function TimelineTab({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["timeline", isin], queryFn: () => apiGet<TimelineItem[]>(`/companies/${isin}/timeline`) });
  return (
    <Card title="Timeline (announcements and expected events)">
      <Loader query={q}>
        {(items) =>
          items.length === 0 ? (
            <p className="empty">No announcements or expected events yet.</p>
          ) : (
            <ul className="timeline">
              {items.map((i, k) => (
                <li key={k}>
                  <span className="small">{i.kind === "expected_event" ? formatDate(i.at.slice(0, 10)) : formatDateTime(i.at)}</span>
                  <span>
                    {i.kind === "expected_event" ? <Badge value={i.status} label={`expected event: ${i.status}`} /> : <Badge value="info" label={humanize(i.type)} />}
                  </span>
                  <span>
                    {i.url ? <ExternalLink href={i.url}>{i.title}</ExternalLink> : i.title}
                  </span>
                </li>
              ))}
            </ul>
          )
        }
      </Loader>
    </Card>
  );
}

// ---------------------------------------------------------------- reports

export function ReportsTab({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["creports", isin], queryFn: () => apiGet<ReportOut[]>(`/companies/${isin}/reports`) });
  return (
    <Card title="Reports">
      <Loader query={q}>{(items) => <ReportTable items={items} />}</Loader>
    </Card>
  );
}
