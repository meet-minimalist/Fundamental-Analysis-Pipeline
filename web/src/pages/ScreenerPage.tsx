import { useMemo } from "react";
import { useSearchParams } from "react-router";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { ColumnDef, SortingState, Updater } from "@tanstack/react-table";
import { apiGet, type MetaOut, type ScreenResult, type ScreenRow } from "../lib/api";
import { formatMetric, formatPct, formatPrice, formatRupees, formatScore, humanize } from "../lib/format";
import { DataTable } from "../components/DataTable";
import { right } from "../lib/table";
import { Badge, Card, CompanyLink, Loader, Pager } from "../components/ui";
import { WatchButton } from "../components/WatchButton";

const PAGE_SIZE = 50;
const LEVELS = ["industry_macro", "industry_sector", "industry", "industry_basic"];

interface RangeSpec {
  name: string;
  min: string;
  max: string;
}

const parseRange = (s: string): RangeSpec => {
  const [name = "", min = "", max = ""] = s.split(":");
  return { name, min, max };
};
const encodeRange = (r: RangeSpec) => `${r.name}:${r.min}:${r.max}`;

function RangeEditor(props: { label: string; names: string[]; values: RangeSpec[]; onChange: (v: RangeSpec[]) => void }) {
  const { label, names, values, onChange } = props;
  const update = (i: number, patch: Partial<RangeSpec>) => onChange(values.map((v, k) => (k === i ? { ...v, ...patch } : v)));
  return (
    <div>
      <div className="row">
        <b>{label}</b>
        <button disabled={names.length === 0} onClick={() => onChange([...values, { name: names[0], min: "", max: "" }])}>
          + Add
        </button>
        {names.length === 0 && <span className="muted small">none in the database yet</span>}
      </div>
      {values.map((v, i) => (
        <div className="range-row" key={i}>
          <select value={v.name} onChange={(e) => update(i, { name: e.target.value })}>
            {names.map((n) => (
              <option key={n} value={n}>
                {humanize(n)}
              </option>
            ))}
          </select>
          <input type="number" placeholder="min" value={v.min} onChange={(e) => update(i, { min: e.target.value })} />
          <input type="number" placeholder="max" value={v.max} onChange={(e) => update(i, { max: e.target.value })} />
          <button onClick={() => onChange(values.filter((_, k) => k !== i))}>✕</button>
        </div>
      ))}
    </div>
  );
}

function FlagCell({ row }: { row: ScreenRow }) {
  const f = row.flags;
  if (!f.total) return <span className="muted">-</span>;
  return (
    <span className="row">
      {f.exclude > 0 && <Badge value="exclude" label={`${f.exclude} excl.`} />}
      {f.warning > 0 && <Badge value="warning" label={`${f.warning} warn.`} />}
      {f.info > 0 && <Badge value="info" label={`${f.info} info`} />}
    </span>
  );
}

