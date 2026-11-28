import { Suspense } from "react";
import { requireUser } from "@/lib/auth/session";
import type { Metadata } from "next";
import { AppShell } from "@/components/AppShell";
export const metadata: Metadata = {
  title: "Workspace",
  robots: { index: false, follow: false },
};

export default function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <Suspense fallback={<div role="status">Loading workspace…</div>}>
      <AuthorizedWorkspace>{children}</AuthorizedWorkspace>
    </Suspense>
  );
}
async function AuthorizedWorkspace({
  children,
}: {
  children: React.ReactNode;
}) {
  await requireUser();
  return <AppShell>{children}</AppShell>;
}
