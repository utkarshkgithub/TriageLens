import { test, expect } from "@playwright/test";

test("project settings, security, analytics and quota", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const origin = new URL(process.env.BASE_URL || "http://127.0.0.1:3000")
    .origin;
  expect(
    (
      await page.request.post("/api/auth/demo", {
        headers: { origin },
        form: {
          email: "demo@triagelens.local",
          password: "TriageLensDemo!2026",
        },
        maxRedirects: 0,
      })
    ).status(),
  ).toBe(303);
  let enabled = true;
  await page.route("**/api/projects/acme/app", async (route) => {
    if (route.request().method() === "PATCH")
      enabled = route.request().postDataJSON().automatic_reviews;
    await route.fulfill({
      json: {
        name: "acme/app",
        private: true,
        installation_id: 7,
        can_configure: true,
        automatic_reviews: enabled,
      },
    });
  });
  await page.route("**/api/backend/activity/calendar**", (route) =>
    route.fulfill({
      json: [{ date: new Date().toISOString().slice(0, 10), reviews: 3 }],
    }),
  );
  await page.route("**/api/backend/activity?*", (route) =>
    route.fulfill({
      json: [
        {
          id: "live-review",
          created_at: new Date().toISOString(),
          repo: "acme/app",
          pr_number: 42,
          title: "Validate incoming requests",
          incomplete: false,
          candidates: 3,
          posted: 1,
          suppressed: 2,
          important: 1,
          nit: 1,
          pre_existing: 0,
          categories: { security: 1, logic: 1 },
        },
      ],
    }),
  );
  await page.route("**/api/workspace*", (route) =>
    route.fulfill({
      json: {
        installations: [
          {
            installation_id: 7,
            account_login: "acme",
            status: "active",
            daily_count: 8,
            daily_limit: 20,
          },
        ],
        projects: [{ name: "acme/app" }, { name: "acme/unreviewed" }],
      },
    }),
  );
  const fits = async () =>
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
  await page.goto("/security");
  await expect(
    page.getByRole("heading", { name: "Security", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Not reviewed in period")).toBeVisible();
  await fits();
  await page.screenshot({
    path: testInfo.outputPath("security.png"),
    fullPage: true,
  });
  await page.getByRole("link", { name: "acme/app", exact: true }).click();
  await expect(page).toHaveURL(/\/projects\/acme\/app$/);
  await page.getByRole("tab", { name: "Review settings" }).click();
  await page.getByRole("switch").uncheck();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.locator(".settings-savebar [role=status]")).toHaveText(
    "Project settings saved.",
  );
  await expect(
    page
      .locator("[data-sonner-toast]")
      .filter({ hasText: "Project settings saved" }),
  ).toBeVisible();
  await page.reload();
  await page.getByRole("tab", { name: "Review settings" }).click();
  await expect(page.getByRole("switch")).not.toBeChecked();
  await fits();
  await page.screenshot({
    path: testInfo.outputPath("project-settings.png"),
    fullPage: true,
  });
  if (testInfo.project.name === "mobile")
    await page.getByRole("button", { name: "Open navigation" }).click();
  await page
    .getByRole("link", { name: "Analytics & usage", exact: true })
    .click();
  await expect(page.getByText("1 review run in this period")).toBeVisible();
  await expect(
    page.getByRole("group", { name: /Daily review activity/ }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("activity-heatmap.png"),
    fullPage: true,
  });
  await page.getByRole("tab", { name: "Quality metrics" }).click();
  await expect(
    page.getByRole("heading", { name: "Finding observations by category" }),
  ).toBeVisible();
  await fits();
  await page.screenshot({
    path: testInfo.outputPath("analytics.png"),
    fullPage: true,
  });
  await page.getByRole("tab", { name: "Usage & limits" }).click();
  await expect(page.getByText("8 / 20 used · 12 remaining")).toBeVisible();
  await fits();
  await page.screenshot({
    path: testInfo.outputPath("usage.png"),
    fullPage: true,
  });
  if (testInfo.project.name === "mobile")
    await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Settings", exact: true }),
  ).toBeVisible();
  await fits();
  expect(
    await page.locator('#dashboard-navigation a[href="/workflow"]').count(),
  ).toBe(0);
  await page.getByRole("button", { name: "Account menu" }).click();
  await expect(
    page.getByRole("menuitem", { name: "Manage connections" }),
  ).toHaveCount(0);
  await expect(page.getByRole("menuitem", { name: "Sign out" })).toBeVisible();
  expect(errors).toEqual([]);
});
