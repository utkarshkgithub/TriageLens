import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { ProjectDetail } from "@/components/ProjectDetail";
import {
  WorkspaceActivity,
  UsageLimits,
  activityTotals,
} from "@/components/WorkspaceActivity";
import type { Activity } from "@/lib/types";
const activity: Activity = {
  id: "r1",
  created_at: "2026-11-28T10:00:00Z",
  repo: "acme/app",
  pr_number: 4,
  title: "Fix auth",
  incomplete: false,
  candidates: 3,
  suppressed: 2,
  posted: 0,
  important: 1,
  nit: 1,
  pre_existing: 0,
  categories: { security: 1, logic: 1 },
};
const response = (data: unknown, ok = true) => ({ ok, json: async () => data });

describe("project configuration", () => {
  it("loads project information and persists automatic review changes", async () => {
    const fetch = vi.fn(async (path: string, init?: RequestInit) => {
      if (path.includes("/activity")) return response([activity]);
      if (init?.method === "PATCH")
        return response({ automatic_reviews: false });
      return response({
        name: "acme/app",
        installation_id: 7,
        private: true,
        can_configure: true,
        automatic_reviews: true,
      });
    });
    vi.stubGlobal("fetch", fetch);
    render(<ProjectDetail owner="acme" repo="app" />);
    await screen.findByText("Project information");
    fireEvent.click(screen.getByRole("tab", { name: "Review settings" }));
    const toggle = await screen.findByRole("switch");
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Project settings saved.");
    expect(fetch).toHaveBeenCalledWith(
      "/api/projects/acme/app",
      expect.objectContaining({
        method: "PATCH",
        body: '{"automatic_reviews":false}',
      }),
    );
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });
  it("counts unique PRs separately from runs and actual publications", () => {
    expect(activityTotals([activity, { ...activity, id: "r2" }])).toMatchObject(
      { prs: 1, repos: 1, candidates: 6, posted: 0, suppressed: 4 },
    );
  });
  it("renders empty analytics without fabricated metrics", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => response([])),
    );
    render(<WorkspaceActivity mode="analytics" />);
    await screen.findByText("No live reviews in this period");
    expect(screen.queryByText("Review health")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("combobox", { name: "Activity period" }));
    const option = await screen.findByRole("option", { name: "Last 7 days" });
    fireEvent.pointerDown(option, { pointerType: "mouse" });
    fireEvent.click(option);
    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith(
        "/api/backend/activity?days=7",
        expect.any(Object),
      ),
    );
  });
  it("shows enforced installation usage and remaining daily quota", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        response({
          installations: [
            {
              installation_id: 7,
              account_login: "acme",
              status: "active",
              daily_count: 8,
              daily_limit: 20,
            },
          ],
        }),
      ),
    );
    render(<UsageLimits />);
    expect(
      await screen.findByText("8 / 20 used · 12 remaining"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("progressbar", { name: "Daily usage for acme" }),
    ).toHaveAttribute("aria-valuenow", "8");
  });
});
