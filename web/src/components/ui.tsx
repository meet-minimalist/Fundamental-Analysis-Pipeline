import type { ReactNode } from "react";
import { Link } from "react-router";
import type { UseQueryResult } from "@tanstack/react-query";
import type { CompanyBrief } from "../lib/api";

export function Card({ title, children, actions }: { title?: ReactNode; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-head">
          {title && <h3>{title}</h3>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

const BADGE: Record<string, string> = {
  exclude: "red",
  warning: "amber",
  info: "blue",
  down: "red",
  degraded: "amber",
  up: "green",
  unknown: "grey",
  met: "green",
  partly_met: "amber",
  missed: "red",
  dropped: "red",
  pending: "grey",
  unverifiable: "grey",
  parsed: "green",
  failed: "red",
  ocr_needed: "amber",
  skipped: "grey",
  overdue: "red",
  expected: "grey",
  announced: "blue",
  received: "green",
  processed: "green",
  open: "amber",
  closed: "grey",
  confirmed: "green",
  needs_review: "amber",
  rejected: "grey",
  todo: "blue",
  doing: "amber",
  succeeded: "green",
  downgraded: "red",
  upgraded: "green",
  A: "grey",
  B: "blue",
  C: "green",
};

export function Badge({ value, label }: { value: string | null | undefined; label?: string }) {
  if (!value) return <span className="muted">-</span>;
  return <span className={`badge ${BADGE[value] ?? "grey"}`}>{label ?? value.replace(/_/g, " ")}</span>;
}

export function CompanyLink({ company, tab }: { company: CompanyBrief | null | undefined; tab?: string }) {
  if (!company) return <span className="muted">-</span>;
  return (
    <Link to={`/company/${company.isin}${tab ? `/${tab}` : ""}`} title={company.isin}>
      {company.name}
    </Link>
  );
}

export function ExternalLink({ href, children }: { href: string | null | undefined; children?: ReactNode }) {
  if (!href) return <span className="muted">-</span>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children ?? "source ↗"}
    </a>
  );
}

/** Shows loading / error states; renders children only with data. */
export function Loader<T>({ query, children }: { query: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  if (query.isPending) return <p className="muted">Loading…</p>;
  if (query.isError) return <p className="error">Could not load data: {(query.error as Error).message}</p>;
  return <>{children(query.data)}</>;
}

export function Stat({ label, value, tone }: { label: string; value: ReactNode; tone?: string }) {
  return (
    <div className={`stat ${tone ?? ""}`}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="pager">
      <button disabled={page <= 1} onClick={() => onPage(page - 1)}>
        ‹ Previous
      </button>
      <span>
        Page {page} of {pages} · {total} rows
      </span>
      <button disabled={page >= pages} onClick={() => onPage(page + 1)}>
        Next ›
      </button>
    </div>
  );
}
