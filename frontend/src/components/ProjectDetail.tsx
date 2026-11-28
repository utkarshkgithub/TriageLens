"use client";
import { toast } from "sonner";
import { useEffect, useState } from "react";
import Link from "next/link";
import {
  LuArrowLeft,
  LuExternalLink,
  LuFolderGit2,
  LuCheck,
} from "react-icons/lu";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";
import { Switch } from "./ui/switch";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "./ui/tabs";
import { Skeleton } from "./ui/skeleton";
import {
  WorkspacePanel,
  SettingsRow,
  ResourceError,
} from "./WorkspacePrimitives";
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
  const reload = () => {
    setLoading(true);
    setRevision((value) => value + 1);
  };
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
    toast.loading("Saving project settings…", {
      id: `project-settings:${path}`,
    });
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
      toast.success("Project settings saved", {
        id: `project-settings:${path}`,
      });
    } catch (error) {
      const message =
        error instanceof Error
          ? error.message
          : "Could not save settings. Your changes are still here.";
      setError(message);
      toast.error("Settings were not saved", {
        id: `project-settings:${path}`,
        description: message,
      });
    } finally {
      setSaving(false);
    }
  }
  const name = project?.name || `${owner}/${repo}`;
  const dirty = project !== null && enabled !== project.automatic_reviews;
  return (
    <main className="main-content workspace-page">
      <Link href="/dashboard" className="back-link">
        <LuArrowLeft size={14} /> All projects
      </Link>
      <div className="page-heading">
        <div className="min-w-0">
          <h1 className="wrap-anywhere">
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
        <ResourceError
          message={error}
          retry={project ? () => void save() : reload}
        />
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
              <div className="workspace-stack">
                <WorkspacePanel
                  title="Project information"
                  description="Repository access and automatic review behavior."
                  footer={
                    <a
                      className="inline-flex items-center gap-2 text-sm text-primary hover:underline"
                      href={`https://github.com/${name}`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      View repository on GitHub <LuExternalLink size={14} />
                    </a>
                  }
                >
                  <SettingsRow label="Automatic reviews">
                    <Badge variant="outline">
                      {project.automatic_reviews ? "Enabled" : "Paused"}
                    </Badge>
                  </SettingsRow>
                  <SettingsRow label="GitHub App installation">
                    #{project.installation_id}
                  </SettingsRow>
                  <SettingsRow label="Review triggers">
                    Opened, synchronized, and reopened pull requests
                  </SettingsRow>
                </WorkspacePanel>
                <ActivityPanel mode="project" repo={name} />
              </div>
            </TabsContent>
            <TabsContent value="settings">
              <div className="workspace-stack">
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void save();
                  }}
                >
                  <WorkspacePanel
                    title="Automatic reviews"
                    description="Changes apply to everyone sharing this repository's GitHub App installation."
                    footer={
                      <div className="settings-savebar">
                        <div
                          className="text-xs text-muted-foreground"
                          role="status"
                        >
                          {notice ? (
                            <span className="inline-flex items-center gap-1.5 text-foreground">
                              <LuCheck />
                              {notice}
                            </span>
                          ) : dirty ? (
                            "You have unsaved changes"
                          ) : (
                            "All changes saved"
                          )}
                        </div>
                        <div className="flex items-center gap-2">
                          <Button
                            type="button"
                            variant="outline"
                            disabled={saving || !dirty}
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
                              saving || !project.can_configure || !dirty
                            }
                          >
                            {saving ? "Saving…" : "Save changes"}
                          </Button>
                        </div>
                      </div>
                    }
                  >
                    {!project.can_configure && (
                      <div className="readonly-notice">
                        <Badge variant="outline">Read only</Badge>
                        <p>
                          Repository admin or maintain permission is required to
                          change review settings.
                        </p>
                      </div>
                    )}
                    <SettingsRow
                      label={
                        <label htmlFor="automatic-reviews">
                          Review new pull request events
                        </label>
                      }
                      description="Pausing skips future events without consuming quota. Reviews already in the queue can finish."
                    >
                      <Switch
                        id="automatic-reviews"
                        aria-label="Review new pull request events"
                        checked={enabled}
                        disabled={saving || !project.can_configure}
                        onCheckedChange={(checked) => {
                          setEnabled(checked);
                          setNotice("");
                        }}
                      />
                    </SettingsRow>
                  </WorkspacePanel>
                </form>
                <WorkspacePanel
                  title="Review behavior"
                  description="Shared policies keep publication confidence and merge decisions predictable."
                >
                  <SettingsRow
                    label="Review depth"
                    description="Selected automatically from change size and critical paths."
                  >
                    Quick, standard, or deep
                  </SettingsRow>
                  <SettingsRow label="Inline confidence threshold">
                    80–100 confidence
                  </SettingsRow>
                  <SettingsRow label="Lower-confidence findings">
                    50–79 logged only; below 50 suppressed
                  </SettingsRow>
                  <SettingsRow label="Checks and approvals">
                    Neutral checks. Your team decides what ships.
                  </SettingsRow>
                </WorkspacePanel>
                <WorkspacePanel
                  title="Repository instructions"
                  description="Commit REVIEW.md at the repository root to define explicit review rules. CLAUDE.md is the fallback. Rules are read from the PR head commit."
                >
                  <a
                    className="inline-flex items-center gap-2 text-sm text-primary hover:underline"
                    href={`https://github.com/${name}/find/HEAD`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Find repository rules on GitHub <LuExternalLink size={14} />
                  </a>
                </WorkspacePanel>
              </div>
            </TabsContent>
          </Tabs>
        )
      )}
    </main>
  );
}
