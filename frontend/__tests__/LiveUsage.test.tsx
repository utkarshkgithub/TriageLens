import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useLiveResource } from "@/hooks/useLiveResource";
import { UsageLimits } from "@/components/UsageLimits";
import { ActivityHeatmap, calendarCells } from "@/components/ActivityHeatmap";

const json = (data: unknown) => ({ ok: true, json: async () => data });
describe("live workspace usage", () => {
  it("refreshes counters on a timer and focus, preserves stale data on failure, and cleans up", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
      let used = 0;
      const fetch = vi.fn(async () =>
        json({
          installations: [
            {
              installation_id: 7,
              account_login: "acme",
              status: "active",
              daily_count: used,
              daily_limit: 20,
            },
          ],
        }),
      );
      vi.stubGlobal("fetch", fetch);
      const view = render(<UsageLimits />);
      await act(async () => {});
      expect(
        screen.getByText("0 / 20 used · 20 remaining"),
      ).toBeInTheDocument();
      used = 2;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(
        screen.getByText("2 / 20 used · 18 remaining"),
      ).toBeInTheDocument();
      used = 3;
      await act(async () => {
        window.dispatchEvent(new Event("focus"));
      });
      expect(
        screen.getByText("3 / 20 used · 17 remaining"),
      ).toBeInTheDocument();
      fetch.mockRejectedValueOnce(new Error("Service offline"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Showing the last successful snapshot",
      );
      expect(
        screen.getByText("3 / 20 used · 17 remaining"),
      ).toBeInTheDocument();
      view.unmount();
      const calls = fetch.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
        window.dispatchEvent(new Event("focus"));
      });
      expect(fetch).toHaveBeenCalledTimes(calls);
    } finally {
      vi.useRealTimers();
    }
  });
  it("ignores late responses after the resource path changes", async () => {
    let release!: (value: unknown) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) =>
        path === "/old"
          ? new Promise((resolve) => {
              release = resolve;
            })
          : Promise.resolve(json({ value: "new" })),
      ),
    );
    const { result, rerender } = renderHook(
      ({ path }) => useLiveResource<{ value: string }>(path),
      { initialProps: { path: "/old" } },
    );
    rerender({ path: "/new" });
    await act(async () => {});
    expect(result.current.data?.value).toBe("new");
    await act(async () => {
      release(json({ value: "old" }));
    });
    expect(result.current.data?.value).toBe("new");
  });
  it("shows exhausted and suspended installations without pooling inactive allowances", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          installations: [
            {
              installation_id: 7,
              account_login: "acme",
              status: "active",
              daily_count: 20,
              daily_limit: 20,
            },
            {
              installation_id: 8,
              account_login: "suspended",
              status: "suspended",
              daily_count: 10,
              daily_limit: 100,
            },
          ],
        }),
      ),
    );
    render(<UsageLimits />);
    expect(await screen.findByText("Limit reached")).toBeInTheDocument();
    expect(screen.getByText("20 / 20 used · 0 remaining")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "20",
    );
    expect(screen.getByText("suspended")).toBeInTheDocument();
  });
});
describe("review activity calendar", () => {
  it("builds 365 UTC days across a leap day and sums daily observations", () => {
    const cells = calendarCells(
      [
        { date: "2024-02-29", reviews: 2 },
        { date: "2024-02-29", reviews: 1 },
      ],
      "2024-03-01",
    );
    expect(cells.filter((cell) => cell.inRange)).toHaveLength(365);
    expect(cells.find((cell) => cell.date === "2024-02-29")?.count).toBe(3);
    expect(cells.find((cell) => cell.date === "2024-03-02")?.inRange).toBe(
      false,
    );
  });
  it("supports keyboard day inspection with a single tab stop", async () => {
    const today = new Date().toISOString().slice(0, 10);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json([{ date: today, reviews: 2 }])),
    );
    const { container } = render(<ActivityHeatmap />);
    const button = await screen.findByRole("button", {
      name: `2 review runs on ${today} (UTC)`,
    });
    fireEvent.keyDown(button, { key: "ArrowLeft" });
    expect(document.activeElement).not.toBe(button);
    expect(
      container.querySelectorAll('.calendar-days button[tabindex="0"]'),
    ).toHaveLength(1);
    expect(
      container.querySelector('.calendar-footer [aria-live="polite"]'),
    ).toHaveTextContent("0 review runs");
  });
});
