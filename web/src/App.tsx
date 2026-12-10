import { useState } from "react";
import { NavLink, Route, Routes, useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { apiGet, type ScreenResult } from "./lib/api";
import { HomePage } from "./pages/HomePage";
import { ScreenerPage } from "./pages/ScreenerPage";
import { CompanyPage } from "./pages/company/CompanyPage";
import { CalendarPage } from "./pages/CalendarPage";
import { FilingsPage } from "./pages/FilingsPage";
import { FlagsPage } from "./pages/FlagsPage";
import { ReportsPage, ReportViewPage } from "./pages/ReportsPage";
import { PipelinePage } from "./pages/PipelinePage";
import { SettingsPage } from "./pages/SettingsPage";

const NAV = [
  ["/", "Home"],
  ["/screener", "Screener"],
  ["/calendar", "Calendar"],
  ["/filings", "Filings"],
  ["/flags", "Red flags"],
  ["/reports", "Reports"],
  ["/pipeline", "Pipeline"],
  ["/settings", "Settings"],
] as const;

function Search() {
  const [text, setText] = useState("");
  const navigate = useNavigate();
  const q = text.trim();
  const results = useQuery({
    queryKey: ["search", q],
    queryFn: () => apiGet<ScreenResult>("/companies", { q, page_size: 8, sort: "name", order: "asc" }),
    enabled: q.length >= 2,
  });
  const go = (isin: string) => {
    setText("");
    navigate(`/company/${isin}`);
  };
  return (
    <div className="search">
      <input
        placeholder="Search company, symbol or ISIN"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && results.data?.items[0]) go(results.data.items[0].isin);
          if (e.key === "Escape") setText("");
        }}
      />
      {q.length >= 2 && results.data && (
        <ul className="search-results">
          {results.data.items.length === 0 && <li className="muted">No match</li>}
          {results.data.items.map((c) => (
            <li key={c.isin} onMouseDown={() => go(c.isin)}>
              <b>{c.name}</b> <span className="muted">{c.primary_symbol ?? ""} · {c.isin}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function NotFound() {
  return (
    <div className="card">
      <h2>Page not found</h2>
      <p>Use the menu to open a page.</p>
    </div>
  );
}

export function App() {
  return (
    <div className="layout">
      <header className="topbar">
        <NavLink to="/" className="brand">
          StockIntel
        </NavLink>
        <nav>
          {NAV.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === "/"}>
              {label}
            </NavLink>
          ))}
        </nav>
        <Search />
      </header>
      <main>
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/screener" element={<ScreenerPage />} />
          <Route path="/company/:isin/:tab?" element={<CompanyPage />} />
          <Route path="/calendar" element={<CalendarPage />} />
          <Route path="/filings" element={<FilingsPage />} />
          <Route path="/flags" element={<FlagsPage />} />
          <Route path="/reports" element={<ReportsPage />} />
          <Route path="/reports/:id" element={<ReportViewPage />} />
          <Route path="/pipeline" element={<PipelinePage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
      <footer className="footer">Personal research tool. Not investment advice.</footer>
    </div>
  );
}
