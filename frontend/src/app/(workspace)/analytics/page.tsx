import { Suspense } from "react";
import { requireUser } from "@/lib/auth/session";
import { PageSkeleton } from "@/components/PageSkeleton";
import { WorkspaceActivity } from "@/components/WorkspaceActivity";
export default function Page() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <Content />
    </Suspense>
  );
}
async function Content() {
  await requireUser();
  return <WorkspaceActivity mode="analytics" />;
}
