"use client";
import { useSyncExternalStore, type CSSProperties } from "react";
import { Toaster as Sonner, type ToasterProps } from "sonner";
import {
  LuCircleCheck,
  LuCircleAlert,
  LuTriangleAlert,
  LuInfo,
  LuLoaderCircle,
} from "react-icons/lu";

function subscribe(listener: () => void) {
  const observer = new MutationObserver(listener);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["class"],
  });
  return () => observer.disconnect();
}
function currentTheme() {
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
}
export function Toaster(props: ToasterProps) {
  const theme = useSyncExternalStore(
    subscribe,
    currentTheme,
    () => "dark" as const,
  );
  return (
    <Sonner
      theme={theme}
      className="toaster group"
      position="bottom-right"
      closeButton
      visibleToasts={3}
      icons={{
        success: <LuCircleCheck className="size-4 text-[var(--positive)]" />,
        error: <LuCircleAlert className="size-4 text-[var(--negative)]" />,
        warning: <LuTriangleAlert className="size-4 text-[var(--warning)]" />,
        info: <LuInfo className="size-4" />,
        loading: <LuLoaderCircle className="size-4 animate-spin" />,
      }}
      style={
        {
          "--normal-bg": "var(--popover)",
          "--normal-text": "var(--popover-foreground)",
          "--normal-border": "var(--border)",
          "--border-radius": "var(--radius)",
        } as CSSProperties
      }
      toastOptions={{
        duration: 5000,
        classNames: {
          toast: "font-sans",
          description: "!text-muted-foreground",
          actionButton: "!bg-primary !text-primary-foreground",
          cancelButton: "!bg-muted !text-muted-foreground",
        },
      }}
      {...props}
    />
  );
}
