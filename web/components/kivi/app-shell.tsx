"use client";

import { RiMenuLine, RiSearchLine } from "@remixicon/react";
import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { Breadcrumb, BreadcrumbItem } from "@/components/base/breadcrumb/breadcrumb";
import { IconButton } from "@/components/base/buttons/icon-button";
import { Toaster } from "@/components/base/toast/toast";
import { api, ApiError } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { useAlertCounts, useMe } from "@/lib/queries";
import type { UserPage } from "@/lib/types";

import { KiviCommandPalette } from "./command-palette";
import { InboxBell } from "./inbox";
import { KiviMark } from "./logo";
import { navEntryFor, Sidebar } from "./sidebar";

/** Authenticated frame: floating sidebar (drawer below lg) and a 1300px content column. */
export function AppFrame({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { t } = useI18n();
  const me = useMe();
  const [navOpen, setNavOpen] = useState(false);
  const [palette, setPalette] = useState({ open: false, query: "" });
  const openPalette = (query = "") => setPalette({ open: true, query });
  const isAdmin = me.data?.role === "admin";
  const pending = useQuery({
    queryKey: ["users", "pending-count"],
    queryFn: () => api<UserPage>("/users?status=pending&size=1"),
    enabled: isAdmin,
    staleTime: 30_000,
  });
  const alertCounts = useAlertCounts(!!me.data);

  useEffect(() => {
    if (me.error instanceof ApiError && me.error.status === 401) {
      router.replace(`/login?next=${encodeURIComponent(pathname ?? "/")}`);
    }
  }, [me.error, pathname, router]);

  if (!me.data) {
    return (
      <div className="flex h-dvh items-center justify-center bg-background-full">
        <KiviMark className="size-10 animate-pulse" />
      </div>
    );
  }

  const pendingCount = pending.data?.counts.pending;
  const activeAlerts = alertCounts.data ? alertCounts.data.open + alertCounts.data.acknowledged : undefined;
  return (
    <div className="relative flex h-dvh w-full gap-4 overflow-hidden bg-background-full p-3">
      <Sidebar user={me.data} pendingUsers={pendingCount} activeAlerts={activeAlerts} onSearchAll={openPalette} className="hidden lg:flex" />
      {navOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <button type="button" aria-label={t("nav.closeNav")} onClick={() => setNavOpen(false)} className="absolute inset-0 cursor-pointer bg-black/40" />
          <div className="relative flex h-full p-3">
            <Sidebar
              user={me.data}
              pendingUsers={pendingCount}
              activeAlerts={activeAlerts}
              mobile
              onClose={() => setNavOpen(false)}
              onSearchAll={openPalette}
              className="flex"
            />
          </div>
        </div>
      )}
      <main className="relative flex min-h-0 min-w-0 flex-1 justify-center overflow-x-hidden overflow-y-auto sm:pt-3">
        <div className="flex w-full max-w-[1300px] flex-col gap-4 pb-6">
          <div className="flex items-center gap-2 lg:hidden">
            <IconButton icon={RiMenuLine} size="medium" aria-label={t("nav.openNav")} onClick={() => setNavOpen(true)} />
            <KiviMark className="size-7" />
            <span className="text-headline-semibold text-text-primary">{t("common.appName")}</span>
            <IconButton icon={RiSearchLine} size="medium" aria-label={t("palette.open")} onClick={() => openPalette()} className="ms-auto" />
          </div>
          {children}
        </div>
      </main>
      <KiviCommandPalette
        user={me.data}
        isOpen={palette.open}
        onOpenChange={(open) => setPalette((current) => ({ open, query: open ? current.query : "" }))}
        query={palette.query}
        onQueryChange={(query) => setPalette((current) => ({ ...current, query }))}
      />
      <Toaster aria-label={t("common.toasts")} closeLabel={t("common.close")} />
    </div>
  );
}

/** Breadcrumb steps below the page's section: links, then the current page. */
export type Crumbs = [...{ label: string; href: string }[], { label: string }];

function CrumbLabel({ children }: { children: string }) {
  return (
    <span className="max-w-[16rem] truncate" title={children}>
      {children}
    </span>
  );
}

/**
 * Kivi › section › …crumbs, as in BoardUI's page frame. The section comes from
 * the nav entry that owns the path; a page below a section that passes no
 * crumbs shows its own title as the last step.
 */
function PageBreadcrumb({ title, crumbs }: { title: string; crumbs?: Crumbs }) {
  const { t } = useI18n();
  const pathname = usePathname() ?? "/";
  const section = navEntryFor(pathname);
  if (!section) return null;
  const trail: { label: string; href?: string }[] = crumbs ?? (pathname === section.href ? [] : [{ label: title }]);
  const sectionLabel = t(`nav.${section.key}`);
  return (
    <Breadcrumb aria-label={t("nav.breadcrumb")} className="py-0.5">
      <BreadcrumbItem href="/">
        <KiviMark className="size-4" />
        {t("common.appShort")}
      </BreadcrumbItem>
      {trail.length === 0 ? (
        <BreadcrumbItem current icon={section.icon}>
          {sectionLabel}
        </BreadcrumbItem>
      ) : (
        <BreadcrumbItem href={section.href} icon={section.icon}>
          {sectionLabel}
        </BreadcrumbItem>
      )}
      {trail.map((crumb, index) =>
        index === trail.length - 1 ? (
          <BreadcrumbItem key={index} current>
            <CrumbLabel>{crumb.label}</CrumbLabel>
          </BreadcrumbItem>
        ) : (
          <BreadcrumbItem key={index} href={crumb.href}>
            <CrumbLabel>{crumb.label}</CrumbLabel>
          </BreadcrumbItem>
        ),
      )}
    </Breadcrumb>
  );
}

/** Page heading: breadcrumb, then title, subtitle and actions above the content. */
export function PageHeader({
  title,
  subtitle,
  actions,
  crumbs,
}: {
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
  /** Steps after the section, e.g. the model and then the version. Defaults to the title on detail pages. */
  crumbs?: Crumbs;
}) {
  return (
    <header className="flex flex-col gap-2">
      <PageBreadcrumb title={title} crumbs={crumbs} />
      <div className="flex flex-wrap items-end justify-between gap-3 px-1">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="text-title-2-medium text-text-primary">{title}</h1>
          {subtitle && <p className="text-body-regular text-text-secondary">{subtitle}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <InboxBell />
          {actions}
        </div>
      </div>
    </header>
  );
}
