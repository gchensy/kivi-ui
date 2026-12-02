"use client";

import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { useI18n } from "@/lib/i18n/provider";
import type { CutoffRow } from "@/lib/types";

import { ANIMATION, AXIS_LINE, AXIS_TICK, CURSOR_LINE, GRID, RingDot, tipDatum, TooltipCard, type TipProps } from "./kit";

/**
 * The trade-off of a decline line on the score: the approval rate falls and the bad rate of the
 * approved book falls with it as the cut-off rises. The chosen and the current cut-offs are marked.
 */
export function CutoffChart({ rows, chosen, current }: { rows: CutoffRow[]; chosen: number | null; current: number[] }) {
  const i18n = useI18n();
  const { t } = i18n;
  const data = rows.map((r) => ({ ...r }));
  const worst = Math.max(...rows.map((r) => r.approved_bad_rate ?? 0), 0.01);
  const top = Math.ceil((worst * 1.15) / 0.01) * 0.01;
  return (
    <ResponsiveContainer width="100%" height="100%">
      <LineChart data={data} margin={{ top: 22, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid {...GRID} />
        <XAxis
          type="number"
          dataKey="threshold"
          domain={["dataMin", "dataMax"]}
          tick={AXIS_TICK}
          axisLine={AXIS_LINE}
          tickLine={false}
          tickMargin={8}
          minTickGap={24}
          allowDecimals={false}
        />
        <YAxis yAxisId="rate" domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tickFormatter={(v) => i18n.pct(v, 0)} width={44} tick={AXIS_TICK} axisLine={false} tickLine={false} />
        <YAxis
          yAxisId="bad"
          orientation="right"
          domain={[0, top]}
          tickFormatter={(v) => i18n.pct(v, 1)}
          width={52}
          tick={AXIS_TICK}
          axisLine={false}
          tickLine={false}
        />
        {current.map((x) => (
          <ReferenceLine
            key={`current-${x}`}
            yAxisId="rate"
            x={x}
            stroke="var(--viz-tick)"
            strokeDasharray="3 3"
            label={{ value: `${t("mdl.cutoff.current")} ${x}`, position: "top", fill: "var(--color-text-secondary)", fontSize: 12 }}
          />
        ))}
        {chosen !== null && !current.includes(chosen) && (
          <ReferenceLine
            yAxisId="rate"
            x={chosen}
            stroke="var(--color-accent-500)"
            strokeWidth={1.5}
            label={{ value: `${t("mdl.cutoff.chosen")} ${chosen}`, position: "top", fill: "var(--color-accent-500)", fontSize: 12 }}
          />
        )}
        <Tooltip
          cursor={CURSOR_LINE}
          content={(props: TipProps<CutoffRow>) => {
            const d = tipDatum(props);
            if (!d) return null;
            return (
              <TooltipCard
                title={`${t("mdl.cutoff.threshold")} < ${d.threshold}`}
                rows={[
                  { label: t("mdl.cutoff.approval"), value: i18n.pct(d.approval_rate, 1), color: "var(--viz-1)" },
                  { label: t("mdl.cutoff.approvedBad"), value: i18n.pct(d.approved_bad_rate, 2), color: "var(--viz-2)" },
                  { label: t("mdl.cutoff.declinedBad"), value: i18n.pct(d.declined_bad_share, 1) },
                ]}
                footer={`${t("mdl.cutoff.approved")} ${i18n.num(d.approved)} · ${t("mdl.cutoff.declined")} ${i18n.num(d.declined)}`}
              />
            );
          }}
        />
        <Line
          yAxisId="rate"
          type="monotone"
          dataKey="approval_rate"
          stroke="var(--viz-1)"
          strokeWidth={2}
          dot={rows.length < 3 ? { r: 3, fill: "var(--viz-1)" } : false}
          activeDot={<RingDot color="var(--viz-1)" />}
          {...ANIMATION}
        />
        <Line
          yAxisId="bad"
          type="monotone"
          dataKey="approved_bad_rate"
          stroke="var(--viz-2)"
          strokeWidth={2}
          dot={rows.length < 3 ? { r: 3, fill: "var(--viz-2)" } : false}
          connectNulls
          activeDot={<RingDot color="var(--viz-2)" />}
          {...ANIMATION}
        />
      </LineChart>
    </ResponsiveContainer>
  );
}
