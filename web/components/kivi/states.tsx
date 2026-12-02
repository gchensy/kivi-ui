"use client";

import { RiErrorWarningLine, RiRefreshLine } from "@remixicon/react";

import { Button } from "@/components/base/buttons/button";
import { Skeleton as BoardSkeleton } from "@/components/base/skeleton/skeleton";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { cx } from "@/utils/cx";

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("animate-pulse rounded-2xl bg-background-secondary-default", className)} aria-hidden />;
}

/** Breadcrumb, title, meta line and action buttons, as PageHeader lays them out. */
function HeaderSkeleton({ actions = true }: { actions?: boolean }) {
  return (
    <div className="flex flex-col gap-2">
      <Line className="ms-1 h-4 w-56" />
      <div className="flex flex-wrap items-end justify-between gap-3 px-1">
        <div className="flex flex-col gap-2">
          <Line className="h-7 w-72 max-w-full" />
          <Line className="h-4 w-96 max-w-full" />
        </div>
        {actions && (
          <div className="flex gap-2.5">
            <Line className="h-9 w-24 rounded-xl" />
            <Line className="h-9 w-28 rounded-xl" />
          </div>
        )}
      </div>
    </div>
  );
}

/** A panel surface with a title and placeholder rows. */
function PanelSkeleton({ rows, className }: { rows: number; className?: string }) {
  return (
    <div className={cx("flex flex-col gap-4 rounded-2xl bg-background-secondary-default p-4", className)}>
      <div className="flex flex-col gap-2">
        <Line className="h-5 w-40" />
        <Line className="h-3.5 w-64 max-w-full" />
      </div>
      <div className="flex flex-col gap-2 rounded-xl bg-background-primary-default p-3">
        {Array.from({ length: rows }, (_, i) => (
          <Line key={i} className={cx("h-4", i % 3 === 2 ? "w-3/5" : "w-full")} />
        ))}
      </div>
    </div>
  );
}

function Line({ className }: { className?: string }) {
  return <BoardSkeleton shape="text" className={className} />;
}

/**
 * Placeholder layout while a page's first data arrives, shaped like the page
 * it stands in for: `overview` for the tile-and-chart dashboards, `detail`
 * for a record's page (header, then its panels).
 */
export function PageSkeleton({ variant = "overview" }: { variant?: "overview" | "detail" }) {
  const { t } = useI18n();
  if (variant === "detail") {
    return (
      <div className="flex flex-col gap-4" role="status" aria-label={t("common.loading")}>
        <HeaderSkeleton />
        <PanelSkeleton rows={6} />
        <PanelSkeleton rows={4} />
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4" role="status" aria-label={t("common.loading")}>
      <HeaderSkeleton actions={false} />
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-6">
        {Array.from({ length: 6 }, (_, i) => (
          <Skeleton key={i} className="h-[172px]" />
        ))}
      </div>
      <div className="grid gap-4 xl:grid-cols-3">
        <Skeleton className="h-[360px] xl:col-span-2" />
        <Skeleton className="h-[360px]" />
      </div>
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const i18n = useI18n();
  return (
    <div className="flex flex-col items-center justify-center gap-3 rounded-2xl bg-background-secondary-default px-6 py-16 text-center">
      <RiErrorWarningLine className="size-8 text-foreground-icon-tertiary" aria-hidden />
      <div className="flex flex-col gap-1">
        <p className="text-headline-medium text-text-primary">{i18n.t("common.loadFailed")}</p>
        <p className="text-body-regular text-text-secondary">{errorMessage(error, i18n.t)}</p>
      </div>
      {onRetry && (
        <Button variant="secondary" size="small" leadingIcon={RiRefreshLine} onClick={onRetry}>
          {i18n.t("common.retry")}
        </Button>
      )}
    </div>
  );
}
