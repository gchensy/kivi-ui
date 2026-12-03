"""A model version's scores on the labelled rows of a dataset, for the analyses of a version page.

Cut-off analysis, grade tables and version comparisons all score a version on a dataset (by
default the one it was trained on), optionally limited to a range of months, and keep the rows
whose outcome is known. Inputs are matched by their uploaded header, as batch scoring does.
"""

from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy.orm import Session

from .analytics.training import score_frame
from .data import store
from .errors import ApiError
from .models import Dataset, ModelVersion


@dataclass
class LabelledSample:
    dataset: Dataset
    frame: pd.DataFrame  # the kept rows, re-indexed from 0: inputs, extra columns and the date
    target: pd.Series  # 0/1 outcome of each kept row
    month: pd.Series | None  # each kept row's month ("2026-03"), without a date column None
    months: list[str]  # every month of the dataset, labelled or not
    unlabelled: int  # rows in the month range without a known outcome
    # Per version (by id): model column -> dataset column. Kept apart, since two versions may use
    # the same column name for different headers.
    inputs: dict[str, dict[str, str]] = field(default_factory=dict)


def trained(version: ModelVersion) -> None:
    if version.status in ("training", "failed") or not version.result.get("features"):
        raise ApiError(409, "invalid_transition", "Only trained versions have scores")


def model_inputs(version: ModelVersion, dataset: Dataset) -> dict[str, str]:
    """The dataset column of each model input; SQL names of non-ASCII headers are positional, so
    they only count for versions trained before headers were kept."""
    names = {c.column_name for c in dataset.columns}
    by_header = {c.name: c.column_name for c in dataset.columns}
    inputs, missing = {}, []
    for f in version.result["features"]:
        header = f.get("header")
        found = by_header.get(header) if header else (f["column"] if f["column"] in names else None)
        if found is None:
            missing.append(header or f["column"])
        else:
            inputs[f["column"]] = found
    if missing:
        raise ApiError(400, "missing_columns", "The dataset lacks inputs of the model", {"columns": missing})
    return inputs


def labelled_sample(
    db: Session,
    versions: list[ModelVersion],
    dataset: Dataset,
    start: str | None = None,
    end: str | None = None,
    extra: tuple[str, ...] = (),
    both_outcomes: bool = True,
) -> LabelledSample:
    """The labelled rows of `dataset` in the month range, with the inputs of every version.

    Raises the API errors a version page shows: no target, missing inputs, no date column for a
    month range, and no labelled rows, or (with `both_outcomes`, for analyses that rank goods
    against bads) rows without both outcomes.
    """
    if not dataset.target_column:
        raise ApiError(400, "no_target", "Choose the target column of this dataset first")
    inputs = {str(version.id): model_inputs(version, dataset) for version in versions}
    if (start or end) and not dataset.date_column:
        raise ApiError(400, "no_date_column", "The dataset has no date column to filter by month")
    wanted = [*(c for found in inputs.values() for c in found.values()), dataset.target_column, *extra]
    if dataset.date_column:
        wanted.append(dataset.date_column)
    frame = store.read_columns(db, dataset, list(dict.fromkeys(wanted)))
    y = store.labels(dataset, frame)
    month = (
        pd.to_datetime(frame[dataset.date_column], errors="coerce").dt.to_period("M").astype("string")
        if dataset.date_column
        else None
    )
    in_range = pd.Series(True, index=frame.index)
    if month is not None and (start or end):
        in_range = month.notna() & (month >= (start or "0000-00")) & (month <= (end or "9999-99"))
    keep = in_range & y.notna()
    if not keep.any():
        raise ApiError(400, "no_labelled_rows", "The chosen months have no labelled rows")
    if both_outcomes and y[keep].nunique() < 2:
        raise ApiError(400, "cutoff_labels", "The chosen rows need both good and bad outcomes")
    return LabelledSample(
        dataset=dataset,
        frame=frame[keep].reset_index(drop=True),
        target=y[keep].astype(int).reset_index(drop=True),
        month=month[keep].reset_index(drop=True) if month is not None else None,
        months=sorted(month.dropna().unique().tolist()) if month is not None else [],
        unlabelled=int((in_range & y.isna()).sum()),
        inputs=inputs,
    )


def scores(version: ModelVersion, sample: LabelledSample) -> pd.DataFrame:
    """The version's score and probability for each kept row."""
    found = sample.inputs[str(version.id)]
    columns = {f["column"]: sample.frame[found[f["column"]]] for f in version.result["features"]}
    return score_frame(version.result, pd.DataFrame(columns, index=sample.frame.index))
