"use client";
import Link from "next/link";
import { LuRefreshCw, LuClock3 } from "react-icons/lu";
import { useLiveResource } from "@/hooks/useLiveResource";
import type { WorkspaceSnapshot } from "@/lib/types";
import {
  WorkspacePanel,
  WorkspaceEmpty,
  ResourceError,
} from "./WorkspacePrimitives";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";
import { Progress } from "./ui/progress";
import { Skeleton } from "./ui/skeleton";

export function UsageLimits() {
  const { data, error, loading, refreshing, updatedAt, refresh } =
    useLiveResource<WorkspaceSnapshot>("/api/workspace");
  const active =
    data?.installations.filter(
      (installation) => installation.status === "active",
    ) || [];
  const inactive =
    data?.installations.filter(
      (installation) => installation.status !== "active",
    ) || [];
  const used = active.reduce(
    (sum, installation) => sum + installation.daily_count,
    0,
  );
  const limit = active.reduce(
    (sum, installation) => sum + installation.daily_limit,
    0,
  );
  return (
    <WorkspacePanel
      title="Daily PR review allowance"
      description="Each GitHub App installation has its own allowance, shared by its repositories and members."
      action={
        <Button
          size="sm"
          variant="outline"
          onClick={refresh}
          disabled={refreshing}
        >
          <LuRefreshCw className={refreshing ? "animate-spin" : ""} />
          {refreshing ? "Updating…" : "Refresh usage"}
        </Button>
      }
      footer={
        <div className="usage-update">
          <span className="inline-flex items-center gap-2">
            <span className="live-dot" aria-hidden="true" />
            Updates every 30 seconds and when you return
          </span>
          <span role="status">
            {updatedAt
              ? `Updated ${updatedAt.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`
              : "Waiting for usage data"}
          </span>
        </div>
      }
    >
      {error && (
        <ResourceError message={error} retry={refresh} stale={data !== null} />
      )}
      {loading ? (
        <Skeleton className="h-48 w-full" />
      ) : (
        data && (
          <>
            {!active.length ? (
              <WorkspaceEmpty
                title="No active allowance"
                description="Connect a GitHub App installation to track daily review usage."
                action={
                  <Link
                    className="text-sm text-primary hover:underline"
                    href="/dashboard"
                  >
                    Add a project
                  </Link>
                }
              />
            ) : (
              <>
                <div className="usage-overview">
                  <div>
                    <p className="text-sm text-muted-foreground">
                      Accepted review runs today
                    </p>
                    <p className="mt-2 text-4xl font-semibold tabular-nums tracking-tight">
                      {used.toLocaleString()}{" "}
                      <span className="text-xl font-normal text-muted-foreground">
                        / {limit.toLocaleString()}
                      </span>
                    </p>
                  </div>
                  <div className="usage-reset">
                    <p className="font-medium tabular-nums">
                      {Math.max(0, limit - used).toLocaleString()} remaining
                      across installations
                    </p>
                    {data.usage_reset_at && (
                      <p className="mt-1 inline-flex items-center gap-1.5 text-xs text-muted-foreground">
                        <LuClock3 />
                        Resets{" "}
                        {new Date(data.usage_reset_at).toLocaleString(
                          undefined,
                          {
                            month: "short",
                            day: "numeric",
                            hour: "2-digit",
                            minute: "2-digit",
                            timeZone: "UTC",
                          },
                        )}{" "}
                        UTC
                      </p>
                    )}
                  </div>
                </div>
                <div className="usage-installations">
                  {active.map((installation) => {
                    const exhausted =
                      installation.daily_count >= installation.daily_limit;
                    return (
                      <div
                        className="usage-installation"
                        key={installation.installation_id}
                      >
                        <div className="usage-installation-heading">
                          <div className="min-w-0">
                            <p className="font-medium wrap-anywhere">
                              @
                              {installation.account_login ||
                                installation.installation_id}
                            </p>
                            <p className="mt-1 text-xs text-muted-foreground">
                              Installation #{installation.installation_id}
                            </p>
                          </div>
                          <Badge
                            variant="outline"
                            className={exhausted ? "quota-exhausted" : ""}
                          >
                            {exhausted ? "Limit reached" : "Active"}
                          </Badge>
                        </div>
                        <div className="usage-allowance">
                          <span>
                            {installation.daily_count} /{" "}
                            {installation.daily_limit} used ·{" "}
                            {Math.max(
                              0,
                              installation.daily_limit -
                                installation.daily_count,
                            )}{" "}
                            remaining
                          </span>
                          <span>
                            {Math.round(
                              (installation.daily_count /
                                Math.max(1, installation.daily_limit)) *
                                100,
                            )}
                            %
                          </span>
                        </div>
                        <Progress
                          aria-label={`Daily usage for ${installation.account_login || installation.installation_id}`}
                          value={Math.min(
                            installation.daily_count,
                            installation.daily_limit,
                          )}
                          max={Math.max(1, installation.daily_limit)}
                          aria-valuetext={`${installation.daily_count} of ${installation.daily_limit} daily reviews used`}
                        />
                        {exhausted && (
                          <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
                            New PR review events are skipped until reset. Reopen
                            the PR or push a commit after reset to request
                            another review.
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
                <p className="mt-4 text-xs leading-relaxed text-muted-foreground">
                  Each accepted PR update counts as a run. Duplicate deliveries,
                  paused repositories, and events rejected because the queue is
                  full do not consume allowance. Remaining reviews cannot
                  transfer between installations.
                </p>
              </>
            )}
            {inactive.length > 0 && (
              <div className="usage-inactive">
                {inactive.map((installation) => (
                  <div key={installation.installation_id}>
                    <span>
                      @
                      {installation.account_login ||
                        installation.installation_id}
                    </span>
                    <Badge variant="outline">{installation.status}</Badge>
                  </div>
                ))}
                <Link
                  href="/connections"
                  className="text-xs text-primary hover:underline"
                >
                  Manage installation access
                </Link>
              </div>
            )}
          </>
        )
      )}
    </WorkspacePanel>
  );
}
