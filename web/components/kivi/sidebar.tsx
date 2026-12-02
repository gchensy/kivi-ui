"use client";

import {
  RiAlarmWarningLine,
  RiCloseLine,
  RiDashboardLine,
  RiDatabase2Line,
  RiFileList3Line,
  RiFlowChart,
  RiGitBranchLine,
  RiKey2Line,
  RiLogoutBoxRLine,
  RiPulseLine,
  RiRadarLine,
  RiRulerLine,
  RiSearchLine,
  RiSettings4Line,
  RiSideBarFill,
  RiStackLine,
  RiTeamLine,
  RiUserForbidLine,
} from "@remixicon/react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ComponentType } from "react";

import { ThemeToggle } from "@/components/application/theme/theme-toggle";
import { Avatar } from "@/components/base/avatar/avatar";
import { Counter } from "@/components/base/badges/counter";
import { CloseButton } from "@/components/base/buttons/close-button";
import { Dropdown, DropdownDivider, DropdownItem, DropdownPopover, DropdownTrigger } from "@/components/base/dropdown/dropdown";
import { Kbd } from "@/components/base/kbd/kbd";
import { ScrollFade, useScrollFade } from "@/components/foundations/scroll-fade/scroll-fade";
import { initials } from "@/lib/format";
import { useI18n } from "@/lib/i18n/provider";
import { useSignOut } from "@/lib/queries";
import type { User } from "@/lib/types";
import { cx } from "@/utils/cx";

import { LocaleToggle } from "./locale-toggle";
import { KiviMark } from "./logo";

type IconComponent = ComponentType<{ className?: string; "aria-hidden"?: boolean | "true" | "false" }>;

interface NavEntry {
  href: string;
  key: string;
  icon: IconComponent;
  soon?: boolean;
  badge?: number;
}

interface NavGroup {
  key: string;
  items: NavEntry[];
  adminOnly?: boolean;
}

export function navGroups(pendingUsers?: number, activeAlerts?: number): NavGroup[] {
  return [
    { key: "", items: [{ href: "/", key: "overview", icon: RiDashboardLine }] },
    {
      key: "dataGroup",
      items: [
        { href: "/data", key: "data", icon: RiDatabase2Line },
        { href: "/indicators", key: "indicators", icon: RiRulerLine },
      ],
    },
    {
      key: "analysis",
      items: [
        { href: "/models", key: "models", icon: RiStackLine },
        { href: "/stability", key: "stability", icon: RiPulseLine },
        { href: "/monitors", key: "monitors", icon: RiRadarLine },
        { href: "/alerts", key: "alerts", icon: RiAlarmWarningLine, badge: activeAlerts || undefined },
      ],
    },
    {
      key: "management",
      items: [
        { href: "/strategies", key: "strategies", icon: RiFlowChart },
        { href: "/lists", key: "lists", icon: RiUserForbidLine },
        { href: "/decisions", key: "decisions", icon: RiGitBranchLine },
      ],
    },
    {
      key: "system",
      adminOnly: true,
      items: [
        { href: "/admin/users", key: "users", icon: RiTeamLine, badge: pendingUsers || undefined },
        { href: "/admin/tokens", key: "tokens", icon: RiKey2Line },
        { href: "/admin/audit", key: "audit", icon: RiFileList3Line },
      ],
    },
  ];
}

function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname.startsWith(href);
}

/** Settings lives in the account menu, not the nav, but it is still a section of its own. */
const SETTINGS_ENTRY: NavEntry = { href: "/settings", key: "settings", icon: RiSettings4Line };

/** The section a path belongs to: the nav entry with the longest matching href. */
export function navEntryFor(pathname: string): NavEntry | undefined {
  return [...navGroups().flatMap((group) => group.items), SETTINGS_ENTRY]
    .filter((entry) => isActive(pathname, entry.href))
    .sort((a, b) => b.href.length - a.href.length)[0];
}

/** "⌘L" on Apple keyboards, "Ctrl L" elsewhere. False on the server, so the first paint never mismatches. */
const noSubscribe = () => () => {};
function useIsMac() {
  return useSyncExternalStore(
    noSubscribe,
    () => /Mac|iPhone|iPad/.test(navigator.platform),
    () => false,
  );
}

