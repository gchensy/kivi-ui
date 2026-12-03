"use client";

import { RiArrowDownCircleFill, RiArrowUpCircleFill, RiIndeterminateCircleFill } from "@remixicon/react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { Fragment, useState, type ReactNode } from "react";

import { Chip } from "@/components/base/badges/chip";
import { FormError } from "@/components/kivi/form-error";
import { Panel } from "@/components/kivi/panel";
import { SelectField } from "@/components/kivi/select-field";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { indicatorName } from "@/lib/indicators";
import { useDatasets, useModel, useModels } from "@/lib/queries";
import type { CompareResult, CompareSide, TrainResult, VersionDetail, VersionSummary } from "@/lib/types";
import { cx } from "@/utils/cx";

type Period = "all" | "train" | "oot" | "custom";
type Verdict = CompareResult["verdict"];

const LEVELS = ["0.9", "0.95", "0.99"];
/** Errors this panel words itself: the generic messages don't name a baseline. */
const OWN_ERRORS = new Set(["compare_labels", "same_version", "no_baseline"]);
const SIDE_COLOR = { baseline: "var(--viz-2)", version: "var(--viz-1)" } as const;
const VERDICT: Record<Verdict, { box: string; color: string; icon: typeof RiArrowUpCircleFill }> = {
  better: { box: "bg-status-lime-background text-status-lime-text", color: "var(--viz-good)", icon: RiArrowUpCircleFill },
  worse: { box: "bg-status-rose-background text-status-rose-text", color: "var(--viz-critical)", icon: RiArrowDownCircleFill },
  same: { box: "bg-background-secondary-default text-text-secondary", color: "var(--viz-neutral)", icon: RiIndeterminateCircleFill },
};

const trained = (v: VersionSummary) => v.feature_count > 0 && v.status !== "training" && v.status !== "failed";

/** A tick step that leaves about four to six gridlines across `span`. */
function tickStep(span: number): number {
  return [0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2].find((s) => span / s <= 6) ?? 0.25;
}

function ticksOf([lo, hi]: [number, number]): number[] {
  const step = tickStep(hi - lo);
  const out: number[] = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) out.push(Math.round(v / step) * step);
  return out;
}

type Mark = { key: string; label: ReactNode; estimate: number; lower: number; upper: number; color: string; text: string };

/**
 * Point estimates with their intervals on one shared axis, a forest-plot row per mark. Plain
 * positioned elements on the card surface, so both themes come from the viz tokens.
 */
function IntervalChart({ marks, domain, format, zero }: { marks: Mark[]; domain: [number, number]; format: (v: number) => string; zero?: boolean }) {
  const ticks = ticksOf(domain);
  const at = (v: number) => `${((Math.min(Math.max(v, domain[0]), domain[1]) - domain[0]) / (domain[1] - domain[0])) * 100}%`;
  const surface = "var(--color-background-primary-default)";
  const grid = (key: string) => (
    <div key={key} className="pointer-events-none absolute inset-0" aria-hidden>
      {ticks.map((v) => (
        <span key={v} className="absolute inset-y-0 w-px" style={{ left: at(v), background: "var(--viz-grid)" }} />
      ))}
      {zero && <span className="absolute inset-y-0 border-l border-dashed" style={{ left: at(0), borderColor: "var(--viz-tick)" }} />}
    </div>
  );
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] items-center gap-x-3 gap-y-1 sm:grid-cols-[minmax(0,10rem)_minmax(0,1fr)_auto]">
      {marks.map((m) => (
        <Fragment key={m.key}>
          <div className="flex min-w-0 items-center gap-1.5 text-body-2-medium text-text-primary">
            <span className="h-0.5 w-3 shrink-0 rounded-full" style={{ background: m.color }} aria-hidden />
            <span className="min-w-0 truncate">{m.label}</span>
          </div>
          <div className="relative h-8" role="img" aria-label={m.text}>
            {grid(m.key)}
            <span className="absolute top-1/2 h-0.5 -translate-y-1/2 rounded-full" style={{ left: at(m.lower), right: `calc(100% - ${at(m.upper)})`, background: m.color }} aria-hidden />
            {[m.lower, m.upper].map((v, i) => (
              <span key={i} className="absolute top-1/2 h-3 w-0.5 -translate-x-1/2 -translate-y-1/2 rounded-full" style={{ left: at(v), background: m.color }} aria-hidden />
            ))}
            <span
              className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full"
              style={{ left: at(m.estimate), background: m.color, boxShadow: `0 0 0 2px ${surface}` }}
              aria-hidden
            />
          </div>
          <span className="col-start-2 -mt-1 text-caption-1-regular text-text-secondary tabular-nums sm:col-start-auto sm:mt-0 sm:text-end sm:text-body-2-regular">{m.text}</span>
        </Fragment>
      ))}
      <span aria-hidden />
      <div className="relative h-4" aria-hidden>
        {ticks.map((v) => (
          <span key={v} className="absolute -translate-x-1/2 text-caption-1-regular text-text-tertiary tabular-nums" style={{ left: at(v) }}>
            {format(v)}
          </span>
        ))}
      </div>
    </div>
  );
}

