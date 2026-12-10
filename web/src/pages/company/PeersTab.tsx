import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { apiGet, type PeersOut, type ScreenRow } from "../../lib/api";
import { formatMetric, formatPrice, formatRupees, formatScore, humanize } from "../../lib/format";
import { DataTable } from "../../components/DataTable";
import { right } from "../../lib/table";
import { Card, CompanyLink, Loader } from "../../components/ui";

export function PeersTab({ isin }: { isin: string }) {
  const q = useQuery({ queryKey: ["peers", isin], queryFn: () => apiGet<PeersOut>(`/companies/${isin}/peers`) });
  const metrics = useMemo(() => q.data?.metrics ?? [], [q.data]);
  const columns = useMemo<ColumnDef<ScreenRow, unknown>[]>(
    () => [
      {
        id: "name",
        header: "Company",
        accessorFn: (r) => r.name,
        cell: ({ row }) => <CompanyLink company={row.original} tab="peers" />,
      },
      { id: "price", header: "Price", meta: right, accessorFn: (r) => r.price, cell: ({ row }) => formatPrice(row.original.price) },
      {
        id: "market_cap",
        header: "Market cap",
        meta: right,
        accessorFn: (r) => r.market_cap,
        cell: ({ row }) => formatRupees(row.original.market_cap),
      },
      {
        id: "total",
        header: "Score",
        meta: right,
        accessorFn: (r) => r.total_score,
        cell: ({ row }) => <b>{formatScore(row.original.total_score)}</b>,
      },
      ...metrics
        .filter((m) => m !== "market_cap")
        .map(
          (m): ColumnDef<ScreenRow, unknown> => ({
            id: m,
            header: humanize(m),
            meta: right,
            accessorFn: (r) => r.metrics[m],
            cell: ({ row }) => formatMetric(m, row.original.metrics[m]),
          }),
        ),
    ],
    [metrics],
  );
  return (
    <Loader query={q}>
      {(d) => (
        <Card
          title={
            d.group_field
              ? `Peers in ${humanize(d.group_field)}: ${d.group_value} (${d.items.length})`
              : "No industry peers found (industry unknown or no other company in it)"
          }
        >
          <DataTable data={d.items} columns={columns} rowClassName={(r) => (r.is_self ? "self" : undefined)} />
          <p className="small muted">Click a column header to sort. Latest values; percent metrics in %.</p>
        </Card>
      )}
    </Loader>
  );
}