function NavLink({ entry, collapsed, active, onNavigate }: { entry: NavEntry; collapsed: boolean; active: boolean; onNavigate?: () => void }) {
  const { t } = useI18n();
  const label = t(`nav.${entry.key}`);
  const body = (
    <>
      <span className="flex min-w-0 items-center gap-2">
        <entry.icon className={cx("size-5 shrink-0", active ? "text-white" : "text-foreground-icon-secondary")} aria-hidden />
        <span
          className={cx(
            "overflow-hidden text-body-medium whitespace-nowrap transition-[max-width,opacity] duration-300",
            collapsed ? "max-w-0 opacity-0" : "max-w-[160px] opacity-100",
            active ? "text-white" : entry.soon ? "text-text-tertiary" : "text-text-secondary",
          )}
        >
          {label}
        </span>
      </span>
      {!collapsed && entry.soon && (
        <span className="rounded-md bg-background-tertiary-default px-1.5 py-px text-caption-2-medium text-text-tertiary">{t("common.soon")}</span>
      )}
      {!collapsed && entry.badge !== undefined && <Counter color={active ? "primary" : "neutral"}>{entry.badge}</Counter>}
    </>
  );
  const className = cx(
    "flex items-center justify-between overflow-hidden rounded-2lg p-2 outline-none transition-[width,background-color] duration-300 focus-visible:ring-2 focus-visible:ring-border-focus-ring",
    collapsed ? "w-9" : "w-full",
    active ? "bg-linear-to-b from-accent-500 to-accent-600 shadow-nav-selected" : entry.soon ? "cursor-default" : "hover:bg-background-secondary-hover",
  );
  if (entry.soon) {
    return (
      <span className={className} aria-disabled title={`${label} · ${t("common.soon")}`}>
        {body}
      </span>
    );
  }
  return (
    <Link href={entry.href} className={className} aria-current={active ? "page" : undefined} title={collapsed ? label : undefined} onClick={onNavigate}>
      {body}
    </Link>
  );
}

function UserMenu({ user, collapsed }: { user: User; collapsed: boolean }) {
  const { t } = useI18n();
  const signOut = useSignOut();
  return (
    <Dropdown>
      <DropdownTrigger
        aria-label={t("nav.account")}
        className={cx(
          "flex cursor-pointer items-center gap-2.5 rounded-2xl text-start outline-none transition-colors hover:bg-background-secondary-hover focus-visible:ring-2 focus-visible:ring-border-focus-ring",
          collapsed ? "justify-center p-0" : "w-full bg-background-primary-default p-2 shadow-card",
        )}
      >
        <Avatar size="sm" color={user.role === "admin" ? "blue" : "lime"} initials={initials(user.display_name)} />
        {!collapsed && (
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="truncate text-body-medium text-text-primary">{user.display_name}</span>
            <span className="truncate text-caption-1-regular text-text-tertiary">
              {t(`users.${user.role}`)} · {user.username}
            </span>
          </span>
        )}
      </DropdownTrigger>
      <DropdownPopover aria-label={t("nav.account")} placement="top start" className="w-[240px]">
        <div className="flex flex-col gap-0.5 px-2 py-1.5">
          <span className="truncate text-body-medium text-text-primary">{user.display_name}</span>
          <span className="truncate text-caption-1-regular text-text-tertiary">{user.email}</span>
        </div>
        <DropdownDivider />
        <Link href="/settings" className="contents">
          <DropdownItem>
            <span className="flex items-center gap-2">
              <RiSettings4Line className="size-5 text-foreground-icon-secondary" aria-hidden />
              {t("nav.settings")}
            </span>
          </DropdownItem>
        </Link>
        <DropdownItem onSelect={() => signOut.mutate()}>
          <span className="flex items-center gap-2">
            <RiLogoutBoxRLine className="size-5 text-foreground-icon-secondary" aria-hidden />
            {t("nav.signOut")}
          </span>
        </DropdownItem>
      </DropdownPopover>
    </Dropdown>
  );
}

