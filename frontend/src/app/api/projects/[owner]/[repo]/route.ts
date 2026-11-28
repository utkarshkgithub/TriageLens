import { NextRequest, NextResponse } from "next/server";
import { allowedOrigin, getUser } from "@/lib/auth/session";
import { repositories } from "@/lib/auth/oauth";
import { query } from "@/lib/auth/store";

const json = (data: unknown, status = 200) =>
  NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
type Context = { params: Promise<{ owner: string; repo: string }> };

async function projectFor(context: Context, userId: string) {
  const { owner, repo } = await context.params;
  const name = `${owner}/${repo}`.toLowerCase();
  const projects = await repositories(userId, "github");
  return projects.find((project) => project.name.toLowerCase() === name);
}

export async function GET(_request: NextRequest, context: Context) {
  const user = await getUser();
  if (!user) return json({ error: "Sign in required" }, 401);
  try {
    const project = await projectFor(context, user.id);
    if (!project || !("installation_id" in project))
      return json({ error: "Project not found or access removed." }, 404);
    const settings = await query<{ automatic_reviews: boolean }>(
      "SELECT automatic_reviews FROM project_settings WHERE installation_id=$1 AND repo_full_name=$2",
      [project.installation_id, project.name.toLowerCase()],
    );
    return json({
      ...project,
      automatic_reviews: settings.rows[0]?.automatic_reviews ?? true,
    });
  } catch {
    return json(
      {
        error:
          "Could not load project. Check your GitHub connection and retry.",
      },
      503,
    );
  }
}

export async function PATCH(request: NextRequest, context: Context) {
  if (!allowedOrigin(request))
    return json({ error: "Invalid request origin" }, 403);
  const user = await getUser();
  if (!user) return json({ error: "Sign in required" }, 401);
  const body = await request.json().catch(() => null);
  if (
    !body ||
    typeof body.automatic_reviews !== "boolean" ||
    Object.keys(body).some((key) => key !== "automatic_reviews")
  )
    return json({ error: "Provide automatic_reviews as a boolean." }, 400);
  try {
    const project = await projectFor(context, user.id);
    if (!project || !("installation_id" in project))
      return json({ error: "Project not found or access removed." }, 404);
    if (!("can_configure" in project) || !project.can_configure)
      return json(
        {
          error:
            "Repository admin or maintain permission is required to change review settings.",
        },
        403,
      );
    await query(
      `INSERT INTO project_settings (installation_id, repo_full_name, automatic_reviews)
       VALUES ($1,$2,$3) ON CONFLICT (installation_id,repo_full_name)
       DO UPDATE SET automatic_reviews=EXCLUDED.automatic_reviews, updated_at=now()`,
      [
        project.installation_id,
        project.name.toLowerCase(),
        body.automatic_reviews,
      ],
    );
    return json({ automatic_reviews: body.automatic_reviews });
  } catch {
    return json(
      {
        error:
          "Could not save project settings. Your changes have not been confirmed.",
      },
      503,
    );
  }
}
