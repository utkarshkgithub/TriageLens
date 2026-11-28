// @vitest-environment node
import type { ReactElement } from "react";
import { beforeEach, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({
  requireUser: vi.fn(),
  canAccessReview: vi.fn(),
  notFound: vi.fn(),
}));
vi.mock("@/lib/auth/session", () => ({ requireUser: mocks.requireUser }));
vi.mock("@/lib/auth/review-access", () => ({
  canAccessReview: mocks.canAccessReview,
}));
vi.mock("next/navigation", () => ({ notFound: mocks.notFound }));
vi.mock("@/components/Dashboard", () => ({ Dashboard: () => null }));
import ReviewPage from "@/app/(workspace)/reviews/[id]/page";
async function renderGate(id: string) {
  const page = ReviewPage({
    params: Promise.resolve({ id }),
    searchParams: Promise.resolve({}),
  });
  const child = page.props.children as ReactElement<{
    params: Promise<{ id: string }>;
  }>;
  return (child.type as (props: typeof child.props) => Promise<ReactElement>)(
    child.props,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  mocks.requireUser.mockResolvedValue({ id: "alice" });
  mocks.notFound.mockImplementation(() => {
    throw new Error("NOT_FOUND");
  });
});
it("blocks a foreign direct URL before constructing the review view", async () => {
  mocks.canAccessReview.mockResolvedValue(false);
  await expect(renderGate("bob-review")).rejects.toThrow("NOT_FOUND");
  expect(mocks.canAccessReview).toHaveBeenCalledWith("alice", "bob-review");
});
it("renders a review only after server-side ownership verification", async () => {
  mocks.canAccessReview.mockResolvedValue(true);
  expect((await renderGate("own-review")).props).toMatchObject({
    reviewId: "own-review",
  });
  expect(mocks.notFound).not.toHaveBeenCalled();
});
it("stops before ownership lookup when the session is missing", async () => {
  mocks.requireUser.mockRejectedValue(new Error("SIGN_IN_REQUIRED"));
  await expect(renderGate("bob-review")).rejects.toThrow("SIGN_IN_REQUIRED");
  expect(mocks.canAccessReview).not.toHaveBeenCalled();
});
it("does not render a review when repository verification fails", async () => {
  mocks.canAccessReview.mockRejectedValue(new Error("GitHub unavailable"));
  await expect(renderGate("own-review")).rejects.toThrow("GitHub unavailable");
});
