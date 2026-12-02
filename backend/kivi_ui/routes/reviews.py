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
from ..models import ModelVersion, StrategyVersion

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
    """
    four_eyes = get_settings().require_four_eyes
    items: list[ReviewItem] = []
    for kind, table in (("model", ModelVersion), ("strategy", StrategyVersion)):
        for version in db.scalars(select(table).where(table.status == "in_review")).unique():
            if four_eyes and user.id in {version.created_by, version.submitted_by}:
                continue
            parent = version.model if kind == "model" else version.strategy
            items.append(
                ReviewItem(
                    kind=kind,
                    id=version.id,
                    parent_id=parent.id,
                    code=parent.code,
                    name=parent.name,
                    name_en=parent.name_en,
                    version=version.version,
                    submitter=Person.model_validate(version.submitter) if version.submitter else None,
                    submitted_at=version.submitted_at,
                )
            )
    items.sort(key=lambda item: (item.submitted_at is None, item.submitted_at or datetime.min))
    return items
