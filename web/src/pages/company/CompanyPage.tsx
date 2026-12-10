import { NavLink, useParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { ApiError, apiGet, type CompanyOverview } from "../../lib/api";
import { formatPct, formatPrice, formatRupees, formatScore } from "../../lib/format";
import { Badge, Card, Loader } from "../../components/ui";
import { WatchButton } from "../../components/WatchButton";
import { OverviewTab } from "./OverviewTab";
import { FinancialsTab } from "./FinancialsTab";
import { PeersTab } from "./PeersTab";
import { ManagementTab } from "./ManagementTab";
import { DocumentsTab, FlagsTab, PeopleTab, ReportsTab, TimelineTab } from "./OtherTabs";

const TABS: [string, string, string | null][] = [
  ["overview", "Overview", null],
  ["financials", "Financials", "financial_facts"],
  ["peers", "Peers", null],
  ["management", "Management", "guidance"],
  ["people", "People", "people"],
  ["flags", "Flags & Ratings", "flags"],
  ["documents", "Documents", "documents"],
  ["timeline", "Timeline", "announcements"],
  ["reports", "Reports", "reports"],
];

export function CompanyPage() {
  const { isin = "", tab = "overview" } = useParams();
  const q = useQuery({ queryKey: ["company", isin], queryFn: () => apiGet<CompanyOverview>(`/companies/${isin}`) });

  if (q.isError && q.error instanceof ApiError && q.error.status === 404) {
    return (
      <Card>
        <h2>Company {isin} not found</h2>
        <p>Search for the company with the box at the top.</p>
      </Card>
    );
  }

  return (
    <Loader query={q}>
      {(d) => {
        const c = d.company;
        return (
          <>
            <div className="company-head">
              <div>
                <h1>
                  <WatchButton isin={c.isin} value={c.is_watchlist} /> {c.name}
                </h1>
                <div className="row small">
                  <span>{c.isin}</span>
                  {c.listings.map((l) => (
                    <span key={`${l.exchange}:${l.symbol}`} className="muted">
                      {l.exchange}: {l.symbol}
                    </span>
                  ))}
                  <span className="muted">{c.industry_basic ?? c.industry ?? c.industry_sector ?? "industry unknown"}</span>
                  {c.size_category && <Badge value="grey" label={`${c.size_category} cap`} />}
                  <Badge value={c.tier} label={`Tier ${c.tier}`} />
                  {c.in_pilot && <Badge value="info" label="pilot" />}
                  {d.flags.exclude > 0 && <Badge value="exclude" label={`${d.flags.exclude} exclusion flag(s)`} />}
                  {d.flags.warning > 0 && <Badge value="warning" label={`${d.flags.warning} warning(s)`} />}
                </div>
              </div>
              <div className="price">
                {formatPrice(d.price?.close)}{" "}
                <span className={(d.price?.change_pct ?? 0) >= 0 ? "pos small" : "neg small"}>{formatPct(d.price?.change_pct, 2, true)}</span>
                <div className="small muted">
                  Mcap {formatRupees(d.market_cap)} · Score <b>{formatScore(d.total_score)}</b>
                </div>
              </div>
            </div>
            <nav className="tabs">
              {TABS.map(([key, label, countKey]) => (
                <NavLink key={key} to={`/company/${c.isin}/${key}`} className={() => (tab === key ? "active" : "")}>
                  {label}
                  {countKey && d.counts[countKey] !== undefined && <span className="count">{d.counts[countKey]}</span>}
                </NavLink>
              ))}
            </nav>
            {tab === "overview" && <OverviewTab data={d} />}
            {tab === "financials" && <FinancialsTab isin={c.isin} />}
            {tab === "peers" && <PeersTab isin={c.isin} />}
            {tab === "management" && <ManagementTab isin={c.isin} />}
            {tab === "people" && <PeopleTab isin={c.isin} />}
            {tab === "flags" && <FlagsTab isin={c.isin} />}
            {tab === "documents" && <DocumentsTab isin={c.isin} />}
            {tab === "timeline" && <TimelineTab isin={c.isin} />}
            {tab === "reports" && <ReportsTab isin={c.isin} />}
            {!TABS.some(([key]) => key === tab) && <p className="empty">Unknown tab.</p>}
          </>
        );
      }}
    </Loader>
  );
}