/**
 * DeLong's comparison of the version's AUC with a baseline's on the same labelled rows: by
 * default the model's online version, or any trained version of any model. Approval evidence.
 */
export function ModelCompare({ version }: { version: VersionDetail }) {
  const i18n = useI18n();
  const { t } = i18n;
  const datasets = useDatasets();
  const models = useModels();
  const [modelId, setModelId] = useState(version.model.id);
  const [against, setAgainst] = useState<string | null>(null);
  const [datasetId, setDatasetId] = useState(version.dataset?.id ?? "");
  const [period, setPeriod] = useState<Period>("all");
  const [range, setRange] = useState<{ start: string | null; end: string | null }>({ start: null, end: null });
  const [months, setMonths] = useState<string[]>([]);
  const [level, setLevel] = useState("0.95");
  const chosen = useModel(modelId);

  const own = modelId === version.model.id;
  const candidates = (chosen.data?.versions ?? []).filter((v) => v.id !== version.id && trained(v));
  // The model's online version by default; another model's online or newest trained version.
  const fallback = candidates.find((v) => v.status === "online") ?? (own ? undefined : candidates[0]);
  const baseline = candidates.find((v) => v.id === against) ?? fallback ?? null;

  const body = { against: baseline?.id ?? null, dataset_id: datasetId || null, ...range, level: Number(level) };
  const query = useQuery({
    queryKey: ["compare", version.id, body],
    queryFn: ({ signal }) => api<CompareResult>(`/model-versions/${version.id}/compare`, { body, signal }),
    enabled: !!baseline,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const data = baseline ? query.data : undefined;

  // The training periods, as the server reports them: only on the version's own training dataset.
  const evaluation = "features" in version.result ? (version.result as TrainResult).evaluation : {};
  const periods: Partial<Record<"train" | "oot", [string, string]>> = {};
  if (datasetId === version.dataset?.id) {
    for (const k of ["train", "oot"] as const) {
      const span = evaluation[k]?.period;
      if (span) periods[k] = span;
    }
  }
  const month = (m: string) => i18n.month(m, true);
  const labelled = (datasets.data ?? []).filter((d) => d.target_column && d.source !== "score");
  const knownMonths = data?.months.length ? data.months : months;

  const choosePeriod = (next: Period) => {
    setPeriod(next);
    const span = next === "train" || next === "oot" ? periods[next] : undefined;
    if (span) setRange({ start: span[0], end: span[1] });
    else if (next === "all") setRange({ start: null, end: null });
    else {
      setMonths(knownMonths);
      setRange({ start: knownMonths[0] ?? null, end: knownMonths.at(-1) ?? null });
    }
  };

  const f3 = (v: number | null | undefined) => i18n.num(v ?? null, { minimumFractionDigits: 3, maximumFractionDigits: 3 });
  const f4 = (v: number | null | undefined, sign = false) =>
    i18n.num(v ?? null, { minimumFractionDigits: 4, maximumFractionDigits: 4, signDisplay: sign ? "exceptZero" : "auto" });
  const p = (v: number | null) => (v === null ? "—" : v < 0.0001 ? "< 0.0001" : f4(v));
  const pct = (v: number) => i18n.pct(v, Number.isInteger(Math.round(v * 1000) / 10) ? 0 : 1);
  const modelName = (m: { name: string; name_en: string | null }) => indicatorName(m, i18n.locale);
  const sideName = (s: CompareSide) => `${s.code} v${s.version}`;

  let empty: string | null = null;
  if (!baseline && chosen.data) {
    if (!candidates.length) empty = t("mdl.compare.noCandidates");
    else if (version.status === "online") empty = t("mdl.compare.isOnline");
    else empty = t("mdl.compare.noOnline");
  }
  const error = baseline ? query.error : null;
  const errorText = error instanceof ApiError && OWN_ERRORS.has(error.code) ? t(`mdl.compare.errors.${error.code}`) : error ? errorMessage(error, t) : null;

  return (
    <Panel title={t("mdl.compare.title")} description={t("mdl.compare.desc")}>
      <div className="flex flex-col gap-4">
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          <SelectField
            label={t("mdl.compare.model")}
            value={modelId}
            onChange={(v) => {
              setModelId(v);
              setAgainst(null);
            }}
            options={(models.data ?? []).map((m) => ({ id: m.id, label: `${m.code} · ${modelName(m)}` }))}
          />
          <SelectField
            label={t("mdl.compare.baseline")}
            value={baseline?.id ?? null}
            onChange={setAgainst}
            isDisabled={!candidates.length}
            options={candidates.map((v) => ({ id: v.id, label: `v${v.version} · ${t(`mdl.statuses.${v.status}`)}` }))}
          />
          <SelectField
            label={t("mdl.compare.dataset")}
            value={datasetId || null}
            onChange={(v) => {
              setDatasetId(v);
              setPeriod("all");
              setRange({ start: null, end: null });
              setMonths([]);
            }}
            options={labelled.map((d) => ({ id: d.id, label: d.name }))}
          />
          <SelectField
            label={t("mdl.compare.period")}
            value={period}
            onChange={(v) => choosePeriod(v as Period)}
            options={[
              { id: "all", label: t("mdl.cutoff.periods.all") },
              ...(["train", "oot"] as const)
                .filter((k) => periods[k])
                .map((k) => ({ id: k, label: t(`mdl.cutoff.periods.${k}`, { start: month(periods[k]![0]), end: month(periods[k]![1]) }) })),
              ...(knownMonths.length ? [{ id: "custom", label: t("mdl.cutoff.periods.custom") }] : []),
            ]}
          />
          <SelectField label={t("mdl.compare.level")} value={level} onChange={setLevel} options={LEVELS.map((l) => ({ id: l, label: pct(Number(l)) }))} />
        </div>
        {period === "custom" && months.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            <SelectField
              label={t("mdl.cutoff.start")}
              value={range.start}
              onChange={(v) => setRange((r) => ({ start: v, end: r.end && r.end < v ? v : r.end }))}
              options={months.map((m) => ({ id: m, label: month(m) }))}
            />
            <SelectField
              label={t("mdl.cutoff.end")}
              value={range.end}
              onChange={(v) => setRange((r) => ({ start: r.start && r.start > v ? v : r.start, end: v }))}
              options={months.map((m) => ({ id: m, label: month(m) }))}
            />
          </div>
        )}

        {empty && (
          <p className="rounded-xl border border-dashed border-border-button-default px-3 py-6 text-center text-body-regular text-text-tertiary">{empty}</p>
        )}
        <FormError message={errorText} />
        {baseline && !data && !error && <p className="py-10 text-center text-body-regular text-text-tertiary">{t("mdl.compare.running")}</p>}
        {data && <CompareView data={data} fetching={query.isFetching} f3={f3} f4={f4} p={p} pct={pct} sideName={sideName} />}
      </div>
    </Panel>
  );
}

function CompareView({
  data,
  fetching,
  f3,
  f4,
  p,
  pct,
  sideName,
}: {
  data: CompareResult;
  fetching: boolean;
  f3: (v: number | null | undefined) => string;
  f4: (v: number | null | undefined, sign?: boolean) => string;
  p: (v: number | null) => string;
  pct: (v: number) => string;
  sideName: (s: CompareSide) => string;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  const { baseline, version, delong, verdict } = data;
  const level = pct(data.level);
  const tone = VERDICT[verdict];
  const Icon = tone.icon;

  const sides = [
    { key: "baseline" as const, side: baseline },
    { key: "version" as const, side: version },
  ];
  const label = (key: "baseline" | "version", s: CompareSide) => (
    <Link href={`/models/${s.model_id}/v/${s.id}`} className="hover:underline">
      {key === "version" ? `${t("mdl.compare.thisVersion")} · ${sideName(s)}` : sideName(s)}
    </Link>
  );
  const lo = Math.min(baseline.auc_lower, version.auc_lower);
  const hi = Math.max(baseline.auc_upper, version.auc_upper);
  const pad = Math.max((hi - lo) * 0.15, 0.005);
  const aucDomain: [number, number] = [Math.max(0, Math.floor((lo - pad) * 100) / 100), Math.min(1, Math.ceil((hi + pad) * 100) / 100)];
  const reach = Math.max(Math.abs(delong.lower), Math.abs(delong.upper), 0.002) * 1.2;
  const diffDomain: [number, number] = [-reach, reach];

  return (
    <div className={cx("flex flex-col gap-4 transition-opacity", fetching && "opacity-60")}>
      <span className="text-body-2-regular text-text-secondary">
        {data.dataset.name} · {t("mdl.compare.summary", { rows: i18n.num(data.rows), bad: i18n.pct(data.bad_rate, 2) })}
        {data.unlabelled ? ` · ${t("mdl.compare.unlabelled", { n: i18n.num(data.unlabelled) })}` : ""}
      </span>

      <div className={cx("flex items-start gap-2.5 rounded-xl px-3 py-2.5", tone.box)} role="status">
        <Icon className="mt-0.5 size-5 shrink-0" aria-hidden />
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="text-body-semibold">{t(`mdl.compare.verdicts.${verdict}`)}</span>
          <span className="text-body-2-regular">
            {t(`mdl.compare.explain.${verdict}`, {
              level,
              version: version.version,
              baseline: sideName(baseline),
              diff: f4(Math.abs(delong.difference)),
              lower: f4(delong.lower, true),
              upper: f4(delong.upper, true),
            })}
            {` · p = ${p(delong.p_value)}`}
          </span>
        </div>
      </div>

      <div className="grid gap-4 xl:grid-cols-5">
        <section className="flex min-w-0 flex-col gap-3 rounded-xl bg-background-primary-default p-3 shadow-card xl:col-span-3">
          <h3 className="text-body-semibold text-text-primary">AUC · {t("mdl.compare.interval", { level })}</h3>
          <IntervalChart
            domain={aucDomain}
            format={(v) => i18n.num(v, { minimumFractionDigits: 2, maximumFractionDigits: 3 })}
            marks={sides.map(({ key, side }) => ({
              key,
              label: label(key, side),
              estimate: side.auc,
              lower: side.auc_lower,
              upper: side.auc_upper,
              color: SIDE_COLOR[key],
              text: `${f3(side.auc)} (${f3(side.auc_lower)}–${f3(side.auc_upper)})`,
            }))}
          />
        </section>
        <section className="flex min-w-0 flex-col gap-3 rounded-xl bg-background-primary-default p-3 shadow-card xl:col-span-2">
          <h3 className="flex flex-wrap items-baseline gap-x-2 text-body-semibold text-text-primary">
            {t("mdl.compare.difference")}
            <span className="text-caption-1-regular text-text-tertiary">{t("mdl.compare.differenceHint")}</span>
          </h3>
          <IntervalChart
            zero
            domain={diffDomain}
            format={(v) => (Math.abs(v) < 1e-9 ? "0" : i18n.num(v, { maximumFractionDigits: 3, signDisplay: "exceptZero" }))}
            marks={[
              {
                key: "difference",
                label: <span className="text-text-secondary">Δ AUC</span>,
                estimate: delong.difference,
                lower: delong.lower,
                upper: delong.upper,
                color: tone.color,
                text: `${f4(delong.difference, true)} (${f4(delong.lower, true)}–${f4(delong.upper, true)})`,
              },
            ]}
          />
          <dl className="grid grid-cols-3 gap-3 text-body-2-regular">
            {[
              [t("mdl.compare.se"), f4(delong.se)],
              ["z", delong.z === null ? "—" : i18n.num(delong.z, { minimumFractionDigits: 2, maximumFractionDigits: 2 })],
              [t("mdl.compare.pValue"), p(delong.p_value)],
            ].map(([k, v]) => (
              <div key={k} className="flex flex-col">
                <dt className="text-caption-1-medium text-text-tertiary">{k}</dt>
                <dd className="text-body-semibold text-text-primary tabular-nums">{v}</dd>
              </div>
            ))}
          </dl>
        </section>
      </div>

      <div className="overflow-x-auto rounded-xl bg-background-primary-default">
        <table className="bui-table bui-table-sm">
          <thead>
            <tr>
              <th>{t("mdl.compare.version")}</th>
              <th className="!text-end">AUC</th>
              <th className="!text-end">{t("mdl.compare.interval", { level })}</th>
              <th className="!text-end">{t("mdl.compare.se")}</th>
              <th className="!text-end">Gini</th>
              <th className="!text-end">KS</th>
            </tr>
          </thead>
          <tbody>
            {sides.map(({ key, side }) => (
              <tr key={key}>
                <td>
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="h-0.5 w-3 shrink-0 rounded-full" style={{ background: SIDE_COLOR[key] }} aria-hidden />
                    <span className="text-body-2-medium text-text-primary">{label(key, side)}</span>
                    {side.status === "online" && <Chip variant="caption" color="lime">{t("mdl.compare.online")}</Chip>}
                  </span>
                </td>
                <td className="text-end tabular-nums">{f3(side.auc)}</td>
                <td className="text-end tabular-nums">
                  {f3(side.auc_lower)}–{f3(side.auc_upper)}
                </td>
                <td className="text-end tabular-nums">{f4(side.auc_se)}</td>
                <td className="text-end tabular-nums">{f3(side.gini)}</td>
                <td className="text-end tabular-nums">{f3(side.ks)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
