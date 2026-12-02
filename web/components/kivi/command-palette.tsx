"use client";

import {
  RiDatabase2Line,
  RiFlowChart,
  RiLogoutBoxRLine,
  RiMoonLine,
  RiRadarLine,
  RiRulerLine,
  RiStackLine,
  RiSunLine,
  RiTranslate2,
  RiUserForbidLine,
} from "@remixicon/react";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, type ComponentType } from "react";

import { applyThemeWithTransition, useThemeMode } from "@/components/application/theme/theme-toggle";
import { CommandPalette, CommandPaletteItem, CommandPaletteSection } from "@/components/base/command-palette/command-palette";
import { Kbd } from "@/components/base/kbd/kbd";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { indicatorName } from "@/lib/indicators";
import { useSignOut } from "@/lib/queries";
import type { Dataset, IndicatorPage, MonitorItem, RiskList, RiskModel, StrategyItem, User } from "@/lib/types";
import { isModShortcut } from "@/utils/shortcut";

import { navEntryFor, navGroups } from "./sidebar";

type IconComponent = ComponentType<{ className?: string; "aria-hidden"?: boolean | "true" | "false" }>;

interface Row {
  id: string;
  label: string;
  /** Muted text at the row's end: a record's code, a page's group. */
  detail?: string;
  icon: IconComponent;
  run: () => void;
}

/**
 * A record list for the palette, under the same cache key as the page that
 * lists it, so an open palette reuses what those pages loaded. It only
 * fetches while the palette is open.
 */
function useRecords<T>(queryKey: string[], path: string, enabled: boolean) {
  return useQuery({ queryKey, queryFn: ({ signal }) => api<T>(path, { signal }), enabled, staleTime: 60_000 });
}

/**
 * ⌘K / Ctrl+K from anywhere: jump to a page, open a dataset, indicator,
 * model, strategy, watchlist or monitor by name or code, or run a global
 * action. BoardUI's CommandPalette filters the rows as you type; records load
 * the first time it opens. The sidebar's ⌘L search stays the quick nav filter.
 */
