"use client";

import { RiFlaskLine } from "@remixicon/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { Chip } from "@/components/base/badges/chip";
import { Button } from "@/components/base/buttons/button";
import { Checkbox } from "@/components/base/checkbox/checkbox";
import { ComboBox, ComboBoxItem } from "@/components/base/combobox/combobox";
import { NumberField } from "@/components/base/number-field/number-field";
import { SegmentedControl, SegmentedControlItem } from "@/components/base/segmented-control/segmented-control";
import { Switch } from "@/components/base/switch/switch";
import { Tag, TagGroup } from "@/components/base/tag-group/tag-group";
import { Textarea } from "@/components/base/textarea/textarea";
import { PageHeader } from "@/components/kivi/app-shell";
import { FormError } from "@/components/kivi/form-error";
import { Panel } from "@/components/kivi/panel";
import { SelectField } from "@/components/kivi/select-field";
import { SortHeader, useSortedRows } from "@/components/kivi/sort";
import { ErrorState, PageSkeleton, Skeleton } from "@/components/kivi/states";
import { api, errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { indicatorName, ivLevel, LEVEL_CHIP } from "@/lib/indicators";
import { useDatasets, useModel } from "@/lib/queries";
import type { IndicatorPage, TrainConfig, VersionDetail } from "@/lib/types";

const DEFAULTS: TrainConfig = {
  oot_months: 3,
  test_ratio: 0.3,
  seed: 42,
  iv_min: 0.02,
  vif_max: 5,
  p_max: 0.05,
  require_positive: true,
  max_features: 12,
  max_variables: null,
  forced: [],
  base_score: 600,
  base_odds: 20,
  pdo: 50,
};

function Step({ n, title, description, children }: { n: number; title: string; description: string; children: React.ReactNode }) {
  return (
    <Panel
      title={
        <span className="flex items-center gap-2.5">
          <span className="flex size-6 items-center justify-center rounded-full bg-linear-to-b from-accent-500 to-accent-600 text-caption-1-semibold text-white">{n}</span>
          {title}
        </span>
      }
      description={description}
    >
      {children}
    </Panel>
  );
}

/**
 * A setting with steppers that keep to its range; clearing the box keeps the last value.
 * Steps are as fine as the backend accepts, because React Aria snaps typed values to them.
 */
function Setting({ label, value, onChange, step = 1, min, max }: { label: string; value: number; onChange: (v: number) => void; step?: number; min?: number; max?: number }) {
  return (
    <NumberField
      label={label}
      value={value}
      onChange={(v) => {
        if (Number.isFinite(v)) onChange(v);
      }}
      step={step}
      minValue={min}
      maxValue={max}
      formatOptions={{ maximumFractionDigits: 3, useGrouping: false }}
    />
  );
}

export default function TrainPage() {
  const i18n = useI18n();
  const { t } = i18n;
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const client = useQueryClient();
  const model = useModel(id);
  const datasets = useDatasets();
  const [datasetId, setDatasetId] = useState<string>("");
  const [config, setConfig] = useState<TrainConfig>(DEFAULTS);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const labelled = (datasets.data ?? []).filter((d) => d.target_column);
  const dataset = labelled.find((d) => d.id === datasetId);

  useEffect(() => {
    if (!datasetId && labelled.length && model.data) {
      const previous = model.data.online?.dataset?.id ?? model.data.latest?.dataset?.id;
      setDatasetId(labelled.find((d) => d.id === previous)?.id ?? labelled[0].id);
    }
  }, [datasetId, labelled, model.data]);

  const indicators = useQuery({
    queryKey: ["indicators", "list", `dataset_id=${datasetId}`],
    queryFn: () => api<IndicatorPage>(`/indicators?dataset_id=${datasetId}`),
    enabled: Boolean(datasetId),
  });
  const items = useMemo(() => (indicators.data?.items ?? []).filter((i) => i.status !== "retired"), [indicators.data]);
  useEffect(() => {
    setPicked(new Set(items.filter((i) => (i.default_scheme?.iv ?? 0) >= 0.02).map((i) => i.id)));
  }, [items]);
  const table = useSortedRows(items, {
    name: (item) => indicatorName(item, i18n.locale),
    category: (item) => t(`ind.categories.${item.category}`),
    iv: (item) => item.default_scheme?.iv,
    scheme: (item) => (item.default_scheme ? t(`ind.methods.${item.default_scheme.method}`) : null),
  });
  const pickedItems = items.filter((item) => picked.has(item.id));
  // Only picked candidates can be forced; unpicking one takes it off the list.
  const forced = (config.forced ?? []).filter((key) => picked.has(key));
  const codeByName = new Map(pickedItems.map((item) => [indicatorName(item, i18n.locale), item.code]));
  const tooManyForced = forced.length > config.max_features || (config.max_variables != null && forced.length > config.max_variables);
  const datasetMonths = dataset?.profile.monthly?.length ?? 0;
  const datasetHasDate = Boolean(dataset?.date_column);
  useEffect(() => {
    setConfig((c) => ({ ...c, oot_months: datasetHasDate ? Math.min(DEFAULTS.oot_months, Math.max(datasetMonths - 1, 0)) : 0 }));
  }, [datasetId, datasetHasDate, datasetMonths]);

  const train = useMutation({
    mutationFn: () =>
      api<VersionDetail>(`/models/${id}/versions`, { body: { dataset_id: datasetId, indicator_ids: [...picked], config: { ...config, forced }, notes } }),
    onSuccess: (version) => {
      client.invalidateQueries({ queryKey: ["models"] });
      router.push(`/models/${id}/v/${version.id}`);
    },
    onError: (err) => setError(errorMessage(err, t)),
  });

  if (model.error) return <ErrorState error={model.error} onRetry={() => model.refetch()} />;
  if (!model.data) return <PageSkeleton variant="detail" />;
  const set = <K extends keyof TrainConfig>(key: K, value: TrainConfig[K]) => setConfig((c) => ({ ...c, [key]: value }));
  const months = dataset?.profile.monthly?.length ?? 0;
  const toggle = (key: string, on: boolean) => {
    const next = new Set(picked);
    if (on) next.add(key);
    else next.delete(key);
    setPicked(next);
  };

  return (
    <>
      <PageHeader
        title={t("mdl.wizardTitle", { name: indicatorName(model.data, i18n.locale) })}
        subtitle={t("mdl.wizardDesc")}
        crumbs={[{ label: indicatorName(model.data, i18n.locale), href: `/models/${id}` }, { label: t("mdl.train") }]}
      />

      <Step n={1} title={t("mdl.step1")} description={t("mdl.step1Desc")}>
        <div className="grid gap-4 md:grid-cols-4">
          <SelectField
            className="md:col-span-2"
            label={t("mdl.dataset")}
            value={datasetId}
            onChange={setDatasetId}
            options={labelled.map((d) => ({ id: d.id, label: `${d.name} · ${i18n.num(d.row_count)}` }))}
          />
          <SelectField
            label={t("mdl.ootMonths")}
            value={String(config.oot_months)}
            onChange={(v) => set("oot_months", Number(v))}
            isDisabled={!dataset?.date_column}
            hint={dataset && !dataset.date_column ? t("mdl.noDateHint") : undefined}
            options={[0, 1, 2, 3, 4, 6].filter((n) => n < Math.max(months, 1)).map((n) => ({ id: String(n), label: n ? `${n}` : t("mdl.ootNone") }))}
          />
          <div className="flex flex-col gap-1.5">
            <span className="text-body-medium text-text-secondary">{t("mdl.testRatio")}</span>
            <SegmentedControl aria-label={t("mdl.testRatio")} selectedKeys={new Set([String(config.test_ratio)])} onSelectionChange={(keys) => set("test_ratio", Number([...keys][0] ?? 0.3))}>
              {["0", "0.2", "0.3"].map((r) => (
                <SegmentedControlItem key={r} id={r}>{i18n.pct(Number(r), 0)}</SegmentedControlItem>
              ))}
            </SegmentedControl>
          </div>
        </div>
      </Step>

      <Step n={2} title={t("mdl.step2")} description={t("mdl.step2Desc")}>
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Button size="small" variant="secondary" onClick={() => setPicked(new Set(items.filter((i) => (i.default_scheme?.iv ?? 0) >= 0.02).map((i) => i.id)))}>
              {t("mdl.selectStrong")}
            </Button>
            <Button size="small" variant="ghost" onClick={() => setPicked(new Set(items.map((i) => i.id)))}>{t("mdl.selectAll")}</Button>
            <Button size="small" variant="ghost" onClick={() => setPicked(new Set())}>{t("mdl.selectNone")}</Button>
            <span className="ms-auto text-body-2-medium text-text-secondary">{t("mdl.selected", { n: picked.size })}</span>
          </div>
          {pickedItems.length > 0 && (
            <TagGroup
              aria-label={t("mdl.selected", { n: picked.size })}
              size="small"
              items={pickedItems}
              onRemove={(keys) => setPicked(new Set([...picked].filter((key) => !keys.has(key))))}
            >
              {(item) => {
                const iv = item.default_scheme?.iv;
                return (
                  <Tag id={item.id} textValue={indicatorName(item, i18n.locale)} color={iv === undefined ? "neutral" : LEVEL_CHIP[ivLevel(iv)]}>
                    {indicatorName(item, i18n.locale)}
                  </Tag>
                );
              }}
            </TagGroup>
          )}
          {!indicators.data ? (
            <Skeleton className="h-[240px]" />
          ) : (
            <div className="max-h-[360px] overflow-auto rounded-xl bg-background-primary-default">
              <table className="bui-table bui-table-sm">
                <thead className="sticky top-0 z-10">
                  <tr>
                    <th className="w-8" />
                    <SortHeader sort={table.sort} column="name">{t("ind.indicator")}</SortHeader>
                    <SortHeader sort={table.sort} column="category">{t("ind.category")}</SortHeader>
                    <SortHeader sort={table.sort} column="iv" first="descending" align="end">IV</SortHeader>
                    <SortHeader sort={table.sort} column="scheme">{t("ind.scheme")}</SortHeader>
                  </tr>
                </thead>
                <tbody>
                  {table.rows.map((item) => {
                    const iv = item.default_scheme?.iv ?? null;
                    return (
                      <tr key={item.id}>
                        <td>
                          <Checkbox size="sm" aria-label={item.code} isSelected={picked.has(item.id)} onChange={(on) => toggle(item.id, on)} />
                        </td>
                        <td>
                          <span className="flex flex-col">
                            <span className="text-body-2-medium text-text-primary">{indicatorName(item, i18n.locale)}</span>
                            <code className="font-mono text-caption-2-regular text-text-tertiary">{item.code}</code>
                          </span>
                        </td>
                        <td className="text-text-secondary">{t(`ind.categories.${item.category}`)}</td>
                        <td className="text-end">
                          {iv === null ? "—" : (
                            <span className="flex items-center justify-end gap-2">
                              <span className="tabular-nums">{i18n.num(iv, { minimumFractionDigits: 3, maximumFractionDigits: 3 })}</span>
                              <Chip variant="subtle" color={LEVEL_CHIP[ivLevel(iv)]}>{t(`indicators.levels.${ivLevel(iv)}`)}</Chip>
                            </span>
                          )}
                        </td>
                        <td className="text-text-secondary">{item.default_scheme ? t(`ind.methods.${item.default_scheme.method}`) : t("ind.noScheme")}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </Step>

      <Step n={3} title={t("mdl.step3")} description={t("mdl.step3Desc")}>
        <div className="flex flex-col gap-5">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Setting label={t("mdl.ivMin")} value={config.iv_min} step={0.001} min={0} max={1} onChange={(v) => set("iv_min", v)} />
            <Setting label={t("mdl.vifMax")} value={config.vif_max} step={0.1} min={1} max={100} onChange={(v) => set("vif_max", v)} />
            <Setting label={t("mdl.pMax")} value={config.p_max} step={0.001} min={0.001} max={1} onChange={(v) => set("p_max", v)} />
            <Setting label={t("mdl.maxFeatures")} value={config.max_features} min={1} max={40} onChange={(v) => set("max_features", Math.round(v))} />
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <NumberField
              label={t("mdl.maxVariables")}
              value={config.max_variables ?? Number.NaN}
              placeholder={t("mdl.noLimit")}
              onChange={(v) => set("max_variables", Number.isFinite(v) ? Math.round(v) : null)}
              minValue={1}
              maxValue={40}
              formatOptions={{ maximumFractionDigits: 0, useGrouping: false }}
            />
            <ComboBox
              className="sm:col-span-1 lg:col-span-3"
              label={t("mdl.forced")}
              hint={t("mdl.forcedHint")}
              placeholder={t("mdl.forcedPlaceholder")}
              selectionMode="multiple"
              defaultItems={pickedItems}
              // Match the code too: Chinese names don't contain it.
              defaultFilter={(text, input) => {
                const needle = input.trim().toLocaleLowerCase();
                return !needle || text.toLocaleLowerCase().includes(needle) || (codeByName.get(text) ?? "").includes(needle);
              }}
              value={forced}
              onChange={(keys) => set("forced", keys.map(String))}
              emptyMessage={t("common.noData")}
            >
              {(item) => (
                <ComboBoxItem id={item.id} textValue={indicatorName(item, i18n.locale)}>
                  <span className="truncate">{indicatorName(item, i18n.locale)}</span>
                  <code className="ms-auto shrink-0 font-mono text-caption-2-regular text-text-tertiary">{item.code}</code>
                </ComboBoxItem>
              )}
            </ComboBox>
          </div>
          <Switch isSelected={config.require_positive} onChange={(on) => set("require_positive", on)}>
            {t("mdl.requirePositive")}
          </Switch>
          <div className="grid gap-4 sm:grid-cols-3">
            <Setting label={t("mdl.baseScore")} value={config.base_score} min={100} max={1000} onChange={(v) => set("base_score", Math.round(v))} />
            <Setting label={t("mdl.baseOdds")} value={config.base_odds} step={0.1} min={0.1} max={1000} onChange={(v) => set("base_odds", v)} />
            <Setting label={t("mdl.pdo")} value={config.pdo} step={0.1} min={0.1} max={200} onChange={(v) => set("pdo", v)} />
          </div>
          <p className="text-body-2-regular text-text-tertiary">{t("mdl.scalePreview", { base: config.base_score, odds: config.base_odds, pdo: config.pdo })}</p>
          <Textarea label={t("mdl.notes")} value={notes} onChange={setNotes} rows={2} />
          <FormError message={error ?? (!datasetId ? t("mdl.needDataset") : tooManyForced ? t("mdl.forcedTooMany") : null)} />
          <div className="flex justify-end">
            <Button leadingIcon={RiFlaskLine} disabled={!datasetId || !picked.size || tooManyForced || train.isPending} onClick={() => train.mutate()}>
              {train.isPending ? t("mdl.starting") : t("mdl.start")}
            </Button>
          </div>
        </div>
      </Step>
    </>
  );
}
