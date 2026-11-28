"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { LuArrowLeft, LuExternalLink, LuFolderGit2 } from "react-icons/lu";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "./ui/tabs";
import { Skeleton } from "./ui/skeleton";
import { ActivityPanel } from "./WorkspaceActivity";

type Project = {
  name: string;
  private: boolean;
  installation_id: number;
  can_configure: boolean;
  automatic_reviews: boolean;
};
export function ProjectDetail({
  owner,
  repo,
}: {
  owner: string;
  repo: string;
}) {
  const [project, setProject] = useState<Project | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const path = `/api/projects/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
  useEffect(() => {
    const controller = new AbortController();
    fetch(path, { signal: controller.signal, cache: "no-store" })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        if (!controller.signal.aborted) {
          setProject(data);
          setEnabled(data.automatic_reviews);
          setError("");
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(error.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, revision]);
  async function save() {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const response = await fetch(path, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ automatic_reviews: enabled }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      setProject(
        (current) =>
          current && { ...current, automatic_reviews: data.automatic_reviews },
      );
      setNotice("Project settings saved.");
    } catch (error) {
      setError(
        error instanceof Error ? error.message : "Could not save settings.",
      );
    } finally {
      setSaving(false);
    }
  }
  const name = project?.name || `${owner}/${repo}`;
  return (
    <main className="main-content">
      <Link href="/dashboard" className="back-link">
        <LuArrowLeft size={14} /> All projects
      </Link>
      <div className="page-heading">
        <div>
          <h1>
            <LuFolderGit2 size={22} className="inline-icon" /> {name}
          </h1>
          <p>Repository activity and review configuration.</p>
        </div>
        {project && (
          <Badge variant="outline">
            {project.private ? "Private" : "Public"}
          </Badge>
        )}
      </div>
      {error && (
        <div role="alert" className="error-banner">
          {error}
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setLoading(true);
              setRevision((n) => n + 1);
            }}
          >
            Reload project
          </Button>
        </div>
      )}
      {loading ? (
        <Skeleton className="h-64 w-full" />
      ) : (
        project && (
          <Tabs className="workspace-tabs" defaultValue="overview">
            <TabsList variant="line">
              <TabsTrigger value="overview">Overview</TabsTrigger>
              <TabsTrigger value="settings">Review settings</TabsTrigger>
            </TabsList>
            <TabsContent value="overview">
              <div className="surface settings-panel">
                <h2>Project information</h2>
                <dl className="settings-facts">
                  <div>
                    <dt>Automatic reviews</dt>
                    <dd>{project.automatic_reviews ? "Enabled" : "Paused"}</dd>
                  </div>
                  <div>
                    <dt>GitHub App installation</dt>
                    <dd>#{project.installation_id}</dd>
                  </div>
                  <div>
                    <dt>Review triggers</dt>
                    <dd>Opened, synchronized, and reopened pull requests</dd>
                  </div>
                </dl>
                <a
                  className="back-link"
                  href={`https://github.com/${name}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  View repository on GitHub <LuExternalLink size={14} />
                </a>
              </div>
              <ActivityPanel mode="project" repo={name} />
            </TabsContent>
            <TabsContent value="settings">
              <form
                className="surface settings-panel"
                onSubmit={(event) => {
                  event.preventDefault();
                  void save();
                }}
              >
                <h2>Automatic reviews</h2>
                {!project.can_configure && (
                  <p className="fine-print">
                    Repository admin or maintain permission is required to
                    change these settings.
                  </p>
                )}
                <p className="fine-print">
                  Applies to this repository for everyone sharing this GitHub
                  App installation.
                </p>
                <label className="setting-row">
                  <span>
                    <strong>Review new pull request events</strong>
                    <small>
                      Pausing skips future events without consuming quota.
                      Already queued reviews can finish.
                    </small>
                  </span>
                  <input
                    type="checkbox"
                    role="switch"
                    checked={enabled}
                    disabled={saving || !project.can_configure}
                    onChange={(event) => {
                      setEnabled(event.target.checked);
                      setNotice("");
                    }}
                  />
                </label>
                <div className="settings-actions">
                  <Button
                    type="button"
                    variant="outline"
                    disabled={
                      saving ||
                      !project.can_configure ||
                      enabled === project.automatic_reviews
                    }
                    onClick={() => {
                      setEnabled(project.automatic_reviews);
                      setNotice("");
                    }}
                  >
                    Discard changes
                  </Button>
                  <Button
                    type="submit"
                    disabled={
                      saving ||
                      !project.can_configure ||
                      enabled === project.automatic_reviews
                    }
                  >
                    {saving ? "Saving…" : "Save changes"}
                  </Button>
                  <span role="status">{notice}</span>
                </div>
              </form>
              <section className="surface settings-panel">
                <h2>Review behavior</h2>
                <dl className="settings-facts">
                  <div>
                    <dt>Review depth</dt>
                    <dd>
                      Adaptive: quick, standard, or deep, based on changes and
                      critical paths
                    </dd>
                  </div>
                  <div>
                    <dt>Inline threshold</dt>
                    <dd>
                      80–100 confidence. 50–79 logged only; below 50 suppressed.
                    </dd>
                  </div>
                  <div>
                    <dt>Checks and approvals</dt>
                    <dd>
                      Neutral checks. Merge decisions stay with your team.
                    </dd>
                  </div>
                </dl>
                <h3>Repository instructions</h3>
                <p className="fine-print">
                  Commit REVIEW.md at the repository root to define explicit
                  rules. CLAUDE.md is the fallback. Rules are read from the PR
                  head commit.
                </p>
                <a
                  className="back-link"
                  href={`https://github.com/${name}/find/HEAD`}
                  target="_blank"
                  rel="noreferrer"
                >
                  Find repository rules on GitHub <LuExternalLink size={14} />
                </a>
              </section>
            </TabsContent>
          </Tabs>
        )
      )}
    </main>
  );
}
