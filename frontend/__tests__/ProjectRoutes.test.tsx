// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
const mocks = vi.hoisted(() => ({
  getUser: vi.fn(),
  allowedOrigin: vi.fn(),
  repositories: vi.fn(),
  query: vi.fn(),
}));
vi.mock("@/lib/auth/session", () => ({
  getUser: mocks.getUser,
  allowedOrigin: mocks.allowedOrigin,
}));
vi.mock("@/lib/auth/oauth", () => ({ repositories: mocks.repositories }));
vi.mock("@/lib/auth/store", () => ({ query: mocks.query }));
import { GET, PATCH } from "@/app/api/projects/[owner]/[repo]/route";
const context = { params: Promise.resolve({ owner: "acme", repo: "app" }) };
function request(body: unknown = { automatic_reviews: false }) {
  return new NextRequest("http://localhost:3000/api/projects/acme/app", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}
beforeEach(() => {
  vi.clearAllMocks();
  mocks.getUser.mockResolvedValue({ id: "alice" });
  mocks.allowedOrigin.mockReturnValue(true);
  mocks.repositories.mockResolvedValue([
    { name: "acme/app", installation_id: 7, can_configure: true },
  ]);
  mocks.query.mockResolvedValue({ rows: [] });
});
describe("project settings boundaries", () => {
  it("requires a session and rejects cross-origin mutations", async () => {
    mocks.getUser.mockResolvedValue(null);
    expect((await GET(request(), context)).status).toBe(401);
    mocks.allowedOrigin.mockReturnValue(false);
    expect((await PATCH(request(), context)).status).toBe(403);
    expect(mocks.query).not.toHaveBeenCalled();
  });
  it("rejects unknown repositories, read-only access, and invalid settings", async () => {
    mocks.repositories.mockResolvedValue([]);
    expect((await PATCH(request(), context)).status).toBe(404);
    mocks.repositories.mockResolvedValue([
      { name: "acme/app", installation_id: 7, can_configure: false },
    ]);
    expect((await PATCH(request(), context)).status).toBe(403);
    expect(
      (await PATCH(request({ automatic_reviews: "false" }), context)).status,
    ).toBe(400);
    expect(mocks.query).not.toHaveBeenCalled();
  });
  it("binds writes to the verified installation and returns persisted values", async () => {
    expect((await PATCH(request(), context)).status).toBe(200);
    expect(mocks.query).toHaveBeenCalledWith(
      expect.stringContaining("INSERT INTO project_settings"),
      [7, "acme/app", false],
    );
    mocks.query.mockResolvedValue({ rows: [{ automatic_reviews: false }] });
    expect(await (await GET(request(), context)).json()).toMatchObject({
      automatic_reviews: false,
      installation_id: 7,
    });
  });
});
