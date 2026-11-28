"use client";
import { useState } from "react";
import Link from "next/link";
import { LuActivity, LuShield, LuSearch, LuRefreshCw } from "react-icons/lu";
import type { Activity, WorkspaceSnapshot } from "@/lib/types";
import { useLiveResource } from "@/hooks/useLiveResource";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";
import { Input } from "./ui/input";
import { Progress } from "./ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "./ui/select";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "./ui/tabs";
import {
  Table,
  TableHeader,
  TableBody,
  TableRow,
  TableHead,
  TableCell,
} from "./ui/table";
import { Skeleton } from "./ui/skeleton";
import {
  WorkspacePanel,
  MetricCards,
  ResourceError,
  WorkspaceEmpty,
} from "./WorkspacePrimitives";
import { ActivityHeatmap } from "./ActivityHeatmap";
import { UsageLimits } from "./UsageLimits";
export { UsageLimits } from "./UsageLimits";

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
function Distribution({
  title,
  values,
}: {
  title: string;
  values: Record<string, number>;
}) {
  const max = Math.max(1, ...Object.values(values));
  return (
    <WorkspacePanel
      title={title}
      description="Verified observations across review runs; discarded findings excluded."
    >
      {Object.values(values).some(Boolean) ? (
        <div className="distribution-list">
          {Object.entries(values)
            .sort((a, b) => b[1] - a[1])
            .map(([label, count]) => (
              <div key={label}>
                <div className="mb-2 flex justify-between gap-4 text-sm">
                  <span className="wrap-anywhere">{label}</span>
                  <strong className="tabular-nums">{count}</strong>
                </div>
                <Progress aria-label={label} value={count} max={max} />
              </div>
            ))}
        </div>
      ) : (
        <WorkspaceEmpty
          title="No verified findings"
          description="Finding categories and severity will appear after a live review records findings."
        />
      )}
    </WorkspacePanel>
  );
}
function RecentReviews({ items }: { items: Activity[] }) {
  const [page, setPage] = useState(0);
  const lastPage = Math.max(0, Math.ceil(items.length / 10) - 1);
  const current = Math.min(page, lastPage);
  return (
    <WorkspacePanel
      title="Recent review activity"
      description="Open a review to inspect its evidence and suggested changes."
      contentClassName="px-0 sm:px-0 pb-0 sm:pb-0"
      footer={
        <div className="workspace-pagination">
          <span>{items.length} review runs</span>
          <div className="flex items-center gap-3">
            <Button
              variant="outline"
              size="sm"
              disabled={!current}
              onClick={() => setPage(current - 1)}
            >
              Previous
            </Button>
            <span>
              {current + 1} / {lastPage + 1}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={current >= lastPage}
              onClick={() => setPage(current + 1)}
            >
              Next
            </Button>
          </div>
        </div>
      }
    >
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Pull request</TableHead>
            <TableHead>Repository</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Posted</TableHead>
            <TableHead>Reviewed</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {items.slice(current * 10, current * 10 + 10).map((item) => (
            <TableRow key={item.id}>
              <TableCell className="min-w-60 max-w-96">
                <Link
                  className="workspace-table-link"
                  href={`/reviews/${encodeURIComponent(item.id)}`}
                >
                  #{item.pr_number} {item.title || "Untitled pull request"}
                </Link>
              </TableCell>
              <TableCell>
                <Link
                  className="workspace-table-link whitespace-nowrap"
                  href={projectHref(item.repo)}
                >
                  {item.repo}
                </Link>
              </TableCell>
              <TableCell>
                <Badge
                  variant="outline"
                  className={item.incomplete ? "quota-exhausted" : ""}
                >
                  {item.incomplete ? "Incomplete" : "Complete"}
                </Badge>
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {item.posted}
              </TableCell>
              <TableCell className="whitespace-nowrap text-muted-foreground">
                {new Date(item.created_at).toLocaleDateString()}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </WorkspacePanel>
  );
}
function RepositoryFindings({ items }: { items: Activity[] }) {
  const [search, setSearch] = useState("");
  const inventory = useLiveResource<WorkspaceSnapshot>(
    "/api/workspace?repositories=true",
    60_000,
  );
  const names = [
    ...new Set([
      ...(inventory.data?.projects?.map((project) => project.name) || []),
      ...items.map((item) => item.repo),
    ]),
  ]
    .filter((name) => name.toLowerCase().includes(search.toLowerCase()))
    .sort();
  return (
    <WorkspacePanel
      title="Repository findings"
      description="PR review observations in the selected period. Repeated runs may include the same issue."
      action={
        <div className="workspace-search">
          <LuSearch size={15} />
          <Input
            aria-label="Search repositories"
            placeholder="Search repositories…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
      }
      contentClassName="px-0 sm:px-0 pb-0 sm:pb-0"
    >
      {inventory.error && (
        <div className="px-5 pb-4 sm:px-6">
          <ResourceError
            message={inventory.error}
            retry={inventory.refresh}
            stale={inventory.data !== null}
          />
        </div>
      )}
      {inventory.loading && !items.length ? (
        <div className="px-5 pb-5">
          <Skeleton className="h-28 w-full" />
        </div>
      ) : names.length ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Repository</TableHead>
              <TableHead className="text-right">PRs reviewed</TableHead>
              <TableHead className="text-right">Important</TableHead>
              <TableHead className="text-right">Nit</TableHead>
              <TableHead className="text-right">Pre-existing</TableHead>
              <TableHead>Last reviewed</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {names.map((name) => {
              const runs = items.filter((item) => item.repo === name);
              const counts = activityTotals(runs);
              return (
                <TableRow key={name}>
                  <TableCell className="min-w-48">
                    <Link
                      className="workspace-table-link wrap-anywhere"
                      href={projectHref(name)}
                    >
                      {name}
                    </Link>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {counts.prs}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {runs.length ? counts.important : "—"}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {runs.length ? counts.nit : "—"}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {runs.length ? counts.pre_existing : "—"}
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-muted-foreground">
                    {runs.length ? (
                      new Date(runs[0].created_at).toLocaleDateString()
                    ) : (
                      <Badge variant="outline">Not reviewed in period</Badge>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      ) : (
        <WorkspaceEmpty
          title={
            search ? "No matching repositories" : "No connected repositories"
          }
          description={
            search
              ? "Try another repository name."
              : "Add a project from Overview to begin tracking its findings."
          }
        />
      )}
    </WorkspacePanel>
  );
}
export function WorkspaceActivity({
  mode,
}: {
  mode: "analytics" | "security";
}) {
  const Icon = mode === "security" ? LuShield : LuActivity;
  return (
    <main className="main-content workspace-page">
      <div className="page-heading">
        <div>
          <h1>
            <Icon className="inline-icon" size={22} />{" "}
            {mode === "security" ? "Security" : "Analytics & usage"}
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
  const resource = useLiveResource<Activity[]>(
    `/api/backend/activity?days=${days}`,
  );
  const items = (resource.data || []).filter(
    (item) => !repo || item.repo.toLowerCase() === repo.toLowerCase(),
  );
  const total = activityTotals(items);
  const categories: Record<string, number> = {};
  for (const item of items)
    for (const [key, count] of Object.entries(item.categories))
      categories[key] = (categories[key] || 0) + count;
  const incomplete = items.filter((item) => item.incomplete).length;
  const error = resource.error && (
    <ResourceError
      message={resource.error}
      retry={resource.refresh}
      stale={resource.data !== null}
    />
  );
  const loading = (
    <div className="workspace-metrics" aria-label="Loading activity">
      {[1, 2, 3, 4].map((i) => (
        <Skeleton key={i} className="h-32" />
      ))}
    </div>
  );
  const summary = (
    <div className="workspace-stack">
      {error}
      {resource.loading
        ? loading
        : resource.data !== null && (
            <>
              <MetricCards
                values={[
                  {
                    label: "Pull requests reviewed",
                    value: total.prs,
                    note: `${items.length} review ${items.length === 1 ? "run" : "runs"} in this period`,
                  },
                  {
                    label: "Repositories reviewed",
                    value: total.repos,
                    note: "With recorded live reviews",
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
                        : `${total.suppressed} of ${total.candidates} candidates below threshold`,
                  },
                ]}
              />
              {mode !== "security" && <ActivityHeatmap repo={repo} />}
              {incomplete > 0 && (
                <p className="text-sm leading-relaxed text-muted-foreground">
                  {incomplete} review {incomplete === 1 ? "run is" : "runs are"}{" "}
                  incomplete. Inspect warnings before relying on these findings.
                </p>
              )}
              {mode === "security" ? (
                <RepositoryFindings items={items} />
              ) : items.length ? (
                <RecentReviews items={items} />
              ) : (
                <WorkspacePanel title="Review history">
                  <WorkspaceEmpty
                    title="No live reviews in this period"
                    description="Open or update a pull request on a connected repository to record a review. Demo replays are excluded."
                    action={
                      !repo && (
                        <Link
                          className="text-sm text-primary hover:underline"
                          href="/dashboard"
                        >
                          View projects
                        </Link>
                      )
                    }
                  />
                </WorkspacePanel>
              )}
            </>
          )}
    </div>
  );
  return (
    <div className="workspace-stack">
      <div className="activity-toolbar">
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <span className="live-dot" aria-hidden="true" />
          Live reviews only
          {resource.updatedAt && (
            <span>
              · Updated{" "}
              {resource.updatedAt.toLocaleTimeString(undefined, {
                hour: "2-digit",
                minute: "2-digit",
              })}
            </span>
          )}
        </div>
        <div className="activity-toolbar-controls">
          <Select
            value={String(days)}
            onValueChange={(value) => {
              if (value) setDays(Number(value));
            }}
          >
            <SelectTrigger aria-label="Activity period" className="w-40">
              <SelectValue>{`Last ${days} days`}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              {[7, 30, 90].map((period) => (
                <SelectItem key={period} value={String(period)}>
                  Last {period} days
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            size="icon"
            variant="outline"
            aria-label="Refresh activity"
            disabled={resource.refreshing}
            onClick={resource.refresh}
          >
            <LuRefreshCw
              className={resource.refreshing ? "animate-spin" : ""}
            />
          </Button>
        </div>
      </div>
      {mode === "analytics" ? (
        <Tabs className="workspace-tabs" defaultValue="summary">
          <TabsList variant="line">
            <TabsTrigger value="summary">Summary</TabsTrigger>
            <TabsTrigger value="quality">Quality metrics</TabsTrigger>
            <TabsTrigger value="usage">Usage & limits</TabsTrigger>
          </TabsList>
          <TabsContent value="summary">{summary}</TabsContent>
          <TabsContent value="quality">
            <div className="workspace-stack">
              {error}
              {resource.loading
                ? loading
                : resource.data !== null && (
                    <>
                      <MetricCards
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
                            value: incomplete,
                            note: "Contains warnings or stage errors",
                          },
                        ]}
                      />
                      <div className="workspace-columns">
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
                      <p className="text-xs leading-relaxed text-muted-foreground">
                        Counts exclude discarded findings. Repeat reviews can
                        include the same issue. Acceptance and fix rates are not
                        measured.
                      </p>
                    </>
                  )}
            </div>
          </TabsContent>
          <TabsContent value="usage">
            <UsageLimits />
          </TabsContent>
        </Tabs>
      ) : (
        <>
          {mode === "security" && (
            <p className="text-sm leading-relaxed text-muted-foreground">
              PR changes only. Full-repository coverage, fix status, and deep
              scans are not measured.
            </p>
          )}
          {summary}
        </>
      )}
    </div>
  );
}
