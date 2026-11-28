import { query } from "@/lib/auth/store";
import { getUser } from "@/lib/auth/session";
import { type NextRequest } from "next/server";
import { listInstallations, repositories } from "@/lib/auth/oauth";
export async function GET(request: NextRequest) {
  const user = await getUser();
  if (!user)
    return Response.json({ error: "Sign in required" }, { status: 401 });
  try {
    const [installations, clock] = await Promise.all([
      listInstallations(user.id),
      query<{ resets_at: Date }>(
        "SELECT (CURRENT_DATE + 1)::timestamptz AS resets_at",
      ),
    ]);
    const projects =
      request.nextUrl.searchParams.get("repositories") === "true"
        ? installations.some((installation) => installation.status === "active")
          ? await repositories(user.id, "github")
          : []
        : undefined;
    return Response.json(
      { installations, projects, usage_reset_at: clock.rows[0].resets_at },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch {
    return Response.json(
      {
        error:
          "Workspace data is unavailable. Check your connection and try again.",
      },
      { status: 503 },
    );
  }
}
