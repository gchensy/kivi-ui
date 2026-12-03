"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Chip } from "@/components/base/badges/chip";
import { api, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { useDatasets } from "@/lib/queries";
import type { GradesResult, VersionDetail } from "@/lib/types";

import { ANIMATION, AXIS_LINE, AXIS_TICK, BAR_MAX, BAR_RADIUS, CURSOR_BAND, GRID, Legend, RingDot, tipDatum, TooltipCard, type TipProps } from "./charts/kit";
import { FormError } from "./form-error";
import { ChartPanel, DataTable } from "./panel";
import { SelectField } from "./select-field";
import { Skeleton } from "./states";

type Period = "all" | "train" | "oot";
type Row = GradesResult["grades"][number];

function GradesChart({ rows }: { rows: Row[] }) {
  const i18n = useI18n();
  const { t } = i18n;
  const data = rows.map((r) => ({ ...r, observed: r.bad_rate }));
  const top = Math.max(0.05, ...rows.map((r) => Math.max(r.bad_rate ?? 0, r.mean_probability ?? 0)));
  return (
    <ResponsiveContainer width="100%" height="100%">
      <ComposedChart data={data} margin={{ top: 12, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid {...GRID} />
        <XAxis dataKey="grade" tick={AXIS_TICK} axisLine={AXIS_LINE} tickLine={false} tickMargin={8} />
        <YAxis yAxisId="share" tickFormatter={(v) => i18n.pct(v, 0)} width={44} tick={AXIS_TICK} axisLine={false} tickLine={false} />
        <YAxis yAxisId="rate" orientation="right" domain={[0, top * 1.1]} tickFormatter={(v) => i18n.pct(v, 0)} width={44} tick={AXIS_TICK} axisLine={false} tickLine={false} />
        <Tooltip
          cursor={CURSOR_BAND}
          content={(props: TipProps<Row>) => {
            const d = tipDatum(props);
            if (!d) return null;
            return (
              <TooltipCard
                title={`${t("mdl.grades.grade")} ${d.grade}`}
                rows={[
                  { label: t("mdl.grades.share"), value: i18n.pct(d.share, 1), color: "var(--viz-neutral)" },
                  { label: t("mdl.grades.badRate"), value: i18n.pct(d.bad_rate, 2), color: "var(--viz-2)" },
                  { label: t("mdl.grades.meanPd"), value: i18n.pct(d.mean_probability, 2), color: "var(--viz-1)" },
                ]}
                footer={`${i18n.num(d.count)} · ${t("mdl.grades.jeffreys")} ${d.p_value ?? "—"}`}
              />
            );
          }}
        />
        <Bar yAxisId="share" dataKey="share" fill="var(--viz-neutral)" maxBarSize={BAR_MAX} radius={BAR_RADIUS} {...ANIMATION} />
        <Line yAxisId="rate" dataKey="mean_probability" stroke="var(--viz-1)" strokeWidth={2} strokeDasharray="5 4" connectNulls dot={{ r: 3, fill: "var(--viz-1)" }} activeDot={<RingDot color="var(--viz-1)" />} {...ANIMATION} />
        <Line yAxisId="rate" dataKey="observed" stroke="var(--viz-2)" strokeWidth={2} connectNulls dot={{ r: 3, fill: "var(--viz-2)" }} activeDot={<RingDot color="var(--viz-2)" />} {...ANIMATION} />
      </ComposedChart>
    </ResponsiveContainer>
  );
}

/**
 * How a version's applicants spread over the master scale (grades A to H), and whether each
 * grade's mean model PD holds against the bad rate observed in it (Jeffreys test, as the EBA
 * guidelines use).
 */
export function GradesPanel({ version }: { version: VersionDetail }) {
  const i18n = useI18n();
  const { t } = i18n;
  const datasets = useDatasets();
  const [datasetId, setDatasetId] = useState(version.dataset?.id ?? "");
  const [period, setPeriod] = useState<Period>("all");
  const [periods, setPeriods] = useState<GradesResult["periods"]>({});
  const span = period === "all" ? null : periods[period];
  const body = { dataset_id: datasetId || null, start: span?.[0] ?? null, end: span?.[1] ?? null };
  const query = useQuery({
    queryKey: ["grades", version.id, body],
    queryFn: async ({ signal }) => {
      const result = await api<GradesResult>(`/model-versions/${version.id}/grades`, { body, signal });
      if (period === "all") setPeriods(result.periods);
      return result;
    },
    placeholderData: keepPreviousData,
    retry: false,
  });
  const data = query.data;
  const labelled = (datasets.data ?? []).filter((d) => d.target_column && d.source !== "score");
  const month = (m: string) => i18n.month(m, true);
  const flagged = data?.grades.filter((g) => g.underestimated).map((g) => g.grade) ?? [];

  return (
    <ChartPanel
      title={t("mdl.grades.title")}
      description={t("mdl.grades.desc")}
      chartClassName="h-[260px]"
      legend={
        <div className="flex flex-col gap-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <SelectField
              label={t("mdl.cutoff.dataset")}
              value={datasetId || null}
              onChange={(v) => {
                setDatasetId(v);
                setPeriod("all");
                setPeriods({});
              }}
              options={labelled.map((d) => ({ id: d.id, label: d.name }))}
            />
            <SelectField
              label={t("mdl.cutoff.period")}
              value={period}
              onChange={(v) => setPeriod(v as Period)}
              options={[
                { id: "all", label: t("mdl.cutoff.periods.all") },
                ...(["train", "oot"] as const)
                  .filter((k) => periods[k])
                  .map((k) => ({ id: k, label: t(`mdl.cutoff.periods.${k}`, { start: month(periods[k]![0]), end: month(periods[k]![1]) }) })),
              ]}
            />
          </div>
          {query.error && <FormError message={errorMessage(query.error, t)} />}
          {data && (
            <p className="text-caption-1-regular text-text-tertiary">
              {t("mdl.grades.summary", { rows: i18n.num(data.rows), rate: i18n.pct(data.bad_rate, 2) })}
              {" · "}
              {flagged.length ? t("mdl.grades.flagged", { grades: flagged.join("、") }) : t("mdl.grades.allHold")}
            </p>
          )}
          <Legend
            items={[
              { label: t("mdl.grades.share"), color: "var(--viz-neutral)" },
              { label: t("mdl.grades.badRate"), color: "var(--viz-2)", shape: "line" },
              { label: t("mdl.grades.meanPd"), color: "var(--viz-1)", shape: "dash" },
            ]}
          />
        </div>
      }
      chart={data ? <GradesChart rows={data.grades} /> : <Skeleton className="h-full" />}
      table={
        <DataTable
          columns={[
            { key: "grade", label: t("mdl.grades.grade") },
            { key: "range", label: t("mdl.grades.range"), align: "end" },
            { key: "pd", label: t("mdl.grades.pd"), align: "end" },
            { key: "count", label: t("mdl.grades.count"), align: "end" },
            { key: "share", label: t("mdl.grades.share"), align: "end" },
            { key: "rate", label: t("mdl.grades.badRate"), align: "end" },
            { key: "mean", label: t("mdl.grades.meanPd"), align: "end" },
            { key: "p", label: t("mdl.grades.jeffreys"), align: "end" },
          ]}
          rows={(data?.grades ?? []).map((g) => ({
            key: g.grade,
            cells: {
              grade: (
                <span className="flex items-center gap-2">
                  <span className="font-semibold">{g.grade}</span>
                  {g.underestimated && <Chip variant="subtle" color="rose">{t("mdl.grades.underestimated")}</Chip>}
                </span>
              ),
              range: `${i18n.pct(g.lower, 2)} – ${i18n.pct(g.upper, 2)}`,
              pd: i18n.pct(g.pd, 2),
              count: i18n.num(g.count),
              share: i18n.pct(g.share, 1),
              rate: i18n.pct(g.bad_rate, 2),
              mean: i18n.pct(g.mean_probability, 2),
              p: g.p_value === null ? "—" : String(g.p_value),
            },
          }))}
        />
      }
    />
  );
}
