"""Versions waiting for an administrator's approval: the reviewers' inbox."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from ..config import get_settings
from ..data_schemas import Person
from ..deps import AdminUser, Db
from ..models import ModelVersion, RiskModel, Strategy, StrategyVersion, User

router = APIRouter(tags=["reviews"])


class ReviewItem(BaseModel):
    kind: Literal["model", "strategy"]
    id: uuid.UUID
    parent_id: uuid.UUID
    code: str
    name: str
    name_en: str | None
    version: int
    submitter: Person | None
    submitted_at: datetime | None


@router.get("/reviews", response_model=list[ReviewItem])
def list_reviews(user: AdminUser, db: Db) -> list[ReviewItem]:
    """Model and strategy versions in review that this administrator may approve, oldest first.

    Under the four-eyes rule a version's author and submitter cannot approve
    it, so it waits in someone else's inbox instead.

    Every administrator's bell polls this, so it reads only the columns it returns, in one query
    per kind: a version row also holds the whole training result or rule definition.
    """
    four_eyes = get_settings().require_four_eyes
    items: list[ReviewItem] = []
    for kind, table, parent, link in (
        ("model", ModelVersion, RiskModel, ModelVersion.model_id),
        ("strategy", StrategyVersion, Strategy, StrategyVersion.strategy_id),
    ):
        query = (
            select(
                table.id,
                parent.id.label("parent_id"),
                parent.code,
                parent.name,
                parent.name_en,
                table.version,
                table.submitted_at,
                User.id.label("submitter_id"),
                User.username,
                User.display_name,
            )
            .join(parent, parent.id == link)
            .outerjoin(User, User.id == table.submitted_by)
            .where(table.status == "in_review")
        )
        if four_eyes:
            query = query.where(
                table.created_by.is_distinct_from(user.id), table.submitted_by.is_distinct_from(user.id)
            )
        for row in db.execute(query):
            submitter = (
                Person(id=row.submitter_id, username=row.username, display_name=row.display_name)
                if row.submitter_id
                else None
            )
            items.append(
                ReviewItem(
                    kind=kind,
                    id=row.id,
                    parent_id=row.parent_id,
                    code=row.code,
                    name=row.name,
                    name_en=row.name_en,
                    version=row.version,
                    submitter=submitter,
                    submitted_at=row.submitted_at,
                )
            )
    items.sort(key=lambda item: (item.submitted_at is None, item.submitted_at or datetime.min))
    return items
