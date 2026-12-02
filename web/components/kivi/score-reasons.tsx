"use client";

import { binLabel } from "@/lib/format";
import { useI18n } from "@/lib/i18n/provider";
import type { ModelScore, ScoreReason } from "@/lib/types";

/** Where the applicant's points sit between the variable's lowest and highest points. */
function barShare(r: ScoreReason): number {
  const low = r.worst ?? Math.min(0, r.points);
  const span = r.best - low;
  return span > 0 ? Math.max(0, Math.min(1, (r.points - low) / span)) : 0;
}

/**
 * The variables that cost an applicant the most points, per model: what an adverse-action notice
 * or a reviewer needs. Each bar places the applicant's points between the variable's lowest and
 * highest points. A value the model never saw earns neutral points and can be a reason too.
 * Decisions logged before reason codes existed carry none, and show nothing.
 */
export function ScoreReasons({ scores }: { scores: Record<string, ModelScore> }) {
  const i18n = useI18n();
  const { t } = i18n;
  const models = Object.entries(scores).filter(([, s]) => s.reasons !== undefined);
  if (!models.length) return null;
  return (
    <section className="flex flex-col gap-2" aria-label={t("dec.reasons")}>
      <div className="flex flex-col gap-0.5">
        <h3 className="text-body-semibold text-text-primary">{t("dec.reasons")}</h3>
        <p className="text-caption-1-regular text-text-tertiary">{t("dec.reasonsDesc")}</p>
      </div>
      {models.map(([code, s]) => (
        <div key={code} className="flex flex-col gap-2 rounded-xl bg-background-secondary-default p-3">
          <div className="flex items-baseline gap-2 text-caption-1-medium text-text-tertiary">
            <span className="font-mono">{code}</span>
            <span className="tabular-nums">
              {t("dec.reasonScore", { score: s.score })}
            </span>
          </div>
          {s.reasons?.length ? (
            <ol className="flex flex-col gap-2">
              {s.reasons.map((r, i) => (
                <li key={r.code} className="grid grid-cols-[1.25rem_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1">
                  <span className="text-caption-1-medium text-text-tertiary tabular-nums">{i + 1}</span>
                  <span className="min-w-0 truncate text-body-2-medium text-text-primary">
                    {i18n.locale === "en-US" && r.name_en ? r.name_en : r.name}
                    <span className="ms-2 text-body-2-regular text-text-secondary">{binLabel(r.group, r.unit ?? null, i18n)}</span>
                    {r.unseen && <span className="ms-2 text-caption-1-regular text-text-tertiary">{t("dec.reasonUnseen")}</span>}
                  </span>
                  <span className="text-body-2-semibold text-status-rose-text tabular-nums">
                    {t("dec.reasonCost", { cost: r.cost })}
                  </span>
                  <span aria-hidden />
                  <span className="flex items-center gap-2">
                    <span className="relative h-1.5 flex-1 overflow-hidden rounded-full bg-background-primary-default">
                      <span
                        className="absolute inset-y-0 start-0 rounded-full"
                        style={{ width: `${barShare(r) * 100}%`, background: "var(--viz-1)" }}
                      />
                    </span>
                    <span className="text-caption-1-regular text-text-tertiary tabular-nums">
                      {r.worst !== undefined
                        ? t("dec.reasonRange", { points: r.points, worst: r.worst, best: r.best })
                        : t("dec.reasonPoints", { points: r.points, best: r.best })}
                    </span>
                  </span>
                  <span aria-hidden />
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-body-2-regular text-text-tertiary">{t("dec.reasonsNone")}</p>
          )}
        </div>
      ))}
    </section>
  );
}
