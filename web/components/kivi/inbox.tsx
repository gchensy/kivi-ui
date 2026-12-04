"use client";

import {
  RiAlarmWarningFill,
  RiCheckDoubleLine,
  RiErrorWarningLine,
  RiFlowChart,
  RiNotificationLine,
  RiNotificationOffLine,
  RiRefreshLine,
  RiStackLine,
  RiUserAddLine,
} from "@remixicon/react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type ComponentType } from "react";
import { Dialog, Popover } from "react-aria-components";

import { Button } from "@/components/base/buttons/button";
import { IconButton } from "@/components/base/buttons/icon-button";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { useI18n } from "@/lib/i18n/provider";
import { readSeen, useInboxContext, writeSeen, type Inbox } from "@/lib/inbox";
import { indicatorName } from "@/lib/indicators";
import { useMe } from "@/lib/queries";
import { cx } from "@/utils/cx";
import { useDismissOnOutsidePress } from "@/utils/use-dismiss-on-outside-press";

import { alertText } from "./monitoring";

type Tab = "all" | "alerts" | "reviews" | "users";
type IconComponent = ComponentType<{ className?: string; "aria-hidden"?: boolean | "true" | "false" }>;

interface Entry {
  /** Changes when the item changes (an alert seen again), so it turns unread again. */
  id: string;
  tab: Exclude<Tab, "all">;
  title: string;
  description: string;
  at: string | null;
  href: string;
  action: string;
  icon: IconComponent;
  tone: "error" | "warning" | "information" | "neutral";
}

const TONE = {
  error: "bg-notification-error-background text-notification-error-foreground",
  warning: "bg-status-orange-background text-status-orange-text",
  information: "bg-notification-information-background text-notification-information-foreground",
  neutral: "bg-background-tertiary-default text-text-secondary",
};

/**
 * The header's bell, after BoardUI's notification bell and center: what needs
 * this person now. Everyone sees unresolved alerts; administrators also see
 * versions waiting for their approval and pending sign-ups. The count is what
 * this person has not marked read in this browser. The app frame polls the
 * sources (`useInbox`) for the bell and the sidebar's badges alike.
 */
export function InboxBell() {
  const inbox = useInboxContext();
  return inbox ? <Bell inbox={inbox} /> : null;
}

