"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { LuActivity, LuShield } from "react-icons/lu";
import { api } from "@/lib/api";
import type { Activity } from "@/lib/types";
import type { GitHubInstallation } from "@/lib/auth/store";
import { Button } from "./ui/button";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "./ui/tabs";
import { Skeleton } from "./ui/skeleton";

export function projectHref(repo: string) {
  return `/projects/${repo.split("/").map(encodeURIComponent).join("/")}`;
}
export function activityTotals(items: Activity[]) {
  return {
    prs: new Set(items.map((item) => `${item.repo}#${item.pr_number}`)).size,
    repos: new Set(items.map((item) => item.repo)).size,
    candidates: items.reduce((sum, item) => sum + item.candidates, 0),
    suppressed: items.reduce((sum, item) => sum + item.suppressed, 0),
    posted: items.reduce((sum, item) => sum + item.posted, 0),
    important: items.reduce((sum, item) => sum + item.important, 0),
    nit: items.reduce((sum, item) => sum + item.nit, 0),
    pre_existing: items.reduce((sum, item) => sum + item.pre_existing, 0),
  };
}
function Metrics({
  values,
}: {
  values: { label: string; value: string | number; note: string }[];
}) {
  return (
    <div className="metrics-grid">
      {values.map((metric) => (
        <article className="metric" key={metric.label}>
          <p>{metric.label}</p>
          <div className="metric-value">{metric.value}</div>
          <p className="metric-note">{metric.note}</p>
        </article>
      ))}
    </div>
  );
}
function Distribution({
  title,
  values,
}: {
  title: string;
  values: Record<string, number>;
}) {
  const max = Math.max(1, ...Object.values(values));
  const hasData = Object.values(values).some(Boolean);
  return (
    <section className="surface settings-panel">
      <h2>{title}</h2>
      {hasData ? (
        <div className="distribution-list">
          {Object.entries(values)
            .sort((a, b) => b[1] - a[1])
            .map(([label, count]) => (
              <div key={label}>
                <div>
                  <span>{label}</span>
                  <strong>{count}</strong>
                </div>
                <div className="severity-track">
                  <i style={{ width: `${(count / max) * 100}%` }} />
                </div>
              </div>
            ))}
        </div>
      ) : (
        <p className="chart-empty">No verified findings in this period.</p>
      )}
    </section>
  );
}
export function WorkspaceActivity({
  mode,
}: {
  mode: "analytics" | "security";
}) {
  return (
    <main className="main-content">
      <div className="page-heading">
        <div>
          <h1>
            {mode === "security" ? (
              <>
                <LuShield className="inline-icon" size={22} /> Security
              </>
            ) : (
              <>
                <LuActivity className="inline-icon" size={22} /> Analytics &
                usage
              </>
            )}
          </h1>
          <p>
            {mode === "security"
              ? "Verified PR review findings across your repositories."
              : "Review activity, finding quality, and daily review limits."}
          </p>
        </div>
      </div>
      <ActivityPanel mode={mode} />
    </main>
  );
}
export function ActivityPanel({
  mode,
  repo,
}: {
  mode: "analytics" | "security" | "project";
  repo?: string;
}) {
  const [days, setDays] = useState(30);
  const [items, setItems] = useState<Activity[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    api
      .activity(days, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) {
          setItems(data);
          setError("");
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(error.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [days, revision]);
  const filtered = repo
    ? items.filter((item) => item.repo.toLowerCase() === repo.toLowerCase())
    : items;
  const total = activityTotals(filtered);
  const categories: Record<string, number> = {};
  for (const item of filtered)
    for (const [key, count] of Object.entries(item.categories))
      categories[key] = (categories[key] || 0) + count;
  const [search, setSearch] = useState("");
  const [projects, setProjects] = useState<string[]>([]);
  const [projectError, setProjectError] = useState("");
  const [projectsLoading, setProjectsLoading] = useState(mode === "security");
  useEffect(() => {
    if (mode !== "security") return;
    const controller = new AbortController();
    fetch("/api/workspace?repositories=true", {
      signal: controller.signal,
      cache: "no-store",
    })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        if (!controller.signal.aborted) {
          setProjects(
            data.projects.map((project: { name: string }) => project.name),
          );
          setProjectError("");
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setProjectError(error.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setProjectsLoading(false);
      });
    return () => controller.abort();
  }, [mode, revision]);
  const repositories = [
    ...new Set([...projects, ...filtered.map((item) => item.repo)]),
  ].filter((name) => name.toLowerCase().includes(search.toLowerCase()));
  const summary = (
    <>
      {error ? (
        <div className="error-banner" role="alert">
          {error}
          <Button
            variant="outline"
            onClick={() => {
              setLoading(true);
              setRevision((n) => n + 1);
            }}
          >
            Retry activity
          </Button>
        </div>
      ) : loading ? (
        <div className="metrics-grid" aria-label="Loading activity">
          {[1, 2, 3, 4].map((i) => (
            <Skeleton key={i} className="h-32" />
          ))}
        </div>
      ) : (
        <>
          <Metrics
            values={[
              {
                label: "Pull requests reviewed",
                value: total.prs,
                note: `${filtered.length} review runs in this period`,
              },
              {
                label: "Repositories reviewed",
                value: total.repos,
                note: "Repositories with recorded live reviews",
              },
              {
                label: "Comments posted",
                value: total.posted,
                note: "Confirmed GitHub publications",
              },
              {
                label:
                  mode === "security"
                    ? "Important findings"
                    : "Noise suppressed",
                value:
                  mode === "security"
                    ? total.important
                    : total.candidates
                      ? `${Math.round((total.suppressed / total.candidates) * 100)}%`
                      : "—",
                note:
                  mode === "security"
                    ? "Observations across review runs"
                    : `${total.suppressed} of ${total.candidates} candidates below PR threshold`,
              },
            ]}
          />
          {!filtered.length && mode !== "security" ? (
            <section className="surface empty-state">
              <LuActivity size={28} />
              <h3>No live reviews in this period</h3>
              <p>
                {repo
                  ? "Open or update a pull request to start this project's review history."
                  : "Connect a repository and open a pull request to record activity."}{" "}
                Demo replays are excluded.
              </p>
              {!repo && (
                <Link className="back-link" href="/dashboard">
                  View projects
                </Link>
              )}
            </section>
          ) : (
            <>
              {filtered.some((item) => item.incomplete) && (
                <p className="fine-print">
                  {filtered.filter((item) => item.incomplete).length} review
                  runs are incomplete. Finding counts do not prove repository
                  safety.
                </p>
              )}
              {mode === "security" ? (
                <section className="surface settings-panel">
                  <div className="list-heading">
                    <h2>Repository findings</h2>
                    <input
                      className="activity-search"
                      aria-label="Search repositories"
                      placeholder="Search repositories…"
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                    />
                  </div>
                  {projectError && (
                    <p className="inline-error" role="alert">
                      {projectError}{" "}
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setRevision((n) => n + 1)}
                      >
                        Retry repositories
                      </Button>
                    </p>
                  )}
                  {projectsLoading && (
                    <p role="status" className="fine-print">
                      Loading connected repositories…
                    </p>
                  )}
                  <div className="activity-table-scroll">
                    <table className="activity-table">
                      <thead>
                        <tr>
                          <th>Repository</th>
                          <th>PRs reviewed</th>
                          <th>Important</th>
                          <th>Nit</th>
                          <th>Pre-existing</th>
                          <th>Last reviewed</th>
                        </tr>
                      </thead>
                      <tbody>
                        {repositories.map((name) => {
                          const runs = filtered.filter(
                            (item) => item.repo === name,
                          );
                          const counts = activityTotals(runs);
                          return (
                            <tr key={name}>
                              <td>
                                <Link href={projectHref(name)}>{name}</Link>
                              </td>
                              <td>{counts.prs}</td>
                              <td>{runs.length ? counts.important : "—"}</td>
                              <td>{runs.length ? counts.nit : "—"}</td>
                              <td>{runs.length ? counts.pre_existing : "—"}</td>
                              <td>
                                {runs.length
                                  ? new Date(
                                      runs[0].created_at,
                                    ).toLocaleDateString()
                                  : "Not reviewed in period"}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    {!repositories.length && (
                      <p className="chart-empty">
                        {search
                          ? "No repositories match your search."
                          : "No connected repositories. Add a project from Overview to begin."}
                      </p>
                    )}
                  </div>
                </section>
              ) : (
                <section className="surface settings-panel">
                  <h2>Recent review activity</h2>
                  <div className="activity-table-scroll">
                    <table className="activity-table">
                      <thead>
                        <tr>
                          <th>Pull request</th>
                          <th>Repository</th>
                          <th>Status</th>
                          <th>Posted</th>
                          <th>Reviewed</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filtered.slice(0, 20).map((item) => (
                          <tr key={item.id}>
                            <td>
                              <Link
                                href={`/reviews/${encodeURIComponent(item.id)}`}
                              >
                                #{item.pr_number} {item.title}
                              </Link>
                            </td>
                            <td>
                              <Link href={projectHref(item.repo)}>
                                {item.repo}
                              </Link>
                            </td>
                            <td>
                              {item.incomplete ? "Incomplete" : "Complete"}
                            </td>
                            <td>{item.posted}</td>
                            <td>
                              {new Date(item.created_at).toLocaleDateString()}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="fine-print">
                    Latest {Math.min(20, filtered.length)} of {filtered.length}{" "}
                    review runs. Metrics include every run in this period.
                  </p>
                </section>
              )}
            </>
          )}
        </>
      )}
    </>
  );
  const quality = (
    <>
      {error || loading ? (
        summary
      ) : (
        <>
          <Metrics
            values={[
              {
                label: "Candidates examined",
                value: total.candidates,
                note: "All confidence tiers",
              },
              {
                label: "Comments posted",
                value: total.posted,
                note: "Actual published comments",
              },
              {
                label: "Below PR threshold",
                value: total.suppressed,
                note: "Logged and suppressed findings",
              },
              {
                label: "Incomplete reviews",
                value: filtered.filter((item) => item.incomplete).length,
                note: "Contains warnings or stage errors",
              },
            ]}
          />
          <div className="charts-grid">
            <Distribution
              title="Finding observations by severity"
              values={{
                Important: total.important,
                Nit: total.nit,
                "Pre-existing": total.pre_existing,
              }}
            />
            <Distribution
              title="Finding observations by category"
              values={categories}
            />
          </div>
          <p className="fine-print">
            Counts exclude discarded findings. Repeated review runs can include
            the same issue. Acceptance and fix rates are unavailable.
          </p>
        </>
      )}
    </>
  );
  return (
    <div className="activity-content">
      <div className="activity-toolbar">
        <span className="fine-print">Live reviews only · rolling period</span>
        <label>
          Period{" "}
          <select
            aria-label="Activity period"
            value={days}
            onChange={(event) => {
              setLoading(true);
              setDays(Number(event.target.value));
            }}
          >
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
        </label>
      </div>
      {mode === "analytics" ? (
        <Tabs className="workspace-tabs" defaultValue="summary">
          <TabsList variant="line">
            <TabsTrigger value="summary">Summary</TabsTrigger>
            <TabsTrigger value="quality">Quality metrics</TabsTrigger>
            <TabsTrigger value="usage">Usage & limits</TabsTrigger>
          </TabsList>
          <TabsContent value="summary">{summary}</TabsContent>
          <TabsContent value="quality">{quality}</TabsContent>
          <TabsContent value="usage">
            <UsageLimits />
          </TabsContent>
        </Tabs>
      ) : (
        <>
          {mode === "security" && (
            <p className="fine-print">
              PR changes only. Full-repository coverage, fixed status, and deep
              scans are not measured.
            </p>
          )}
          {summary}
        </>
      )}
    </div>
  );
}
export function UsageLimits() {
  const [installations, setInstallations] = useState<
    GitHubInstallation[] | null
  >(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/workspace", { signal: controller.signal, cache: "no-store" })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        if (!controller.signal.aborted) {
          setInstallations(data.installations);
          setError("");
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(error.message);
      });
    return () => controller.abort();
  }, [revision]);
  const active = installations?.filter(
    (installation) => installation.status === "active",
  );
  const used =
    active?.reduce((sum, installation) => sum + installation.daily_count, 0) ??
    0;
  const limit =
    active?.reduce((sum, installation) => sum + installation.daily_limit, 0) ??
    0;
  return (
    <section className="surface settings-panel">
      <div className="list-heading">
        <h2>Daily PR review allowance</h2>
        <Button
          size="sm"
          variant="outline"
          onClick={() => setRevision((n) => n + 1)}
        >
          Refresh usage
        </Button>
      </div>
      <p className="fine-print">
        Limits apply per GitHub App installation and are shared by its
        repositories and members. Usage counts accepted webhook review runs,
        including repeated PR updates. Daily reset follows the database
        timezone.
      </p>
      {error ? (
        <p role="alert" className="inline-error">
          {error}
        </p>
      ) : installations === null ? (
        <Skeleton className="h-24 w-full" />
      ) : !active?.length ? (
        <div className="chart-empty">
          No active GitHub App installation.{" "}
          <Link href="/dashboard">Add a project</Link> to view its allowance.
        </div>
      ) : (
        <>
          <div className="usage-total">
            <strong>
              {used} <span>/ {limit}</span>
            </strong>
            <span>
              review runs used today · {Math.max(0, limit - used)} remaining
              across installations
            </span>
          </div>
          {active.map((installation) => (
            <div
              className="usage-installation"
              key={installation.installation_id}
            >
              <div>
                <strong>
                  @{installation.account_login || installation.installation_id}
                </strong>
                <span>
                  {installation.daily_count} / {installation.daily_limit} used ·{" "}
                  {Math.max(
                    0,
                    installation.daily_limit - installation.daily_count,
                  )}{" "}
                  remaining
                </span>
              </div>
              <progress
                aria-label={`Daily usage for ${installation.account_login || installation.installation_id}`}
                value={Math.min(
                  installation.daily_count,
                  installation.daily_limit,
                )}
                max={Math.max(1, installation.daily_limit)}
              />
              <small>
                {installation.daily_count >= installation.daily_limit
                  ? "Daily limit reached. New reviews resume after reset."
                  : "Active installation"}
              </small>
            </div>
          ))}
        </>
      )}
    </section>
  );
}
