// Number and date formatting with Indian conventions (lakh = 1e5, crore = 1e7).

export const LAKH = 1e5;
export const CRORE = 1e7;

const inGroup = (digits: number) =>
  new Intl.NumberFormat("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });

/** 12345678.9 -> "1,23,45,678.90" (Indian digit grouping). */
export function formatIndian(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "-";
  return inGroup(digits).format(value);
}

/** Rupees with a compact unit: "₹1,234.5 Cr", "₹12.3 L", "₹950". */
export function formatRupees(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "-";
  const abs = Math.abs(value);
  if (abs >= CRORE) return `₹${inGroup(digits).format(value / CRORE)} Cr`;
  if (abs >= LAKH) return `₹${inGroup(digits).format(value / LAKH)} L`;
  return `₹${inGroup(0).format(value)}`;
}

/** Rupees expressed in crore, without the unit (for tables with a "₹ Cr" header). */
export function toCrore(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "-";
  return inGroup(digits).format(value / CRORE);
}

export function formatPrice(value: number | null | undefined): string {
  return value === null || value === undefined ? "-" : `₹${formatIndian(value, 2)}`;
}

export function formatPct(value: number | null | undefined, digits = 1, signed = false): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "-";
  const s = value.toFixed(digits);
  return `${signed && value > 0 ? "+" : ""}${s}%`;
}

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "-";
  const abs = Math.abs(value);
  if (abs >= CRORE) return formatRupees(value).replace("₹", "");
  return inGroup(abs >= 100 ? 0 : digits).format(value);
}

export function formatScore(value: number | null | undefined): string {
  return value === null || value === undefined ? "-" : value.toFixed(1);
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "-";
  const d = new Date(value.length === 10 ? `${value}T00:00:00` : value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "-";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Kolkata",
  });
}

export function formatBytes(value: number | null | undefined): string {
  if (!value) return "-";
  if (value >= 1e6) return `${(value / 1e6).toFixed(1)} MB`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(0)} KB`;
  return `${value} B`;
}

/** "revenue_from_operations" -> "Revenue from operations". */
export function humanize(key: string | null | undefined): string {
  if (!key) return "-";
  const s = key.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Metrics shown as percent values. */
export function isPercentMetric(name: string): boolean {
  return /margin|roe|roce|yoy|cagr|yield|pct|holding|growth/.test(name);
}

export function formatMetric(name: string, value: number | null | undefined): string {
  if (value === null || value === undefined) return "-";
  if (name === "market_cap") return formatRupees(value);
  if (isPercentMetric(name)) return formatPct(value, 1);
  return formatNumber(value, 2);
}

export function todayIso(offsetDays = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
