from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from app.common.schemas.base import CamelOutBaseModel
from app.features.user.schemas import UserPreview


class MetadataChangeOut(CamelOutBaseModel):
    """Append-only record for one managed metadata field change."""

    id: UUID
    entity_type: Literal["case", "execution"]
    entity_id: UUID
    field_name: str
    old_value: Any
    new_value: Any
    editor_id: UUID
    editor: UserPreview
    changed_at: datetime
    reason: str | None = None


class MetadataHistoryPageOut(CamelOutBaseModel):
    """Paginated metadata history, with page size measured in change events."""

    items: list[MetadataChangeOut]
    total: int
    page: int
    page_size: int