function Bell({ inbox }: { inbox: Inbox }) {
  const i18n = useI18n();
  const { t } = i18n;
  const router = useRouter();
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  const userId = me.data?.id;
  const { alerts, reviews, users } = inbox;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLElement>(null);
  const [isOpen, setIsOpen] = useState(false);
  const [tab, setTab] = useState<Tab>("all");
  const [seen, setSeen] = useState<Set<string>>(() => new Set());
  useEffect(() => setSeen(userId ? readSeen(userId) : new Set()), [userId]);
  useDismissOnOutsidePress(isOpen, () => setIsOpen(false), [triggerRef, popoverRef]);

  const entries: Entry[] = [
    ...(alerts.data?.items ?? []).map(
      (alert): Entry => ({
        id: `alert:${alert.id}:${alert.last_seen_at}`,
        tab: "alerts",
        title: alert.monitor.name,
        description: alertText(alert, i18n),
        at: alert.last_seen_at,
        href: `/alerts?id=${alert.id}`,
        action: alert.status === "open" ? t("inbox.manage") : t("inbox.view"),
        icon: RiAlarmWarningFill,
        tone: alert.level === "alert" ? "error" : "warning",
      }),
    ),
    ...(isAdmin ? (reviews.data ?? []) : []).map(
      (review): Entry => ({
        id: `review:${review.id}:${review.submitted_at}`,
        tab: "reviews",
        title: t(review.kind === "model" ? "inbox.modelReview" : "inbox.strategyReview", {
          name: indicatorName(review, i18n.locale),
          version: review.version,
        }),
        description: `${review.code}${review.submitter ? ` · ${t("inbox.submittedBy", { name: review.submitter.display_name })}` : ""}`,
        at: review.submitted_at,
        href: review.kind === "model" ? `/models/${review.parent_id}/v/${review.id}` : `/strategies/${review.parent_id}/v/${review.id}`,
        action: t("inbox.review"),
        icon: review.kind === "model" ? RiStackLine : RiFlowChart,
        tone: "information",
      }),
    ),
    ...(isAdmin ? (users.data?.items ?? []) : []).map(
      (user): Entry => ({
        id: `user:${user.id}`,
        tab: "users",
        title: t("inbox.userPending", { name: user.display_name }),
        description: `${user.username} · ${user.email}`,
        at: user.created_at,
        href: "/admin/users",
        action: t("inbox.manage"),
        icon: RiUserAddLine,
        tone: "neutral",
      }),
    ),
  ].sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));

  // Each source loads its newest 20; tab counts use the totals the API reports.
  const totals: Record<Exclude<Tab, "all">, number> = {
    alerts: alerts.data?.total ?? 0,
    reviews: isAdmin ? (reviews.data?.length ?? 0) : 0,
    users: isAdmin ? (users.data?.total ?? 0) : 0,
  };
  const loaded = (key: Exclude<Tab, "all">) => entries.filter((entry) => entry.tab === key).length;
  const failed = [alerts, ...(isAdmin ? [reviews, users] : [])].filter((query) => query.isError);
  // Unread counts what the list shows, so marking it read clears the badge.
  const unread = entries.filter((entry) => !seen.has(entry.id));
  const unreadCount = unread.length;
  const markRead = (ids: string[]) => {
    const next = new Set([...seen, ...ids]);
    setSeen(next);
    if (userId) writeSeen(userId, next);
  };
  const tabs: Tab[] = isAdmin ? ["all", "alerts", "reviews", "users"] : ["all", "alerts"];
  const shown = tab === "all" ? entries : entries.filter((entry) => entry.tab === tab);
  const count = (key: Tab) => (key === "all" ? totals.alerts + totals.reviews + totals.users : totals[key]);
  const label = unreadCount ? `${t("inbox.open")} · ${t("inbox.unread", { n: unreadCount })}` : t("inbox.open");
  const moreAlerts = (tab === "all" || tab === "alerts") && totals.alerts > loaded("alerts");

  return (
    <>
      <span className="group relative inline-flex">
        <IconButton
          ref={triggerRef}
          icon={RiNotificationLine}
          size="medium"
          aria-label={label}
          aria-expanded={isOpen}
          aria-haspopup="dialog"
          onClick={() => {
            // Opening reloads the sources, so the list is current when it shows.
            if (!isOpen) [alerts, ...(isAdmin ? [reviews, users] : [])].forEach((query) => void query.refetch());
            setIsOpen((open) => !open);
          }}
        />
        {unreadCount > 0 && (
          <span className="pointer-events-none absolute start-[18px] top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full border-[1.5px] border-background-primary-default bg-red-600 px-0.5 group-hover:border-0">
            <span className="text-center text-[10px] leading-4 font-bold text-white">{unreadCount > 99 ? "99+" : unreadCount}</span>
          </span>
        )}
      </span>
      <Popover
        ref={popoverRef}
        triggerRef={triggerRef}
        isOpen={isOpen}
        onOpenChange={setIsOpen}
        placement="bottom end"
        offset={8}
        isNonModal
        className="z-50 w-[420px] max-w-[calc(100vw-24px)] outline-none"
      >
        <Dialog aria-label={t("inbox.title")} className="outline-none">
          <section className="flex w-full flex-col overflow-hidden rounded-3xl border border-border-button-default bg-notification-center-background shadow-dropdown">
            <div className="flex flex-col gap-3 p-4 pb-1.5">
              <div className="flex items-start justify-between gap-4">
                <div className="flex min-w-0 flex-col gap-0.5">
                  <h2 className="text-title-3-medium text-text-primary">{t("inbox.title")}</h2>
                  <p className="text-body-regular text-text-secondary">
                    {failed.length ? t("inbox.loadFailed") : unreadCount ? t("inbox.unread", { n: unreadCount }) : t("inbox.allRead")}
                  </p>
                </div>
                <Button variant="ghost" size="small" leadingIcon={RiCheckDoubleLine} disabled={!unread.length} onClick={() => markRead(entries.map((e) => e.id))}>
                  {t("inbox.markAllRead")}
                </Button>
              </div>
              {tabs.length > 2 && (
                <SegmentedControl
                  aria-label={t("inbox.title")}
                  selectedKeys={new Set([tab])}
                  onSelectionChange={(keys) => setTab(([...keys][0] as Tab | undefined) ?? "all")}
                  className="flex w-full"
                >
                  {tabs.map((key) => (
                    <SegmentedControlItem key={key} id={key} className="flex-1">
                      <span className="inline-flex items-center gap-1.5">
                        {t(`inbox.tabs.${key}`)}
                        <span className="inline-flex min-w-5 items-center justify-center rounded-sm bg-badge-neutral-background px-1 py-px text-caption-1-medium text-text-secondary">
                          {count(key)}
                        </span>
                      </span>
                    </SegmentedControlItem>
                  ))}
                </SegmentedControl>
              )}
            </div>
            <div className="p-1.5">
              <div className="max-h-[480px] overflow-y-auto overscroll-contain rounded-2xl bg-background-secondary-default p-2">
                {failed.length > 0 && (
                  <div role="alert" className="mb-2 flex items-center justify-between gap-3 rounded-notification-card bg-notification-error-background px-3 py-2.5">
                    <span className="flex items-center gap-2 text-body-2-medium text-notification-error-foreground">
                      <RiErrorWarningLine className="size-4 shrink-0" aria-hidden />
                      {t("inbox.loadFailed")}
                    </span>
                    <Button size="small" variant="secondary" leadingIcon={RiRefreshLine} onClick={() => failed.forEach((query) => void query.refetch())}>
                      {t("common.retry")}
                    </Button>
                  </div>
                )}
                {shown.length === 0 && failed.length > 0 ? null : shown.length === 0 ? (
                  <div className="flex min-h-56 flex-col items-center justify-center gap-2 rounded-2xl bg-background-primary-default px-6 text-center">
                    <span className="flex size-11 items-center justify-center rounded-full bg-background-secondary-default text-foreground-icon-secondary">
                      <RiNotificationOffLine className="size-5" aria-hidden />
                    </span>
                    <p className="text-body-medium text-text-primary">{t("inbox.empty")}</p>
                    <p className="max-w-64 text-body-regular text-text-secondary">{t("inbox.emptyHint")}</p>
                  </div>
                ) : (
                  <ul className="flex flex-col gap-2">
                    {shown.map((entry) => {
                      const isUnread = !seen.has(entry.id);
                      return (
                        <li key={entry.id} className="flex gap-3 rounded-notification-card bg-background-primary-default p-3">
                          <span className={cx("flex size-10 shrink-0 items-center justify-center rounded-full", TONE[entry.tone])}>
                            <entry.icon className="size-5" aria-hidden />
                          </span>
                          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                            <div className="flex min-w-0 items-start justify-between gap-3">
                              <p className="min-w-0 text-body-medium text-text-primary">{entry.title}</p>
                              <span className="flex shrink-0 items-center gap-2">
                                {entry.at && (
                                  <span className="text-caption-1-medium whitespace-nowrap text-text-tertiary">
                                    {i18n.date(entry.at, { dateStyle: "short", timeStyle: "short" })}
                                  </span>
                                )}
                                {isUnread && <span className="size-2 rounded-full bg-accent-500" aria-label={t("inbox.unread", { n: 1 })} />}
                              </span>
                            </div>
                            <p className="text-body-regular text-text-secondary">{entry.description}</p>
                            <div className="mt-1.5">
                              <Button
                                size="small"
                                variant="secondary"
                                onClick={() => {
                                  markRead([entry.id]);
                                  setIsOpen(false);
                                  router.push(entry.href);
                                }}
                              >
                                {entry.action}
                              </Button>
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
                {moreAlerts && (
                  <Button
                    size="small"
                    variant="ghost"
                    className="mt-2 w-full"
                    onClick={() => {
                      setIsOpen(false);
                      router.push("/alerts");
                    }}
                  >
                    {t("inbox.viewAll")} · {totals.alerts}
                  </Button>
                )}
              </div>
            </div>
          </section>
        </Dialog>
      </Popover>
    </>
  );
}
