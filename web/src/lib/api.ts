// Typed client for the FastAPI backend (/api). Types follow src/stockintel/api/schemas.py.

export interface CompanyBrief {
  isin: string;
  name: string;
  primary_symbol: string | null;
  primary_exchange: string | null;
  industry_sector: string | null;
  industry: string | null;
  industry_basic: string | null;
  size_category: string | null;
  tier: string;
  is_watchlist: boolean;
  in_pilot: boolean;
}

export interface Listing {
  exchange: string;
  symbol: string;
  series_or_group: string | null;
  status: string;
  listed_on: string | null;
}

export interface CompanyDetail extends CompanyBrief {
  cin: string | null;
  country: string;
  status: string;
  industry_macro: string | null;
  accounting_template: string;
  face_value: number | null;
  shares_outstanding: number | null;
  fy_end_month: number;
  listings: Listing[];
}

export interface FlagCounts {
  exclude: number;
  warning: number;
  info: number;
  total: number;
}

export interface ScreenRow extends CompanyBrief {
  total_score: number | null;
  score_as_of: string | null;
  scores: Record<string, number | null>;
  price: number | null;
  price_date: string | null;
  change_pct: number | null;
  market_cap: number | null;
  flags: FlagCounts;
  metrics: Record<string, number | null>;
  is_self: boolean;
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface ScreenResult extends Page<ScreenRow> {
  sort: string;
  order: string;
}

export interface PillarScore {
  pillar: string;
  value: number | null;
  as_of: string;
  weight: number | null;
  components: Record<string, unknown>;
}

export interface MetricPoint {
  metric: string;
  value: number | null;
  period_end: string;
  period_type: string;
  basis: string;
  peer_percentile: number | null;
}

export interface ReportOut {
  id: number;
  kind: string;
  as_of: string;
  score_total: number | null;
  summary: string | null;
  has_md: boolean;
  has_pdf: boolean;
  created_at: string | null;
  company: CompanyBrief | null;
}

export interface ReportDetail extends ReportOut {
  markdown: string | null;
  html: string | null;
}

export interface CompanyOverview {
  company: CompanyDetail;
  price: { exchange: string; trade_date: string; close: number | null; prev_close: number | null; change_pct: number | null } | null;
  high_52w: number | null;
  low_52w: number | null;
  market_cap: number | null;
  total_score: number | null;
  score_as_of: string | null;
  pillars: PillarScore[];
  flags: FlagCounts;
  key_metrics: MetricPoint[];
  latest_report: ReportOut | null;
  counts: Record<string, number>;
}

export interface PriceSeries {
  exchange: string | null;
  points: { trade_date: string; close: number | null; volume: number | null }[];
}

export interface FinancialTable {
  basis: string | null;
  statement: string | null;
  period_type: string | null;
  unit: string | null;
  periods: string[];
  rows: { line_item: string; dimension: string; values: (number | null)[] }[];
  available: { basis: string; statement: string; period_type: string; periods: number }[];
}

export interface MetricSeriesResult {
  available: string[];
  series: {
    metric: string;
    basis: string;
    period_type: string;
    points: { period_end: string; value: number | null; peer_percentile: number | null }[];
  }[];
}

export interface Ownership {
  shareholding: { period_end: string; category: string; pct: number | null; pledged_pct: number | null; holders: number | null }[];
  pledges: {
    as_of: string;
    promoter_holding_pct: number | null;
    pledged_pct_of_promoter: number | null;
    pledged_pct_of_total: number | null;
    source: string | null;
  }[];
  insider_trades: {
    id: number;
    person_name: string | null;
    person_category: string | null;
    txn_type: string;
    shares: number | null;
    value: number | null;
    disclosed_on: string | null;
    mode: string | null;
  }[];
  deals: {
    id: number;
    deal_date: string;
    exchange: string;
    deal_type: string;
    client_name: string | null;
    side: string | null;
    quantity: number | null;
    price: number | null;
  }[];
}

export interface PeersOut {
  group_field: string | null;
  group_value: string | null;
  metrics: string[];
  items: ScreenRow[];
}

export interface DocRef {
  id: number;
  title: string | null;
  doc_type: string;
  source_url: string | null;
  published_at: string | null;
}

export interface Guidance {
  id: number;
  made_on: string | null;
  speaker: string | null;
  metric: string;
  target_text: string;
  due_period_end: string | null;
  quote: string;
  page: number | null;
  status: string;
  resolved_on: string | null;
  resolution: Record<string, unknown>;
  document: DocRef | null;
  resolution_document: DocRef | null;
}

export interface ExtractedFact {
  id: number;
  module: string;
  key: string;
  value: Record<string, unknown>;
  period_end: string | null;
  quote: string | null;
  page: number | null;
  confidence: number | null;
  validated: boolean;
  validation_note: string | null;
  model: string;
  document: DocRef | null;
}

export interface ManagementOut {
  guidance: Guidance[];
  status_counts: Record<string, number>;
  hit_rate: number | null;
  tone: ExtractedFact[];
}

export interface RegulatoryAction {
  id: number;
  regulator: string;
  action_type: string;
  title: string;
  order_date: string | null;
  amount: number | null;
  url: string | null;
  match_confidence: number | null;
  match_status: string;
}

export interface PersonRole {
  role_id: number;
  person_id: number;
  name: string;
  din: string | null;
  role: string;
  category: string | null;
  start_date: string | null;
  end_date: string | null;
  end_reason: string | null;
  current: boolean;
  profile: Record<string, unknown>;
  other_roles: { isin: string; name: string; role: string; current: boolean }[];
  regulatory_actions: RegulatoryAction[];
}

export interface FlagOut {
  id: number;
  rule_id: string;
  severity: string;
  title: string;
  evidence: Record<string, unknown>;
  first_seen: string;
  last_seen: string;
  status: string;
  company: CompanyBrief | null;
}

export interface FlagList extends Page<FlagOut> {
  by_severity: Record<string, number>;
  by_rule: Record<string, number>;
}

export interface Rating {
  id: number;
  agency: string;
  instrument: string | null;
  amount_cr: number | null;
  rating: string | null;
  outlook: string | null;
  watch: string | null;
  action: string;
  action_date: string;
  issuer_not_cooperating: boolean;
  rationale_url: string | null;
}

export interface RegulatoryOut {
  actions: RegulatoryAction[];
  surveillance: { id: number; exchange: string; measure: string; stage: string | null; start_date: string | null; end_date: string | null; as_of: string }[];
}

export interface DocumentOut {
  id: number;
  doc_type: string;
  source: string;
  source_url: string | null;
  title: string | null;
  published_at: string | null;
  period_end: string | null;
  period_type: string | null;
  size_bytes: number | null;
  pages: number | null;
  parse_status: string;
  parser: string | null;
  is_scanned: boolean | null;
}

export interface DocumentPage extends Page<DocumentOut> {
  doc_types: Record<string, number>;
}

export interface TimelineItem {
  kind: string;
  at: string;
  title: string;
  type: string | null;
  status: string | null;
  url: string | null;
  document_id: number | null;
}

export interface CalendarItem {
  id: number;
  company: CompanyBrief;
  event_type: string;
  period_end: string;
  due_date: string | null;
  scheduled_date: string | null;
  received_at: string | null;
  status: string;
  notes: string | null;
  effective_date: string | null;
  document_id: number | null;
}

export interface FilingOut {
  id: number;
  company: CompanyBrief | null;
  exchange: string;
  symbol: string | null;
  category: string | null;
  subcategory: string | null;
  subject: string | null;
  announced_at: string;
  attachment_url: string | null;
  classified_type: string | null;
  document_id: number | null;
  parse_status: string | null;
  processed: boolean;
}

export interface FilingList extends Page<FilingOut> {
  types: Record<string, number>;
}

export interface HomeOut {
  alerts: FlagOut[];
  top_ideas: ScreenRow[];
  due_this_week: CalendarItem[];
  overdue: CalendarItem[];
  stats: { companies: number; pilot: number; watchlist: number; reports: number; open_flags: FlagCounts };
  min_total_score: number | null;
}

export interface PipelineOut {
  sources: {
    source: string;
    status: string;
    last_success: string | null;
    last_failure: string | null;
    last_error: string | null;
    consecutive_failures: number;
  }[];
  queue_table_present: boolean;
  jobs: { queue: string; status: string; count: number }[];
  recent_failed: { id: number; task_name: string; queue: string; attempts: number | null; scheduled_at: string | null }[];
  llm_backlog: number;
  disk: { data_root: string; free_gb: number | null; min_free_gb: number; ok: boolean | null };
  documents_by_status: Record<string, number>;
  table_counts: Record<string, number>;
}

export interface SettingsOut {
  pillars: { name: string; weight: number | null; components: { name: string; direction: string | null; weight: number | null }[] }[];
  min_peers: number | null;
  shortlist: Record<string, unknown>;
  redflag_rules: { id: string; severity: string; title: string | null; params: Record<string, unknown> }[];
  universe: Record<string, unknown>;
  storage: Record<string, unknown>;
  watchlist: CompanyBrief[];
}

export interface MetaOut {
  industries: { level: string; value: string; count: number }[];
  size_categories: string[];
  tiers: string[];
  pillars: string[];
  metrics: string[];
  severities: string[];
  doc_types: string[];
  event_types: string[];
  event_statuses: string[];
  classified_types: string[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

type ParamValue = string | number | boolean | null | undefined | (string | number)[];

export function buildQuery(params: Record<string, ParamValue>): string {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    if (Array.isArray(value)) value.forEach((v) => sp.append(key, String(v)));
    else sp.append(key, String(value));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export async function apiGet<T>(path: string, params: Record<string, ParamValue> = {}): Promise<T> {
  const res = await fetch(`/api${path}${buildQuery(params)}`, { headers: { Accept: "application/json" } });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* keep status text */
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export async function setWatchlist(isin: string, watchlist: boolean): Promise<{ isin: string; is_watchlist: boolean }> {
  const res = await fetch(`/api/companies/${encodeURIComponent(isin)}/watchlist`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ watchlist }),
  });
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return res.json();
}

export const reportFileUrl = (id: number, fmt: "md" | "pdf") => `/api/reports/${id}/file/${fmt}`;
