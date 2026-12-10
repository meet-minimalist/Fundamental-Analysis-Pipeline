import { useQuery } from "@tanstack/react-query";
import { apiGet, type PipelineOut } from "../lib/api";
import { formatDateTime, formatIndian, humanize } from "../lib/format";
import { Badge, Card, Loader, Stat } from "../components/ui";

const STATUSES = ["todo", "doing", "succeeded", "failed", "cancelled", "aborted"];

export function PipelinePage() {
  const q = useQuery({
    queryKey: ["pipeline"],
    queryFn: () => apiGet<PipelineOut>("/pipeline"),
    refetchInterval: 30_000,
  });
  return (
    <Loader query={q}>
      {(d) => {
        const queues = Array.from(new Set(d.jobs.map((j) => j.queue))).sort();
        const count = (queue: string, status: string) => d.jobs.find((j) => j.queue === queue && j.status === status)?.count ?? 0;
        const failed = d.jobs.filter((j) => j.status === "failed").reduce((a, j) => a + j.count, 0);
        const queued = d.jobs.filter((j) => j.status === "todo").reduce((a, j) => a + j.count, 0);
        const down = d.sources.filter((s) => s.status === "down").length;
        return (
          <>
            <h1>Pipeline health</h1>
            <div className="stats">
              <Stat label="Jobs waiting" value={queued} />
              <Stat label="Failed jobs" value={failed} tone={failed ? "red" : ""} />
              <Stat label="LLM backlog" value={d.llm_backlog} tone={d.llm_backlog > 50 ? "amber" : ""} />
              <Stat label="Sources down" value={down} tone={down ? "red" : ""} />
              <Stat
                label={`Free disk (guard ${d.disk.min_free_gb} GB)`}
                value={d.disk.free_gb === null ? "-" : `${d.disk.free_gb.toFixed(1)} GB`}
                tone={d.disk.ok === false ? "red" : ""}
              />
            </div>
            <div className="grid grid-2">
              <Card title="Sources">
                {d.sources.length === 0 ? (
                  <p className="empty">No source has reported yet.</p>
                ) : (
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Source</th>
                        <th>Status</th>
                        <th>Last success</th>
                        <th>Last failure</th>
                        <th>Error</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.sources.map((s) => (
                        <tr key={s.source}>
                          <td>{s.source}</td>
                          <td>
                            <Badge value={s.status} />
                            {s.consecutive_failures > 0 && <div className="small muted">{s.consecutive_failures} failures in a row</div>}
                          </td>
                          <td className="small">{formatDateTime(s.last_success)}</td>
                          <td className="small">{formatDateTime(s.last_failure)}</td>
                          <td className="small">{s.last_error ?? "-"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
              <Card title="Job queue">
                {!d.queue_table_present ? (
                  <p className="empty">The job-queue tables do not exist yet (run: stockintel db upgrade).</p>
                ) : queues.length === 0 ? (
                  <p className="empty">No jobs yet.</p>
                ) : (
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Queue</th>
                        {STATUSES.map((s) => (
                          <th key={s} className="num">
                            {s}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {queues.map((queue) => (
                        <tr key={queue}>
                          <td>{queue}</td>
                          {STATUSES.map((s) => (
                            <td key={s} className="num">
                              {count(queue, s) || <span className="muted">0</span>}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {d.recent_failed.length > 0 && (
                  <>
                    <h3 style={{ marginTop: 12 }}>Recent failed jobs</h3>
                    <table className="data">
                      <tbody>
                        {d.recent_failed.map((j) => (
                          <tr key={j.id}>
                            <td>#{j.id}</td>
                            <td>{j.task_name}</td>
                            <td>{j.queue}</td>
                            <td className="small muted">{j.attempts ?? 0} attempts</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </>
                )}
              </Card>
              <Card title="Documents by parse status">
                {Object.keys(d.documents_by_status).length === 0 ? (
                  <p className="empty">No documents yet.</p>
                ) : (
                  <table className="data">
                    <tbody>
                      {Object.entries(d.documents_by_status).map(([s, n]) => (
                        <tr key={s}>
                          <td>
                            <Badge value={s} />
                          </td>
                          <td className="num">{formatIndian(n, 0)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
              <Card title="Database rows">
                <table className="data">
                  <tbody>
                    {Object.entries(d.table_counts).map(([t, n]) => (
                      <tr key={t}>
                        <td>{humanize(t)}</td>
                        <td className="num">{formatIndian(n, 0)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="small muted">Data folder: {d.disk.data_root}</p>
              </Card>
            </div>
          </>
        );
      }}
    </Loader>
  );
}
