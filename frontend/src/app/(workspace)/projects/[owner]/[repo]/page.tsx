import { Suspense } from "react";
import { requireUser } from "@/lib/auth/session";
import { PageSkeleton } from "@/components/PageSkeleton";
import { ProjectDetail } from "@/components/ProjectDetail";
export default function Page({
  params,
}: {
  params: Promise<{ owner: string; repo: string }>;
}) {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <Content params={params} />
    </Suspense>
  );
}
async function Content({
  params,
}: {
  params: Promise<{ owner: string; repo: string }>;
}) {
  await requireUser();
  const { owner, repo } = await params;
  return <ProjectDetail owner={owner} repo={repo} />;
}
