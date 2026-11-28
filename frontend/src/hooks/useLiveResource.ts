"use client";
import { useCallback, useEffect, useState } from "react";

type Snapshot<T> = {
  path: string | null;
  revision: number;
  data: T | null;
  error: string;
  updatedAt: Date | null;
};

/** Refresh visible workspaces without retaining requests or stale responses across route changes. */
export function useLiveResource<T>(path: string | null, intervalMs = 30_000) {
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<Snapshot<T>>({
    path,
    revision: -1,
    data: null,
    error: "",
    updatedAt: null,
  });
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    fetch(path, { signal: controller.signal, cache: "no-store" })
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok)
          throw new Error(
            typeof data.detail === "string"
              ? data.detail
              : data.error || "Could not load workspace data. Try again.",
          );
        if (!controller.signal.aborted)
          setSnapshot({
            path,
            revision,
            data,
            error: "",
            updatedAt: new Date(),
          });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted)
          setSnapshot((current) => ({
            path,
            revision,
            data: current.path === path ? current.data : null,
            updatedAt: current.path === path ? current.updatedAt : null,
            error:
              error instanceof Error
                ? error.message
                : "Could not refresh workspace data.",
          }));
      });
    return () => controller.abort();
  }, [path, revision]);
  useEffect(() => {
    if (!path) return;
    const whenVisible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    const timer =
      intervalMs > 0 ? window.setInterval(whenVisible, intervalMs) : null;
    window.addEventListener("focus", whenVisible);
    document.addEventListener("visibilitychange", whenVisible);
    return () => {
      if (timer !== null) window.clearInterval(timer);
      window.removeEventListener("focus", whenVisible);
      document.removeEventListener("visibilitychange", whenVisible);
    };
  }, [path, intervalMs, refresh]);
  const samePath = snapshot.path === path;
  const refreshing =
    path !== null && (!samePath || snapshot.revision !== revision);
  const data = samePath ? snapshot.data : null;
  return {
    data,
    error: samePath && !refreshing ? snapshot.error : "",
    loading: refreshing && data === null,
    refreshing,
    updatedAt: samePath ? snapshot.updatedAt : null,
    refresh,
  };
}
