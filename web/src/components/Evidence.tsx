import { humanize } from "../lib/format";

/** Flag evidence as "Key: value" pairs (the "demo" marker is hidden). */
export function EvidenceText({ evidence }: { evidence: Record<string, unknown> }) {
  const entries = Object.entries(evidence).filter(([k]) => k !== "demo");
  if (entries.length === 0) return <span className="muted">-</span>;
  return (
    <span className="small">
      {entries.map(([k, v]) => `${humanize(k)}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ")}
    </span>
  );
}
