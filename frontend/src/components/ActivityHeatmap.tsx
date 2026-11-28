"use client";
import { useEffect, useRef, useState } from "react";
import type { ActivityDay } from "@/lib/types";
import { useLiveResource } from "@/hooks/useLiveResource";
import { WorkspacePanel, ResourceError } from "./WorkspacePrimitives";
import { Skeleton } from "./ui/skeleton";

const DAY = 86_400_000;
export function calendarCells(items: ActivityDay[], today: string) {
  const end = Date.parse(`${today}T00:00:00Z`);
  const first = end - 364 * DAY;
  const start = first - new Date(first).getUTCDay() * DAY;
  const counts = new Map<string, number>();
  for (const item of items)
    counts.set(item.date, (counts.get(item.date) || 0) + item.reviews);
  return Array.from({ length: 371 }, (_, index) => {
    const time = start + index * DAY;
    const date = new Date(time).toISOString().slice(0, 10);
    return {
      date,
      count: counts.get(date) || 0,
      inRange: time >= first && time <= end,
      month:
        new Date(time).getUTCDate() === 1
          ? new Date(time).toLocaleDateString("en", {
              month: "short",
              timeZone: "UTC",
            })
          : "",
    };
  });
}
export function ActivityHeatmap({ repo }: { repo?: string }) {
  const { data, error, loading, refresh } = useLiveResource<ActivityDay[]>(
    `/api/backend/activity/calendar${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`,
    60_000,
  );
  const scroll = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!loading && scroll.current)
      scroll.current.scrollLeft = scroll.current.scrollWidth;
  }, [loading]);
  const today = new Date().toISOString().slice(0, 10);
  const [selected, setSelected] = useState(today);
  const container = useRef<HTMLDivElement>(null);
  const cells = calendarCells(data || [], today);
  const selectedDay = cells.find((cell) => cell.date === selected);
  const total = (data || []).reduce((sum, day) => sum + day.reviews, 0);
  const describe = (cell: (typeof cells)[number]) =>
    `${cell.count} review ${cell.count === 1 ? "run" : "runs"} on ${cell.date} (UTC)`;
  function move(index: number, key: string) {
    const offsets: Record<string, number> = {
      ArrowLeft: -7,
      ArrowRight: 7,
      ArrowUp: -1,
      ArrowDown: 1,
    };
    const target =
      key === "Home"
        ? cells.findIndex((cell) => cell.inRange)
        : key === "End"
          ? cells.findLastIndex((cell) => cell.inRange)
          : index + (offsets[key] ?? 0);
    const cell = cells[target];
    if (cell?.inRange) {
      setSelected(cell.date);
      container.current
        ?.querySelector<HTMLButtonElement>(`[data-date="${cell.date}"]`)
        ?.focus();
    }
  }
  return (
    <WorkspacePanel
      title="Review activity"
      description="A year of recorded live review runs. Days use UTC; replays are excluded."
      action={
        <span className="text-sm font-medium tabular-nums">
          {loading ? "Loading…" : `${total.toLocaleString()} runs`}
        </span>
      }
    >
      {error && (
        <ResourceError message={error} retry={refresh} stale={data !== null} />
      )}
      {loading ? (
        <Skeleton className="h-36 w-full" />
      ) : (
        data !== null && (
          <>
            <div className="calendar-scroll" ref={scroll}>
              <div className="review-calendar" ref={container}>
                <div className="calendar-months" aria-hidden="true">
                  {Array.from({ length: 53 }, (_, week) => (
                    <span key={week}>
                      {
                        cells
                          .slice(week * 7, week * 7 + 7)
                          .find((cell) => cell.inRange && cell.month)?.month
                      }
                    </span>
                  ))}
                </div>
                <div className="calendar-weekdays" aria-hidden="true">
                  <span>Mon</span>
                  <span>Wed</span>
                  <span>Fri</span>
                </div>
                <div
                  className="calendar-days"
                  role="group"
                  aria-label="Daily review activity. Use arrow keys to move between days."
                >
                  {cells.map((cell, index) =>
                    cell.inRange ? (
                      <button
                        key={cell.date}
                        type="button"
                        data-date={cell.date}
                        data-level={
                          cell.count === 0
                            ? 0
                            : cell.count === 1
                              ? 1
                              : cell.count < 4
                                ? 2
                                : cell.count < 8
                                  ? 3
                                  : 4
                        }
                        title={describe(cell)}
                        aria-label={describe(cell)}
                        aria-pressed={selected === cell.date}
                        tabIndex={selected === cell.date ? 0 : -1}
                        onClick={() => setSelected(cell.date)}
                        onFocus={() => setSelected(cell.date)}
                        onKeyDown={(event) => {
                          if (
                            [
                              "ArrowLeft",
                              "ArrowRight",
                              "ArrowUp",
                              "ArrowDown",
                              "Home",
                              "End",
                            ].includes(event.key)
                          ) {
                            event.preventDefault();
                            move(index, event.key);
                          }
                        }}
                      />
                    ) : (
                      <span key={cell.date} className="calendar-outside" />
                    ),
                  )}
                </div>
              </div>
            </div>
            <div className="calendar-footer">
              <p aria-live="polite">
                {selectedDay
                  ? describe(selectedDay)
                  : "Select a day to inspect review activity."}
              </p>
              <div
                className="calendar-legend"
                aria-label="Intensity: zero, one, two to three, four to seven, eight or more runs"
              >
                <span>Less</span>
                {[0, 1, 2, 3, 4].map((level) => (
                  <i key={level} data-level={level} />
                ))}
                <span>More</span>
              </div>
            </div>
            {total === 0 && (
              <p className="mt-3 text-xs text-muted-foreground">
                No live reviews recorded in the past year. New reviews appear
                automatically.
              </p>
            )}
          </>
        )
      )}
    </WorkspacePanel>
  );
}
