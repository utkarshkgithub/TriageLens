"use client";
import { toast } from "sonner";
import { SiGithub, SiGitlab, SiBitbucket } from "react-icons/si";
import { useEffect, useState } from "react";
import {
  LuGitBranch as GitBranch,
  LuLink2 as Link2,
  LuLockKeyhole as LockKeyhole,
  LuRefreshCw as RefreshCw,
} from "react-icons/lu";
import { PixelMark } from "./PixelMark";
import { Button, buttonVariants } from "./ui/button";
import { Skeleton } from "./ui/skeleton";
import { Badge } from "./ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "./ui/select";
import type { Connection, GitHubInstallation } from "@/lib/auth/store";
const definitions = [
  {
    id: "github",
    name: "GitHub",
    description:
      "Connect your GitHub account to link your GitHub App installations.",
    permissions:
      "Profile access and verification for repositories where the TriageLens GitHub App is installed.",
  },
  {
    id: "gitlab",
    name: "GitLab",
    description: "Connect GitLab.com and browse projects you belong to.",
    permissions:
      "Read-only profile, API, and repository access. Automated merge request reviews are not available yet.",
  },
  {
    id: "bitbucket",
    name: "Bitbucket",
    description: "Connect Bitbucket Cloud and browse your repositories.",
    permissions:
      "Permissions follow your OAuth consumer configuration. Automated PR reviews are not available yet.",
  },
];
export function Connections({
  initial,
  initialInstallations = [],
  appSlug = "",
  providers,
  message,
  messageType = "info",
}: {
  initial: Connection[];
  initialInstallations?: GitHubInstallation[];
  appSlug?: string;
  providers: Record<string, boolean>;
  message?: string;
  messageType?: "success" | "error" | "info";
}) {
  useEffect(() => {
    if (message) toast[messageType](message, { id: "connection-result" });
  }, [message, messageType]);
  const [items, setItems] = useState(initial);
  const [installations, setInstallations] =
    useState<GitHubInstallation[]>(initialInstallations);
  const [syncingInstalls, setSyncingInstalls] = useState(false);
  const [selected, setSelected] = useState(initial[0]?.provider || "github");
  const [repos, setRepos] = useState<
    { id: string; name: string; private: boolean }[]
  >([]);
  const [loading, setLoading] = useState(initial.length > 0);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState("");
  const connected = items.some((i) => i.provider === selected);
  useEffect(() => {
    const controller = new AbortController();
    if (!connected) return;
    let active = true;
    fetch(`/api/auth/repositories/${selected}`, { signal: controller.signal })
      .then(async (r) => {
        const data = await r.json();
        if (!r.ok)
          throw new Error(data.error || "Could not load repositories.");
        return data;
      })
      .then((data) => {
        if (active) setRepos(data.items);
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [selected, connected, revision]);
  async function disconnect(provider: string) {
    setBusy(provider);
    setError("");
    try {
      const response = await fetch(`/api/auth/disconnect/${provider}`, {
        method: "POST",
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      setItems(data.connections);
      toast.success("Account disconnected");
      if (provider === "github") setInstallations([]);
      if (selected === provider) {
        setRepos([]);
        setLoading(false);
      }
    } catch (e) {
      const message = e instanceof Error ? e.message : "Could not disconnect.";
      setError(message);
      toast.error("Could not disconnect account", { description: message });
    } finally {
      setBusy("");
    }
  }
  async function syncInstallations() {
    setSyncingInstalls(true);
    setError("");
    try {
      const response = await fetch("/api/auth/installations/sync", {
        method: "POST",
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      setInstallations(data.items);
      toast.success("GitHub installations synced");
      if (selected === "github") {
        setLoading(true);
        setRepos([]);
        setRevision((n) => n + 1);
      }
    } catch (e) {
      const message =
        e instanceof Error
          ? e.message
          : "Could not sync GitHub App installations.";
      setError(message);
      toast.error("Could not sync installations", { description: message });
    } finally {
      setSyncingInstalls(false);
    }
  }
  async function unlinkInstall(installationId: number) {
    setBusy(`install:${installationId}`);
    setError("");
    try {
      const response = await fetch("/api/auth/installations/unlink", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ installation_id: installationId }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      setInstallations(data.items);
      toast.success("Installation unlinked");
      if (selected === "github") {
        setLoading(true);
        setRepos([]);
        setRevision((n) => n + 1);
      }
    } catch (e) {
      const message =
        e instanceof Error ? e.message : "Could not unlink installation.";
      setError(message);
      toast.error("Could not unlink installation", { description: message });
    } finally {
      setBusy("");
    }
  }
  return (
    <>
      <main className="main-content">
        <div className="page-heading">
          <div>
            <h1>Connections</h1>
            <p>
              Authorize your accounts. Keep repository access under your
              control.
            </p>
          </div>
          <Badge variant="outline">{items.length} connected</Badge>
        </div>
        {message && (
          <div className="connection-notice" role="status">
            {message}
          </div>
        )}
        {error && (
          <div className="form-error" role="alert">
            {error}
          </div>
        )}
        <div className="provider-grid">
          {definitions.map((provider) => {
            const account = items.find((i) => i.provider === provider.id);
            return (
              <section className="provider-card" key={provider.id}>
                <div className="provider-card-top">
                  <span className={`provider-icon ${provider.id}`}>
                    {provider.id === "github" ? (
                      <SiGithub size={24} />
                    ) : provider.id === "gitlab" ? (
                      <SiGitlab size={24} />
                    ) : (
                      <SiBitbucket size={24} />
                    )}
                  </span>
                  <div>
                    <h2>{provider.name}</h2>
                    <span
                      className={
                        account ? "connected-label" : "disconnected-label"
                      }
                    >
                      {account
                        ? `Connected as ${account.account}`
                        : "Not connected"}
                    </span>
                  </div>
                </div>
                <p>{provider.description}</p>
                <details className="provider-permissions">
                  <summary>Access & capabilities</summary>
                  <p>{provider.permissions}</p>
                </details>
                <div className="provider-card-actions">
                  {account ? (
                    <Button
                      variant="outline"
                      disabled={busy === provider.id}
                      onClick={() => disconnect(provider.id)}
                    >
                      {busy === provider.id ? "Disconnecting..." : "Disconnect"}
                    </Button>
                  ) : (
                    <form
                      method="post"
                      action={`/api/auth/connect/${provider.id}`}
                    >
                      <Button
                        type="submit"
                        className="connect-button"
                        disabled={!providers[provider.id]}
                      >
                        <Link2 size={14} /> Connect {provider.name}
                      </Button>
                    </form>
                  )}
                  {!providers[provider.id] && (
                    <span className="setup-label">OAuth setup required</span>
                  )}
                </div>
              </section>
            );
          })}
        </div>
        <section className="repository-browser surface">
          <div className="list-heading">
            <h2>GitHub App installations</h2>
            <div className="list-tools">
              {appSlug && (
                <a
                  className={buttonVariants({ variant: "outline", size: "sm" })}
                  href={`https://github.com/apps/${encodeURIComponent(appSlug)}/installations/new`}
                  target="_blank"
                  rel="noreferrer"
                >
                  <Link2 size={14} /> Install on repositories
                </a>
              )}
              <Button
                variant="outline"
                size="sm"
                disabled={
                  syncingInstalls || !items.some((i) => i.provider === "github")
                }
                onClick={syncInstallations}
              >
                <RefreshCw size={14} />{" "}
                {syncingInstalls ? "Syncing..." : "Sync from GitHub"}
              </Button>
            </div>
          </div>
          {installations.length ? (
            <div className="repo-list">
              {installations.map((inst) => (
                <div className="repository-item" key={inst.installation_id}>
                  <SiGithub size={16} />
                  <strong>
                    {inst.account_login || `#${inst.installation_id}`}
                  </strong>
                  <Badge variant="outline">{inst.account_type}</Badge>
                  <Badge variant="outline">{inst.status}</Badge>
                  <Badge variant="outline">
                    {inst.daily_count}/{inst.daily_limit} today
                  </Badge>
                  <a
                    className={buttonVariants({
                      variant: "outline",
                      size: "sm",
                    })}
                    href={
                      inst.account_type === "Organization" && inst.account_login
                        ? `https://github.com/organizations/${encodeURIComponent(inst.account_login)}/settings/installations/${inst.installation_id}`
                        : `https://github.com/settings/installations/${inst.installation_id}`
                    }
                    target="_blank"
                    rel="noreferrer"
                  >
                    Select repos
                  </a>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy === `install:${inst.installation_id}`}
                    onClick={() => unlinkInstall(inst.installation_id)}
                  >
                    Unlink
                  </Button>
                </div>
              ))}
            </div>
          ) : (
            <div className="empty-state">
              <PixelMark mascot className="empty-mascot" />
              <h3>No GitHub App installations linked</h3>
              <p>
                Connect GitHub above, install the GitHub App on your
                repositories, and click Sync from GitHub to enable automated PR
                reviews.
              </p>
            </div>
          )}
        </section>
        <section className="repository-browser surface">
          <div className="list-heading">
            <h2>Repositories</h2>
            <div className="list-tools">
              <Select
                value={selected}
                onValueChange={(value) => {
                  if (value && value !== selected) {
                    setSelected(value);
                    setLoading(items.some((item) => item.provider === value));
                    setError("");
                    setRepos([]);
                  }
                }}
              >
                <SelectTrigger aria-label="Repository provider">
                  <SelectValue>
                    {definitions.find((p) => p.id === selected)?.name}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {definitions.map((p) => (
                    <SelectItem key={p.id} value={p.id}>
                      {p.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button
                variant="outline"
                aria-label="Refresh repositories"
                disabled={!connected || loading}
                onClick={() => {
                  setLoading(true);
                  setError("");
                  setRepos([]);
                  setRevision((n) => n + 1);
                }}
              >
                <RefreshCw size={14} />
              </Button>
            </div>
          </div>
          {!connected ? (
            <div className="empty-state">
              <PixelMark mascot className="empty-mascot" />
              <h3>No repositories connected</h3>
              <p>
                Connect {definitions.find((p) => p.id === selected)?.name} above
                to load repositories you can access.
              </p>
            </div>
          ) : loading ? (
            <div
              className="skeleton-repositories"
              role="status"
              aria-label="Loading repositories"
            >
              {[0, 1, 2].map((n) => (
                <Skeleton className="mt-4 h-10 w-full" key={n} />
              ))}
            </div>
          ) : repos.length ? (
            <>
              <div className="repo-list">
                {repos.map((repo) => (
                  <div className="repository-item" key={repo.id}>
                    <GitBranch size={16} />
                    <strong>{repo.name}</strong>
                    <Badge variant="outline">
                      {repo.private ? "Private" : "Public"}
                    </Badge>
                  </div>
                ))}
              </div>
              <p className="repository-note">
                {selected === "github"
                  ? "Showing only repositories enabled in your linked GitHub App installations."
                  : "Showing up to 30 recently updated repositories. Connecting an account does not install webhooks or enable automated reviews."}
              </p>
            </>
          ) : (
            <div className="empty-state">
              <PixelMark mascot className="empty-mascot" />
              <h3>
                {error
                  ? "Repositories could not be loaded"
                  : selected === "github" &&
                      !installations.some((i) => i.status === "active")
                    ? "No repositories enabled for review yet"
                    : "No accessible repositories"}
              </h3>
              <p>
                {error
                  ? "Retry or reconnect your provider account."
                  : selected === "github" &&
                      !installations.some((i) => i.status === "active")
                    ? "Install the GitHub App on your chosen repositories above, then click Sync from GitHub."
                    : "Check the permissions granted to TriageLens in your provider settings."}
              </p>
            </div>
          )}
        </section>
        <div className="connection-security">
          <LockKeyhole size={16} />
          <p>
            Tokens are encrypted on the server. Disconnecting removes
            TriageLens’s stored credentials. Revoke the app in your provider’s
            settings to remove the authorization there.
          </p>
        </div>
      </main>
    </>
  );
}
