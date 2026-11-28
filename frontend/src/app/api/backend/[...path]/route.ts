import type { NextRequest } from "next/server";
import {
  allowedReviewIds,
  refreshReviewAccess,
} from "@/lib/auth/review-access";
import { getUser } from "@/lib/auth/session";

function denied(detail: string, status: number) {
  return Response.json(
    { detail },
    { status, headers: { "Cache-Control": "private, no-store" } },
  );
}

async function proxy(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  const user = await getUser();
  if (!user) return denied("Sign in required", 401);
  const { path } = await params;
  const route = path.join("/");
  const allowed =
    request.method === "GET" &&
    /^(reviews(?:\/[A-Za-z0-9_-]+)?|activity(?:\/calendar)?|telemetry\/summary)$/.test(
      route,
    );
  if (!allowed) return denied("Route not found", 404);
  const key = process.env.DASHBOARD_API_KEY || "";
  if (key.length < 32)
    return denied("Dashboard gateway authentication is not configured", 503);
  try {
    await refreshReviewAccess(user.id);
    if (
      path[0] === "reviews" &&
      path.length === 2 &&
      !(await allowedReviewIds(user.id, [path[1]])).has(path[1])
    )
      return denied("Review not found", 404);
  } catch {
    return denied(
      "Could not verify repository access. Reconnect GitHub and try again.",
      503,
    );
  }
  const base = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(
    /\/$/,
    "",
  );
  const target = new URL(`${base}/api/${route}`);
  for (const key of ["limit", "offset", "days", "repo"]) {
    const value = request.nextUrl.searchParams.get(key);
    if (value !== null) target.searchParams.set(key, value);
  }
  try {
    const response = await fetch(target, {
      method: request.method,
      headers: {
        "X-TriageLens-Key": key,
        "X-TriageLens-User": user.id,
      },
      cache: "no-store",
      signal: AbortSignal.timeout(180000),
    });
    const body = await response.text();
    if (response.ok) {
      const payload = JSON.parse(body);
      const ids: string[] =
        route === "reviews"
          ? payload.items.map((item: { id: string }) => item.id)
          : route === "activity"
            ? payload.map((item: { id: string }) => item.id)
            : path[0] === "reviews" && path.length === 2
              ? [payload.id]
              : [];
      const allowedIds = await allowedReviewIds(user.id, ids);
      if (
        ids.some((id) => typeof id !== "string" || !allowedIds.has(id)) ||
        (path[0] === "reviews" && path.length === 2 && payload.id !== path[1])
      )
        return denied("Review access could not be verified", 502);
    }
    return new Response(body, {
      status: response.status,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "private, no-store",
      },
    });
  } catch {
    return denied(
      "The review service is offline. Reconnect and try again.",
      503,
    );
  }
}
export { proxy as GET };
