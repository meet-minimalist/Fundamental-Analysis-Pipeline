import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type OnChangeFn,
  type SortingState,
} from "@tanstack/react-table";
import { useState } from "react";

interface Props<T> {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  empty?: string;
  /** Server-side sorting: pass the state and the change handler. */
  sorting?: SortingState;
  onSortingChange?: OnChangeFn<SortingState>;
  rowClassName?: (row: T) => string | undefined;
}

/** TanStack Table with simple styling. Sorts in the browser unless `onSortingChange` is given. */
export function DataTable<T>({ data, columns, empty = "No data yet.", sorting, onSortingChange, rowClassName }: Props<T>) {
  const [localSorting, setLocalSorting] = useState<SortingState>([]);
  const manual = onSortingChange !== undefined;
  const table = useReactTable({
    data,
    columns,
    state: { sorting: manual ? (sorting ?? []) : localSorting },
    onSortingChange: manual ? onSortingChange : setLocalSorting,
    manualSorting: manual,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: manual ? undefined : getSortedRowModel(),
    sortDescFirst: true,
  });
  if (data.length === 0) return <p className="empty">{empty}</p>;
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id}>
              {hg.headers.map((h) => {
                const sorted = h.column.getIsSorted();
                const canSort = h.column.getCanSort();
                return (
                  <th
                    key={h.id}
                    onClick={canSort ? h.column.getToggleSortingHandler() : undefined}
                    className={canSort ? "sortable" : undefined}
                    style={{ textAlign: (h.column.columnDef.meta as { align?: string } | undefined)?.align as "right" | undefined }}
                  >
                    {flexRender(h.column.columnDef.header, h.getContext())}
                    {sorted === "asc" ? " ▲" : sorted === "desc" ? " ▼" : ""}
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr key={row.id} className={rowClassName?.(row.original)}>
              {row.getVisibleCells().map((cell) => (
                <td
                  key={cell.id}
                  style={{ textAlign: (cell.column.columnDef.meta as { align?: string } | undefined)?.align as "right" | undefined }}
                >
                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

