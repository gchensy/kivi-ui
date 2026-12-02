"use client";

import { RiArrowDownSLine, RiArrowUpSLine, RiExpandUpDownLine } from "@remixicon/react";
import { useMemo, useState, type ReactNode } from "react";

import { useI18n } from "@/lib/i18n/provider";
import { cx } from "@/utils/cx";

export type SortDirection = "ascending" | "descending";
type SortValue = string | number | null | undefined;

export interface Sort<K extends string> {
  /** The active column, or null for the rows' own order. */
  column: K | null;
  direction: SortDirection;
  /** Click cycle: the column's first direction, then the other, then off. */
  toggle: (column: K, first?: SortDirection) => void;
}

/**
 * Client-side column sorting for the small tables that hold the whole list.
 * `values` reads each sortable column's value from a row; empty values sort
 * last in both directions, and text compares in the UI's locale.
 */
export function useSortedRows<T, K extends string>(
  rows: readonly T[],
  values: Record<K, (row: T) => SortValue>,
): { rows: T[]; sort: Sort<K> } {
  const { locale } = useI18n();
  const [column, setColumn] = useState<K | null>(null);
  const [direction, setDirection] = useState<SortDirection>("ascending");

  const sorted = useMemo(() => {
    if (!column) return [...rows];
    const read = values[column];
    const collator = new Intl.Collator(locale, { numeric: true });
    const sign = direction === "ascending" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const x = read(a);
      const y = read(b);
      const xEmpty = x === null || x === undefined || x === "";
      const yEmpty = y === null || y === undefined || y === "";
      if (xEmpty || yEmpty) return xEmpty === yEmpty ? 0 : xEmpty ? 1 : -1;
      const order = typeof x === "number" && typeof y === "number" ? x - y : collator.compare(String(x), String(y));
      return order * sign;
    });
    // `values` is a fresh object each render; the column and rows are what change the order.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, column, direction, locale]);

  const toggle = (next: K, first: SortDirection = "ascending") => {
    if (column !== next) {
      setColumn(next);
      setDirection(first);
    } else if (direction === first) {
      setDirection(first === "ascending" ? "descending" : "ascending");
    } else {
      setColumn(null);
    }
  };

  return { rows: sorted, sort: { column, direction, toggle } };
}

/**
 * A header cell that sorts its column. It keeps the table's own `<th>` look;
 * the label becomes a button with the direction glyph, and `aria-sort`
 * tells assistive technology which column orders the rows.
 */
export function SortHeader<K extends string>({
  sort,
  column,
  first = "ascending",
  align = "start",
  className,
  children,
}: {
  sort: Sort<K>;
  column: K;
  /** Direction of the first click: descending suits metrics such as IV or AUC. */
  first?: SortDirection;
  align?: "start" | "end";
  className?: string;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const active = sort.column === column;
  const Icon = !active ? RiExpandUpDownLine : sort.direction === "ascending" ? RiArrowUpSLine : RiArrowDownSLine;
  return (
    <th aria-sort={active ? sort.direction : "none"} className={cx(align === "end" && "!text-end", className)}>
      <button
        type="button"
        onClick={() => sort.toggle(column, first)}
        title={t("table.sort")}
        className={cx(
          "-mx-1 inline-flex cursor-pointer items-center gap-0.5 rounded-md px-1 outline-none hover:text-text-primary focus-visible:ring-2 focus-visible:ring-border-focus-ring",
          align === "end" && "flex-row-reverse",
          active && "text-text-primary",
        )}
      >
        {children}
        <Icon className={cx("size-3.5 shrink-0", active ? "text-text-secondary" : "text-text-tertiary opacity-60")} aria-hidden />
      </button>
    </th>
  );
}
