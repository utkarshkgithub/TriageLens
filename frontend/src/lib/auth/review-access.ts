import "server-only";
import { connections, repositories } from "./oauth";
import { query } from "./store";

// This predicate deliberately matches the backend's independent storage policy.
const scope = `((r.owner_user_id=$1 AND r.installation_id IS NULL) OR EXISTS (
  SELECT 1 FROM user_repository_access a
  JOIN github_installations g ON g.installation_id=a.installation_id
  WHERE a.user_id=$1 AND g.status='active' AND a.installation_id=r.installation_id
    AND a.repo_full_name=lower(r.result->'bundle'->'context'->>'repo_full_name')))`;

export async function refreshReviewAccess(userId: string) {
  if (
    (await connections(userId)).some(
      (connection) => connection.provider === "github",
    )
  ) {
    try {
      await repositories(userId, "github");
    } catch (error) {
      await query("DELETE FROM user_repository_access WHERE user_id=$1", [
        userId,
      ]);
      throw error;
    }
  } else {
    await query("DELETE FROM user_repository_access WHERE user_id=$1", [
      userId,
    ]);
  }
}
export async function allowedReviewIds(userId: string, ids: string[]) {
  if (!ids.length) return new Set<string>();
  const result = await query<{ id: string }>(
    `SELECT r.id FROM reviews r WHERE r.id=ANY($2::text[]) AND ${scope}`,
    [userId, ids],
  );
  return new Set(result.rows.map((row) => row.id));
}
export async function canAccessReview(userId: string, id: string) {
  await refreshReviewAccess(userId);
  return (await allowedReviewIds(userId, [id])).has(id);
}
