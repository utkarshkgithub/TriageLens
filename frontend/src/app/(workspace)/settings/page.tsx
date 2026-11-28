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
    <main className="main-content">
      <div className="page-heading">
        <div>
          <h1>Settings</h1>
          <p>Account, appearance, and repository review configuration.</p>
        </div>
      </div>
      <section className="surface settings-panel">
        <h2>Account & appearance</h2>
        <dl className="settings-facts">
          <div>
            <dt>Signed in as</dt>
            <dd>
              {user.name}
              {user.email && ` · ${user.email}`}
            </dd>
          </div>
          <div>
            <dt>Identity provider</dt>
            <dd>{user.provider}</dd>
          </div>
          <div>
            <dt>Theme</dt>
            <dd>
              <ThemeToggle />
            </dd>
          </div>
        </dl>
        <Link className="back-link" href="/connections">
          Manage connected accounts
        </Link>
      </section>
      <section className="surface settings-panel">
        <h2>Project configuration</h2>
        <p className="fine-print">
          Select a project below to view its information, review history, and
          automatic review settings. Changes apply to everyone sharing that
          installation.
        </p>
      </section>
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
