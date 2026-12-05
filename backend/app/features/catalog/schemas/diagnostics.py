from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    Field,
    HttpUrl,
)

from app.common.schemas.base import CamelInBaseModel, CamelOutBaseModel
from app.features.catalog.enums import (
    ExternalLinkKind,
)


class DiagnosticsLinkItem(CamelInBaseModel):
    """Schema for one diagnostic link to attach to a case."""

    name: Annotated[str, Field(..., description="Human-readable diagnostic label.")]
    url: Annotated[HttpUrl, Field(..., description="Diagnostic URL to attach.")]
    kind: Literal[ExternalLinkKind.DIAGNOSTIC] = Field(
        default=ExternalLinkKind.DIAGNOSTIC,
        description="Link type for diagnostics payloads. Must be 'diagnostic'.",
    )


class DiagnosticsLinkRequest(CamelInBaseModel):
    """Schema for linking diagnostics to a resolved case."""

    case_name: Annotated[
        str,
        Field(..., description="Exact case name used to resolve the target case."),
    ]
    machine: Annotated[
        str,
        Field(
            ...,
            description="Exact machine name used alongside case name to resolve the case.",
        ),
    ]
    hpc_username: Annotated[
        str,
        Field(
            ...,
            description="Exact HPC username used alongside case name and machine to resolve the case.",
        ),
    ]
    diagnostics: Annotated[
        list[DiagnosticsLinkItem],
        Field(
            ..., min_length=1, description="Diagnostic links to upsert for the case."
        ),
    ]


class DiagnosticProvenanceMetadata(CamelInBaseModel):
    """Immutable provenance identity supplied by the diagnostics scanner."""

    archive_relative_case_path: Annotated[
        str, Field(..., min_length=1, max_length=1000)
    ]
    settings_filename: Annotated[str, Field(..., min_length=1, max_length=255)]
    provenance_timestamp: datetime
    fingerprint: Annotated[str, Field(..., min_length=1, max_length=128)]


class DiagnosticsScannerLinkRequest(DiagnosticsLinkRequest):
    """Scanner-only diagnostics link request with successful provenance state."""

    provenance: DiagnosticProvenanceMetadata


class DiagnosticProvenanceStateOut(CamelOutBaseModel):
    machine_name: str
    archive_relative_case_path: str
    settings_filename: str
    provenance_timestamp: datetime
    fingerprint: str
    linked_url: str
    submitted_at: datetime
