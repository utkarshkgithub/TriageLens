import type { ReactNode } from "react";
import {
  Card,
  CardHeader,
  CardTitle,
  CardDescription,
  CardAction,
  CardContent,
  CardFooter,
} from "./ui/card";
import { Button } from "./ui/button";
import { LuTriangleAlert, LuInbox } from "react-icons/lu";
import { cn } from "@/lib/utils";

export function WorkspacePanel({
  title,
  description,
  action,
  children,
  footer,
  className,
  contentClassName,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  contentClassName?: string;
}) {
  return (
    <Card
      className={cn(
        "workspace-panel gap-0 rounded-lg border border-border py-0 shadow-none ring-0",
        className,
      )}
    >
      <CardHeader className="gap-2 p-5 sm:p-6">
        <CardTitle>
          <h2>{title}</h2>
        </CardTitle>
        {description && (
          <CardDescription className="max-w-2xl leading-relaxed">
            {description}
          </CardDescription>
        )}
        {action && <CardAction>{action}</CardAction>}
      </CardHeader>
      <CardContent
        className={cn("px-5 pb-5 sm:px-6 sm:pb-6", contentClassName)}
      >
        {children}
      </CardContent>
      {footer && (
        <CardFooter className="flex-wrap gap-3 px-5 py-4 sm:px-6">
          {footer}
        </CardFooter>
      )}
    </Card>
  );
}
export function MetricCards({
  values,
}: {
  values: { label: string; value: string | number; note: string }[];
}) {
  return (
    <div className="workspace-metrics">
      {values.map((metric) => (
        <Card
          key={metric.label}
          className="gap-0 rounded-lg border border-border py-0 shadow-none ring-0"
        >
          <CardHeader className="p-5 pb-2">
            <CardDescription className="font-medium text-foreground">
              {metric.label}
            </CardDescription>
          </CardHeader>
          <CardContent className="px-5 pb-5">
            <p className="text-3xl leading-tight font-semibold tabular-nums tracking-tight">
              {metric.value}
            </p>
            <p className="mt-2 text-xs leading-relaxed text-muted-foreground">
              {metric.note}
            </p>
          </CardContent>
        </Card>
      ))}
    </div>
  );
}
export function ResourceError({
  message,
  retry,
  stale = false,
}: {
  message: string;
  retry: () => void;
  stale?: boolean;
}) {
  return (
    <div role="alert" className="workspace-error">
      <LuTriangleAlert size={17} className="shrink-0" />
      <div className="min-w-0 flex-1">
        <p>{message}</p>
        {stale && (
          <p className="mt-1 text-xs text-muted-foreground">
            Showing the last successful snapshot.
          </p>
        )}
      </div>
      <Button size="sm" variant="outline" onClick={retry}>
        Try again
      </Button>
    </div>
  );
}
export function WorkspaceEmpty({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="workspace-empty">
      <LuInbox size={26} className="text-muted-foreground" />
      <h3 className="font-medium">{title}</h3>
      <p className="max-w-md text-sm leading-relaxed text-muted-foreground">
        {description}
      </p>
      {action}
    </div>
  );
}
export function SettingsRow({
  label,
  description,
  children,
}: {
  label: ReactNode;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="workspace-setting">
      <div className="min-w-0">
        <div className="text-sm font-medium">{label}</div>
        {description && (
          <p className="mt-1.5 max-w-xl text-sm leading-relaxed text-muted-foreground">
            {description}
          </p>
        )}
      </div>
      <div className="workspace-setting-value">{children}</div>
    </div>
  );
}