export function ScreenerPage() {
  const [sp, setSp] = useSearchParams();
  const meta = useQuery({ queryKey: ["meta"], queryFn: () => apiGet<MetaOut>("/meta") });

  const get = (k: string) => sp.get(k) ?? "";
  const page = Number(sp.get("page") ?? "1") || 1;
  const sort = get("sort") || "total_score";
  const order = get("order") === "asc" ? "asc" : "desc";
  const pillarRanges = sp.getAll("pillar").map(parseRange);
  const metricRanges = sp.getAll("metric").map(parseRange);
  const cols = sp.getAll("cols");
  const spKey = sp.toString();

  const update = (fn: (next: URLSearchParams) => void, resetPage = true) => {
    const next = new URLSearchParams(sp);
    fn(next);
    if (resetPage) next.delete("page");
    setSp(next, { replace: true });
  };
  const setParam = (k: string, v: string | string[] | null, resetPage = true) =>
    update((next) => {
      next.delete(k);
      if (Array.isArray(v)) v.forEach((x) => next.append(k, x));
      else if (v) next.set(k, v);
    }, resetPage);

  const params = useMemo(() => {
    const src = new URLSearchParams(spKey);
    const p: Record<string, string | string[]> = {};
    for (const key of new Set(src.keys())) {
      let vals = src.getAll(key).filter((x) => x !== "");
      if (key === "pillar" || key === "metric") {
        vals = vals.filter((x) => {
          const r = parseRange(x);
          return r.min !== "" || r.max !== "";
        });
      }
      p[key] = vals;
    }
    p.page_size = String(PAGE_SIZE);
    return p;
  }, [spKey]);

  const result = useQuery({
    queryKey: ["screener", params],
    queryFn: () => apiGet<ScreenResult>("/companies", params),
    placeholderData: keepPreviousData,
  });

  const pillars = useMemo(() => meta.data?.pillars ?? [], [meta.data]);
  const metricCols = useMemo(() => {
    const src = new URLSearchParams(spKey);
    const names = [...src.getAll("metric").map((x) => parseRange(x).name), ...src.getAll("cols")];
    return Array.from(new Set(names)).filter(Boolean);
  }, [spKey]);

  const columns = useMemo<ColumnDef<ScreenRow, unknown>[]>(
    () => [
      {
        id: "watchlist",
        header: "★",
        cell: ({ row }) => <WatchButton isin={row.original.isin} value={row.original.is_watchlist} />,
      },
      {
        id: "name",
        header: "Company",
        cell: ({ row }) => (
          <>
            <CompanyLink company={row.original} />
            <div className="small muted">
              {row.original.primary_symbol ?? ""} · {row.original.isin}
            </div>
          </>
        ),
      },
      {
        id: "industry",
        header: "Industry",
        cell: ({ row }) => row.original.industry_basic ?? row.original.industry ?? row.original.industry_sector ?? "-",
      },
      { id: "size", header: "Size", cell: ({ row }) => row.original.size_category ?? "-" },
      { id: "tier", header: "Tier", cell: ({ row }) => <Badge value={row.original.tier} /> },
      { id: "price", header: "Price", meta: right, cell: ({ row }) => formatPrice(row.original.price) },
      {
        id: "change_pct",
        header: "Day %",
        meta: right,
        cell: ({ row }) => (
          <span className={(row.original.change_pct ?? 0) >= 0 ? "pos" : "neg"}>{formatPct(row.original.change_pct, 1, true)}</span>
        ),
      },
      { id: "market_cap", header: "Market cap", meta: right, cell: ({ row }) => formatRupees(row.original.market_cap) },
      { id: "total_score", header: "Score", meta: right, cell: ({ row }) => <b>{formatScore(row.original.total_score)}</b> },
      ...pillars.map(
        (p): ColumnDef<ScreenRow, unknown> => ({
          id: `score:${p}`,
          header: humanize(p),
          meta: right,
          cell: ({ row }) => formatScore(row.original.scores[p]),
        }),
      ),
      ...metricCols.map(
        (m): ColumnDef<ScreenRow, unknown> => ({
          id: `metric:${m}`,
          header: humanize(m),
          meta: right,
          cell: ({ row }) => formatMetric(m, row.original.metrics[m]),
        }),
      ),
      { id: "flags", header: "Flags", cell: ({ row }) => <FlagCell row={row.original} /> },
    ],
    [pillars, metricCols],
  );

  const sorting: SortingState = [{ id: sort, desc: order === "desc" }];
  const onSortingChange = (updater: Updater<SortingState>) => {
    const next = typeof updater === "function" ? updater(sorting) : updater;
    const first = next[0];
    update((p) => {
      if (first) {
        p.set("sort", first.id);
        p.set("order", first.desc ? "desc" : "asc");
      } else {
        p.set("order", order === "desc" ? "asc" : "desc");
      }
    });
  };

  const industries = meta.data?.industries ?? [];
  const universe = get("watchlist") === "true" ? "watchlist" : get("pilot") === "true" ? "pilot" : "";
  const flagChoice = get("flag") ? `has:${get("flag")}` : get("no_flag") ? `no:${get("no_flag")}` : "";

  return (
    <>
      <h1>Screener</h1>
      <Card>
        <div className="filters">
          <label>
            Search
            <input value={get("q")} placeholder="name, symbol, ISIN" onChange={(e) => setParam("q", e.target.value)} />
          </label>
          <label>
            Industry
            <select value={get("industry")} onChange={(e) => setParam("industry", e.target.value)}>
              <option value="">All</option>
              {LEVELS.map((lv) => {
                const opts = industries.filter((i) => i.level === lv);
                if (opts.length === 0) return null;
                return (
                  <optgroup key={lv} label={humanize(lv)}>
                    {opts.map((i) => (
                      <option key={`${lv}:${i.value}`} value={i.value}>
                        {i.value} ({i.count})
                      </option>
                    ))}
                  </optgroup>
                );
              })}
            </select>
          </label>
          <label>
            Size
            <select value={get("size")} onChange={(e) => setParam("size", e.target.value)}>
              <option value="">All</option>
              {(meta.data?.size_categories ?? []).map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label>
            Tier
            <select value={get("tier")} onChange={(e) => setParam("tier", e.target.value)}>
              <option value="">All</option>
              {(meta.data?.tiers ?? []).map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label>
            Universe
            <select
              value={universe}
              onChange={(e) =>
                update((p) => {
                  p.delete("watchlist");
                  p.delete("pilot");
                  if (e.target.value) p.set(e.target.value, "true");
                })
              }
            >
              <option value="">All companies</option>
              <option value="pilot">Pilot only</option>
              <option value="watchlist">Watchlist only</option>
            </select>
          </label>
          <label>
            Total score
            <span className="row">
              <input type="number" placeholder="min" style={{ width: 80 }} value={get("score_min")} onChange={(e) => setParam("score_min", e.target.value)} />
              <input type="number" placeholder="max" style={{ width: 80 }} value={get("score_max")} onChange={(e) => setParam("score_max", e.target.value)} />
            </span>
          </label>
          <label>
            Open flags
            <select
              value={flagChoice}
              onChange={(e) =>
                update((p) => {
                  p.delete("flag");
                  p.delete("no_flag");
                  const [kind, sev] = e.target.value.split(":");
                  if (kind === "has") p.set("flag", sev);
                  if (kind === "no") p.set("no_flag", sev);
                })
              }
            >
              <option value="">Any</option>
              <option value="no:exclude">No exclusion flag</option>
              <option value="no:exclude,warning">No exclusion or warning flag</option>
              <option value="has:exclude">Has exclusion flag</option>
              <option value="has:warning">Has warning flag</option>
              <option value="has:info">Has info flag</option>
            </select>
          </label>
          <label>
            Extra metric column
            <select
              value=""
              onChange={(e) => e.target.value && setParam("cols", [...cols.filter((x) => x !== e.target.value), e.target.value], false)}
            >
              <option value="">Add column…</option>
              {(meta.data?.metrics ?? []).map((m) => (
                <option key={m} value={m}>
                  {humanize(m)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="grid grid-2" style={{ marginTop: 12 }}>
          <RangeEditor label="Pillar score ranges" names={pillars} values={pillarRanges} onChange={(v) => setParam("pillar", v.map(encodeRange))} />
          <RangeEditor
            label="Metric ranges (latest value)"
            names={meta.data?.metrics ?? []}
            values={metricRanges}
            onChange={(v) => setParam("metric", v.map(encodeRange))}
          />
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          {cols.length > 0 && (
            <span className="small muted">
              Extra columns: {cols.map(humanize).join(", ")} <button onClick={() => setParam("cols", null, false)}>clear</button>
            </span>
          )}
          <button onClick={() => setSp(new URLSearchParams(), { replace: true })}>Reset all filters</button>
        </div>
      </Card>
      <Card>
        <Loader query={result}>
          {(d) => (
            <>
              <DataTable
                data={d.items}
                columns={columns}
                sorting={sorting}
                onSortingChange={onSortingChange}
                empty="No company matches these filters."
              />
              <Pager page={page} pageSize={PAGE_SIZE} total={d.total} onPage={(p) => setParam("page", String(p), false)} />
            </>
          )}
        </Loader>
      </Card>
    </>
  );
}