export function KiviCommandPalette({
  user,
  isOpen,
  onOpenChange,
  query,
  onQueryChange,
}: {
  user: User;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  query: string;
  onQueryChange: (query: string) => void;
}) {
  const i18n = useI18n();
  const { t, locale, setLocale } = i18n;
  const router = useRouter();
  const theme = useThemeMode();
  const signOut = useSignOut();
  const datasets = useRecords<Dataset[]>(["datasets"], "/datasets", isOpen);
  const indicators = useRecords<IndicatorPage>(["indicators", "list", ""], "/indicators", isOpen);
  const models = useRecords<RiskModel[]>(["models"], "/models", isOpen);
  const strategies = useRecords<StrategyItem[]>(["strategies"], "/strategies", isOpen);
  const lists = useRecords<RiskList[]>(["risk-lists"], "/risk-lists", isOpen);
  const monitors = useRecords<MonitorItem[]>(["monitors"], "/monitors", isOpen);

  // ⌘K on Apple keyboards, Ctrl+K elsewhere; BoardUI's own handler would take either, Shift held or not.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!isModShortcut(event, "k")) return;
      event.preventDefault();
      // A held key repeats; only the first press toggles.
      if (event.repeat) return;
      if (!isOpen) onQueryChange("");
      onOpenChange(!isOpen);
    };
    // Capture phase: inside the open palette, React Aria stops keys from bubbling.
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isOpen, onOpenChange, onQueryChange]);

  const go = (href: string) => () => router.push(href);
  const name = (item: { name: string; name_en: string | null }) => indicatorName(item, locale);

  const pages: Row[] = [
    ...navGroups()
      .filter((group) => !group.adminOnly || user.role === "admin")
      .flatMap((group) =>
        group.items.map((entry) => ({
          id: `page:${entry.href}`,
          label: t(`nav.${entry.key}`),
          detail: group.key ? t(`nav.${group.key}`) : undefined,
          icon: entry.icon,
          run: go(entry.href),
        })),
      ),
    ...[navEntryFor("/settings")!].map((entry) => ({ id: "page:/settings", label: t("nav.settings"), icon: entry.icon, run: go("/settings") })),
  ];

  const records: { key: string; title: string; rows: Row[] }[] = [
    {
      key: "data",
      title: t("nav.data"),
      rows: (datasets.data ?? []).map((d) => ({ id: `data:${d.id}`, label: d.name, detail: d.file_name ?? undefined, icon: RiDatabase2Line, run: go(`/data/${d.id}`) })),
    },
    {
      key: "indicators",
      title: t("nav.indicators"),
      rows: (indicators.data?.items ?? []).map((i) => ({ id: `indicator:${i.id}`, label: name(i), detail: i.code, icon: RiRulerLine, run: go(`/indicators/${i.id}`) })),
    },
    {
      key: "models",
      title: t("nav.models"),
      rows: (models.data ?? []).map((m) => ({ id: `model:${m.id}`, label: name(m), detail: m.code, icon: RiStackLine, run: go(`/models/${m.id}`) })),
    },
    {
      key: "strategies",
      title: t("nav.strategies"),
      rows: (strategies.data ?? []).map((s) => ({ id: `strategy:${s.id}`, label: name(s), detail: s.code, icon: RiFlowChart, run: go(`/strategies/${s.id}`) })),
    },
    {
      key: "lists",
      title: t("nav.lists"),
      rows: (lists.data ?? []).map((l) => ({ id: `list:${l.id}`, label: name(l), detail: l.code, icon: RiUserForbidLine, run: go(`/lists/${l.id}`) })),
    },
    {
      key: "monitors",
      title: t("nav.monitors"),
      rows: (monitors.data ?? []).map((m) => ({ id: `monitor:${m.id}`, label: m.name, detail: m.dataset?.name, icon: RiRadarLine, run: go(`/monitors/${m.id}`) })),
    },
  ].filter((section) => section.rows.length > 0);

  const actions: Row[] = [
    {
      id: "action:theme",
      label: theme === "dark" ? t("palette.toLight") : t("palette.toDark"),
      icon: theme === "dark" ? RiSunLine : RiMoonLine,
      run: () => void applyThemeWithTransition(theme === "dark" ? "light" : "dark"),
    },
    { id: "action:locale", label: t("palette.toLocale"), icon: RiTranslate2, run: () => setLocale(locale === "zh-CN" ? "en-US" : "zh-CN") },
    { id: "action:signout", label: t("nav.signOut"), icon: RiLogoutBoxRLine, run: () => signOut.mutate() },
  ];

  const byId = new Map([...pages, ...records.flatMap((s) => s.rows), ...actions].map((row) => [row.id, row]));
  const item = (row: Row) => (
    <CommandPaletteItem key={row.id} id={row.id} icon={row.icon} textValue={`${row.label} ${row.detail ?? ""}`} description={row.detail}>
      {row.label}
    </CommandPaletteItem>
  );

  return (
    <CommandPalette
      shortcut={false}
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      inputValue={query}
      onInputChange={onQueryChange}
      aria-label={t("palette.title")}
      placeholder={t("palette.placeholder")}
      emptyState={t("palette.empty")}
      onAction={(key) => byId.get(String(key))?.run()}
      footer={
        <>
          <span className="flex items-center gap-1.5">
            <Kbd aria-hidden>↑</Kbd>
            <Kbd aria-hidden>↓</Kbd>
            {t("palette.move")}
          </span>
          <span className="flex items-center gap-1.5">
            <Kbd aria-hidden>↵</Kbd>
            {t("palette.select")}
          </span>
        </>
      }
    >
      <CommandPaletteSection title={t("palette.pages")}>{pages.map(item)}</CommandPaletteSection>
      {records.map((section) => (
        <CommandPaletteSection key={section.key} title={section.title}>
          {section.rows.map(item)}
        </CommandPaletteSection>
      ))}
      <CommandPaletteSection title={t("palette.actions")}>{actions.map(item)}</CommandPaletteSection>
    </CommandPalette>
  );
}