export function Sidebar({
  user,
  pendingUsers,
  activeAlerts,
  mobile = false,
  onClose,
  onSearchAll,
  className,
}: {
  user: User;
  pendingUsers?: number;
  activeAlerts?: number;
  mobile?: boolean;
  onClose?: () => void;
  /** Hands the quick search's text to the ⌘K palette, which searches records as well as pages. */
  onSearchAll?: (query: string) => void;
  className?: string;
}) {
  const { t } = useI18n();
  const router = useRouter();
  const pathname = usePathname() ?? "/";
  const isMac = useIsMac();
  const fade = useScrollFade();
  const [collapsedState, setCollapsed] = useState(false);
  const collapsed = mobile ? false : collapsedState;
  const [searchActive, setSearchActive] = useState(false);
  const [query, setQuery] = useState("");
  const asideRef = useRef<HTMLElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const fieldRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // Quick search filters the nav in place. Labels match in the current
  // language; the entry key matches too, so "models" finds 模型管理.
  const needle = query.trim().toLocaleLowerCase();
  const matches = (entry: NavEntry) =>
    !needle || [t(`nav.${entry.key}`), entry.key].some((text) => text.toLocaleLowerCase().includes(needle));
  const groups = navGroups(pendingUsers, activeAlerts)
    .filter((g) => !g.adminOnly || user.role === "admin")
    .map((g) => ({ ...g, items: g.items.filter(matches) }))
    .filter((g) => g.items.length > 0);
  const firstMatch = groups[0]?.items[0];

  const activateSearch = useCallback(() => {
    if (!mobile) setCollapsed(false);
    setSearchActive(true);
    inputRef.current?.focus();
  }, [mobile]);

  const deactivateSearch = useCallback((restoreFocus: boolean) => {
    setQuery("");
    setSearchActive(false);
    if (restoreFocus) window.requestAnimationFrame(() => triggerRef.current?.focus());
  }, []);

  useEffect(() => {
    if (!searchActive) return;
    // A click anywhere but the field ends the search, a nav link included.
    const onOutsideClick = (event: MouseEvent) => {
      if (event.target instanceof Node && fieldRef.current?.contains(event.target)) return;
      deactivateSearch(false);
    };
    document.addEventListener("click", onOutsideClick);
    return () => document.removeEventListener("click", onOutsideClick);
  }, [searchActive, deactivateSearch]);

  // ⌘L / Ctrl+L opens the search, as in BoardUI. Only the docked sidebar
  // listens, and only while it is on screen (it is display:none below lg).
  useEffect(() => {
    if (mobile) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.key.toLowerCase() !== "l") return;
      if (!asideRef.current?.offsetParent) return;
      event.preventDefault();
      activateSearch();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobile, activateSearch]);

  return (
    <aside
      ref={asideRef}
      className={cx(
        "flex h-full shrink-0 flex-col justify-between overflow-hidden rounded-3xl border border-border-button-white bg-background-secondary-default shadow-sidebar transition-[width] duration-300",
        collapsed ? "w-[60px] px-[11px] py-3" : "w-[260px] p-3",
        className,
      )}
    >
      {/* The nav scrolls on short windows; it ends at the controls below and fades out instead of being cut mid-line,
          and once scrolled, what passes under the top edge softens (BoardUI's ScrollFade). */}
      <div className="relative -mx-2 -mt-2 flex min-h-0 w-[calc(100%+16px)] flex-col">
        <div
          onScroll={fade.onScroll}
          className="flex min-h-0 flex-col gap-4 overflow-y-auto px-2 pt-2 pb-6 [mask-image:linear-gradient(to_bottom,black_calc(100%-28px),transparent)] [scrollbar-width:none]"
        >
          <div className={cx("flex items-center", collapsed ? "flex-col-reverse gap-3" : "justify-between gap-2")}>
            <Link href="/" className="flex min-w-0 items-center gap-2.5 rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-border-focus-ring">
              <KiviMark className={collapsed ? "size-9" : undefined} />
              {!collapsed && (
                <span className="flex min-w-0 flex-col">
                  <span className="truncate text-headline-semibold text-text-primary">{t("common.appName")}</span>
                  <span className="truncate text-caption-1-regular text-text-tertiary">{t("common.engine")}</span>
                </span>
              )}
            </Link>
            {mobile ? (
              <button type="button" aria-label={t("nav.closeNav")} onClick={onClose} className="cursor-pointer text-foreground-icon-secondary">
                <RiCloseLine className="size-5" aria-hidden />
              </button>
            ) : (
              <button
                type="button"
                aria-label={collapsed ? t("nav.expand") : t("nav.collapse")}
                aria-expanded={!collapsed}
                onClick={() => {
                  if (!collapsedState) deactivateSearch(false);
                  setCollapsed(!collapsedState);
                }}
                className={cx("cursor-pointer text-foreground-icon-secondary", collapsed && "flex w-9 justify-center")}
              >
                <RiSideBarFill className={cx("size-5", collapsed ? "" : "-scale-x-100")} aria-hidden />
              </button>
            )}
          </div>

          {searchActive && !collapsed ? (
            <div
              ref={fieldRef}
              className="flex w-full items-center gap-2 rounded-full bg-background-tertiary-default py-2 ps-2 pe-2.5 ring-2 ring-border-button-active ring-inset"
            >
              <RiSearchLine className="size-5 shrink-0 text-foreground-icon-secondary" aria-hidden />
              <input
                ref={inputRef}
                // Focused as it mounts, so keys typed right after ⌘L are not lost.
                autoFocus
                type="search"
                aria-label={t("nav.searchLabel")}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={(event) => {
                  // Enter and Escape belong to the IME while it is composing pinyin.
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === "Escape") {
                    event.preventDefault();
                    deactivateSearch(true);
                  } else if (event.key === "Enter" && firstMatch) {
                    event.preventDefault();
                    router.push(firstMatch.href);
                    deactivateSearch(false);
                    onClose?.();
                  }
                }}
                placeholder={t("nav.searchPlaceholder")}
                className="min-w-0 flex-1 bg-transparent text-body-medium text-text-primary outline-none placeholder:text-text-tertiary [&::-webkit-search-cancel-button]:hidden"
              />
              <CloseButton size="2xs" aria-label={t("nav.clearSearch")} onClick={() => deactivateSearch(true)} className="bg-background-tertiary-hover" />
            </div>
          ) : (
            <button
              ref={triggerRef}
              type="button"
              aria-label={t("nav.quickSearch")}
              aria-keyshortcuts={mobile ? undefined : isMac ? "Meta+L" : "Control+L"}
              title={collapsed ? t("nav.quickSearch") : undefined}
              onClick={activateSearch}
              className={cx(
                "flex cursor-pointer items-center gap-2 rounded-full bg-background-tertiary-default p-2 outline-none hover:bg-background-tertiary-hover focus-visible:ring-2 focus-visible:ring-border-focus-ring",
                "transition-[width,background-color] duration-300",
                collapsed ? "w-9" : "w-full",
              )}
            >
              <span className={cx("flex min-w-0 items-center gap-2", !collapsed && "flex-1")}>
                <RiSearchLine className="size-5 shrink-0 text-foreground-icon-secondary" aria-hidden />
                <span
                  className={cx(
                    "overflow-hidden text-body-medium whitespace-nowrap text-text-secondary transition-[max-width,opacity] duration-300",
                    collapsed ? "max-w-0 opacity-0" : "max-w-[160px] opacity-100",
                  )}
                >
                  {t("nav.quickSearch")}
                </span>
              </span>
              {!collapsed && !mobile && <Kbd aria-hidden>{isMac ? "⌘L" : "Ctrl L"}</Kbd>}
            </button>
          )}

          <nav className="flex flex-col gap-4">
            {groups.length === 0 && <p className="px-2 py-1 text-body-regular text-text-tertiary">{t("nav.noResults")}</p>}
            {groups.map((group) => (
              <div key={group.key || "home"} className="flex flex-col gap-1">
                {group.key && !collapsed && (
                  <span className="px-2 pb-0.5 text-caption-1-medium text-text-tertiary">{t(`nav.${group.key}`)}</span>
                )}
                {group.key && collapsed && <span className="mx-auto mb-1 h-px w-6 bg-separator-border" aria-hidden />}
                {group.items.map((entry) => (
                  <NavLink key={entry.key} entry={entry} collapsed={collapsed} active={!entry.soon && isActive(pathname, entry.href)} onNavigate={onClose} />
                ))}
              </div>
            ))}
            {needle && onSearchAll && (
              <button
                type="button"
                onClick={() => {
                  const text = query.trim();
                  deactivateSearch(false);
                  onClose?.();
                  onSearchAll(text);
                }}
                className="flex w-full cursor-pointer items-center gap-2 rounded-2lg p-2 text-start outline-none hover:bg-background-secondary-hover focus-visible:ring-2 focus-visible:ring-border-focus-ring"
              >
                <RiSearchLine className="size-5 shrink-0 text-foreground-icon-secondary" aria-hidden />
                <span className="min-w-0 flex-1 truncate text-body-medium text-text-secondary">{t("palette.searchAll")}</span>
                {!mobile && <Kbd aria-hidden>{isMac ? "⌘K" : "Ctrl K"}</Kbd>}
              </button>
            )}
          </nav>
        </div>
        <ScrollFade progress={fade.progress} surfaceClassName="from-background-secondary-default" />
      </div>

      <div className="flex shrink-0 flex-col gap-3 pt-3">
        {collapsed ? (
          <div className="flex flex-col items-center gap-2">
            <LocaleToggle collapsed />
            <ThemeToggle collapsed />
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            <LocaleToggle />
            <ThemeToggle appearance="sidebar-segmented" />
          </div>
        )}
        <UserMenu user={user} collapsed={collapsed} />
      </div>
    </aside>
  );
}
