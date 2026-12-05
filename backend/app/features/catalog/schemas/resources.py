from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    Field,
    HttpUrl,
    field_validator,
)

from app.common.schemas.base import CamelInBaseModel, CamelOutBaseModel
from app.features.catalog.enums import (
    ArtifactKind,
    ExternalLinkKind,
    SourceDirectoryKind,
)
from app.features.catalog.schemas.common import (
    _normalize_optional_label,
    _normalize_required_resource_value,
)


class SourceDirectoryOut(CamelOutBaseModel):
    """Observed original performance-data directory."""

    id: UUID
    kind: SourceDirectoryKind
    path: str


class ExternalLinkCreate(CamelInBaseModel):
    """Schema for creating a new External Link."""

    kind: Annotated[
        ExternalLinkKind, Field(..., description="The type of the external link.")
    ]
    url: Annotated[HttpUrl, Field(..., description="The URL of the external link.")]
    label: Annotated[
        str | None, Field(None, description="An optional label for the external link.")
    ]

    @field_validator("label", mode="before")
    @classmethod
    def normalize_label(cls, value: str | None) -> str | None:
        return _normalize_optional_label(value)


class ExecutionExternalLinkOut(CamelOutBaseModel):
    """Canonical external-link contract for execution and case owners."""

    id: UUID
    kind: ExternalLinkKind
    url: HttpUrl
    label: str | None = None
    owner_type: Annotated[
        Literal["execution", "case"],
        Field(
            description=(
                "Owner of this link. Execution-owned links are editable from execution "
                "PATCH; case-owned links are read-only there."
            )
        ),
    ]
    created_at: datetime
    updated_at: datetime


class ArtifactCreate(CamelInBaseModel):
    """Schema for creating a new Artifact."""

    kind: Annotated[ArtifactKind, Field(..., description="The type of the artifact.")]
    uri: Annotated[
        str,
        Field(
            ..., description="The URI or filesystem path where the artifact is located."
        ),
    ]
    label: Annotated[
        str | None, Field(None, description="An optional label for the artifact.")
    ]

    @field_validator("uri", mode="before")
    @classmethod
    def normalize_uri(cls, value: Any) -> str:
        return _normalize_required_resource_value(value, field_name="uri")

    @field_validator("label", mode="before")
    @classmethod
    def normalize_label(cls, value: str | None) -> str | None:
        return _normalize_optional_label(value)


class ArtifactOut(CamelOutBaseModel):
    """Schema for representing an Artifact object."""

    id: Annotated[
        UUID, Field(..., description="The unique identifier of the artifact.")
    ]
    kind: Annotated[ArtifactKind, Field(..., description="The type of the artifact.")]
    uri: Annotated[
        str,
        Field(
            ..., description="The URI or filesystem path where the artifact is located."
        ),
    ]
    label: Annotated[
        str | None, Field(None, description="An optional label for the artifact.")
    ]
    created_at: Annotated[
        datetime, Field(..., description="The timestamp when the artifact was created.")
    ]
    updated_at: Annotated[
        datetime,
        Field(..., description="The timestamp when the artifact was last updated."),
    ]


class CaseExecutionArtifactOut(ArtifactOut):
    """An execution-owned artifact shown in a case-detail response."""

    execution_uuid: Annotated[
        UUID,
        Field(..., description="The unique identifier of the artifact's execution."),
    ]
    execution_id: Annotated[
        str,
        Field(
            ...,
            description="The human-readable identifier of the artifact's execution.",
        ),
    ]
