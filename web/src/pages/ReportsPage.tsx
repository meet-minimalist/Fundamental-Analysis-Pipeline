import { useState } from "react";
import { Link, useParams } from "react-router";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { apiGet, reportFileUrl, type Page, type ReportDetail, type ReportOut } from "../lib/api";
import { formatDate, formatScore, humanize } from "../lib/format";
import { Card, CompanyLink, Loader, Pager } from "../components/ui";

const PAGE_SIZE = 50;

export function ReportFileLinks({ report }: { report: ReportOut }) {
  return (
    <span className="row">
      <Link to={`/reports/${report.id}`}>View</Link>
      {report.has_md ? (
        <a href={reportFileUrl(report.id, "md")} target="_blank" rel="noopener noreferrer">
          Markdown
        </a>
      ) : (
        <span className="muted small">no Markdown</span>
      )}
      {report.has_pdf ? (
        <a href={reportFileUrl(report.id, "pdf")} target="_blank" rel="noopener noreferrer">
          PDF
        </a>
      ) : (
        <span className="muted small">no PDF</span>
      )}
    </span>
  );
}

export function ReportTable({ items }: { items: ReportOut[] }) {
  if (items.length === 0) return <p className="empty">No reports yet.</p>;
  return (
    <table className="data">
      <thead>
        <tr>
          <th>As of</th>
          <th>Kind</th>
          <th>Company</th>
          <th className="num">Score</th>
          <th>Summary</th>
          <th>Files</th>
        </tr>
      </thead>
      <tbody>
        {items.map((r) => (
          <tr key={r.id}>
            <td>{formatDate(r.as_of)}</td>
            <td>{humanize(r.kind)}</td>
            <td>{r.company ? <CompanyLink company={r.company} tab="reports" /> : <span className="muted">-</span>}</td>
            <td className="num">{formatScore(r.score_total)}</td>
            <td className="small">{r.summary ?? "-"}</td>
            <td>
              <ReportFileLinks report={r} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ReportsPage() {
  const [kind, setKind] = useState("");
  const [text, setText] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["reports", kind, text, page],
    queryFn: () => apiGet<Page<ReportOut>>("/reports", { kind, q: text, page, page_size: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
  return (
    <>
      <h1>Reports library</h1>
      <Card>
        <div className="filters">
          <label>
            Kind
            <select
              value={kind}
              onChange={(e) => {
                setKind(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All</option>
              <option value="company">Company report</option>
              <option value="weekly_digest">Weekly digest</option>
              <option value="alerts">Alerts</option>
            </select>
          </label>
          <label>
            Search
            <input
              value={text}
              placeholder="company, ISIN or summary"
              onChange={(e) => {
                setText(e.target.value);
                setPage(1);
              }}
            />
          </label>
        </div>
      </Card>
      <Card>
        <Loader query={q}>
          {(d) => (
            <>
              <ReportTable items={d.items} />
              {d.total > 0 && <Pager page={page} pageSize={PAGE_SIZE} total={d.total} onPage={setPage} />}
            </>
          )}
        </Loader>
      </Card>
    </>
  );
}

export function ReportViewPage() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["report", id], queryFn: () => apiGet<ReportDetail>(`/reports/${id}`) });
  return (
    <Loader query={q}>
      {(r) => (
        <>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div>
              <Link to="/reports">‹ Reports library</Link>
              <h1>
                {r.company ? r.company.name : humanize(r.kind)} · {formatDate(r.as_of)}
              </h1>
            </div>
            <ReportFileLinks report={r} />
          </div>
          <Card>
            {r.html ? (
              // The API renders Markdown with raw HTML disabled, so this HTML is safe to insert.
              <div className="markdown" dangerouslySetInnerHTML={{ __html: r.html }} />
            ) : (
              <p className="empty">The Markdown file of this report is missing.</p>
            )}
          </Card>
        </>
      )}
    </Loader>
  );
}
