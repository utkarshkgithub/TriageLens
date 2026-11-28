import { Suspense } from "react";
import Link from "next/link";
import { requireUser } from "@/lib/auth/session";
import {
  availableProviders,
  connections,
  listInstallations,
} from "@/lib/auth/oauth";
import { PageSkeleton } from "@/components/PageSkeleton";
import { AddProject } from "@/components/AddProject";
import { WorkspacePanel, SettingsRow } from "@/components/WorkspacePrimitives";
import { ThemeToggle } from "@/components/ThemeToggle";
export default function Page() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <Content />
    </Suspense>
  );
}
async function Content() {
  const user = await requireUser();
  const [linked, installations] = await Promise.all([
    connections(user.id),
    listInstallations(user.id),
  ]);
  return (
    <main className="main-content workspace-page workspace-stack">
      <div className="page-heading">
        <div>
          <h1>Settings</h1>
          <p>Account, appearance, and repository review configuration.</p>
        </div>
      </div>
      <WorkspacePanel
        title="Account & appearance"
        description="Your workspace identity and display preferences."
        footer={
          <Link
            className="text-sm text-primary hover:underline"
            href="/connections"
          >
            Manage connected accounts
          </Link>
        }
      >
        <SettingsRow label="Signed in as">
          <span className="block">{user.name}</span>
          {user.email && (
            <span className="mt-1 block text-muted-foreground">
              {user.email}
            </span>
          )}
        </SettingsRow>
        <SettingsRow label="Identity provider">{user.provider}</SettingsRow>
        <SettingsRow
          label="Theme"
          description="Choose light, dark, or your system preference."
        >
          <ThemeToggle />
        </SettingsRow>
      </WorkspacePanel>
      <div className="workspace-section-heading">
        <h2>Project configuration</h2>
        <p>
          Select a project to inspect its information, review history, and
          automatic review settings.
        </p>
      </div>
      <AddProject
        githubConnected={linked.some(
          (connection) => connection.provider === "github",
        )}
        githubEnabled={availableProviders().github}
        appSlug={process.env.GITHUB_APP_SLUG || "triagelenspr"}
        installations={installations}
      />
    </main>
  );
}
