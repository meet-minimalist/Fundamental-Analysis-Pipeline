import { useMutation, useQueryClient } from "@tanstack/react-query";
import { setWatchlist } from "../lib/api";

export function WatchButton({ isin, value }: { isin: string; value: boolean }) {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: (next: boolean) => setWatchlist(isin, next),
    onSuccess: () => qc.invalidateQueries(),
  });
  const on = m.isPending ? !value : value;
  return (
    <button
      className={`watch ${on ? "on" : ""}`}
      title={on ? "Remove from watchlist" : "Add to watchlist"}
      disabled={m.isPending}
      onClick={() => m.mutate(!value)}
    >
      {on ? "★" : "☆"}
    </button>
  );
}
