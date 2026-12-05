from datetime import datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    Field,
    field_validator,
    model_validator,
)

from app.features.ingestion.enums import (
    ExecutionDiscoveryOutcome,
)

# PACE producers use either a bare timestamp or an opaque machine/project prefix.
ARCHIVE_SNAPSHOT_NAME_PATTERN = (
    r"^performance_archive_(?:[A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)+_)?"
    r"\d{4}_\d{2}_\d{2}_\d{2}_\d{2}_\d{2}$"
)


class IngestionStateCase(BaseModel):
    """Known execution state for one ingested case path."""

    processed_execution_ids: Annotated[
        list[str],
        Field(
            ..., description="Sorted execution IDs already persisted for this case path"
        ),
    ]
    fingerprint: Annotated[
        str,
        Field(..., description="Deterministic fingerprint of processed execution IDs"),
    ]


class ExecutionDiscoveryResultEntry(BaseModel):
    """One execution discovery result; rejections can change after revalidation."""

    case_identity: Annotated[str, Field(..., min_length=1)]
    execution_id: Annotated[str, Field(..., min_length=1)]
    outcome: ExecutionDiscoveryOutcome
    errors: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("case_identity", "execution_id")
    @classmethod
    def strip_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Identifier must not be blank")
        return normalized


class ExecutionDiscoveryResultsRequest(BaseModel):
    """Batch of discovery results for one machine."""

    machine_name: Annotated[str, Field(..., min_length=1)]
    results: Annotated[list[ExecutionDiscoveryResultEntry], Field(..., min_length=1)]

    @field_validator("machine_name")
    @classmethod
    def strip_machine_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Machine name must not be blank")
        return normalized

    @model_validator(mode="after")
    def reject_conflicting_results(self) -> "ExecutionDiscoveryResultsRequest":
        outcomes: dict[tuple[str, str], ExecutionDiscoveryOutcome] = {}
        for result in self.results:
            identity = (result.case_identity, result.execution_id)
            prior = outcomes.setdefault(identity, result.outcome)
            if prior != result.outcome:
                raise ValueError(
                    "Same case identity and execution ID cannot have different outcomes"
                )
        return self


class ExecutionDiscoveryResultsResponse(BaseModel):
    """Persistence summary; existing_count includes refreshed rejected rows."""

    inserted_count: int
    existing_count: int


class RejectedExecutionExample(BaseModel):
    """The newest rejected execution in a group."""

    machine_name: str
    case_identity: str
    execution_id: str
    message: str | None


class RejectedExecutionGroup(BaseModel):
    """Rejected executions sharing a site, outcome, and first error.

    ``code`` and ``target`` are None when the first error lacks them, including
    executions rejected without errors.
    """

    site_name: str
    outcome: ExecutionDiscoveryOutcome
    code: str | None
    target: str | None
    executions: int
    cases: int
    new_in_range: int
    latest_detected_at: datetime
    example: RejectedExecutionExample


class RejectedExecutionsResponse(BaseModel):
    """Current rejections grouped by first error, with overall counts."""

    groups: list[RejectedExecutionGroup] = Field(default_factory=list)
    total: int = 0
    new_in_range: int = 0


class ArchiveCheckpointEntry(BaseModel):
    """One completed immutable archive snapshot."""

    archive_month: Annotated[str, Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
    snapshot_name: Annotated[
        str,
        Field(
            ...,
            pattern=ARCHIVE_SNAPSHOT_NAME_PATTERN,
        ),
    ]


class ArchiveCheckpointsRequest(BaseModel):
    """Batch of completed archive snapshots for one machine and archive."""

    machine_name: Annotated[str, Field(..., min_length=1)]
    archive_name: Annotated[str, Field(..., min_length=1)]
    snapshots: Annotated[list[ArchiveCheckpointEntry], Field(..., min_length=1)]

    @field_validator("machine_name", "archive_name")
    @classmethod
    def strip_checkpoint_identity(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Checkpoint identity must not be blank")
        return normalized


class ArchiveCheckpointsResponse(BaseModel):
    """Persistence summary for an archive-checkpoint batch."""

    inserted_count: int
    existing_count: int


class ArchiveCheckpointListResponse(BaseModel):
    """Completed immutable snapshots for one machine and archive."""

    machine_name: str
    archive_name: str
    snapshots: list[ArchiveCheckpointEntry]


class IngestionStateResponse(BaseModel):
    """Database-backed ingestion state for one machine."""

    machine_name: Annotated[
        str,
        Field(..., description="Canonical machine name used for this state lookup"),
    ]
    cases: Annotated[
        dict[str, IngestionStateCase],
        Field(..., description="Case path to processed execution state mapping"),
    ]
    discovery_results: Annotated[
        dict[str, list[ExecutionDiscoveryResultEntry]],
        Field(
            default_factory=dict,
            description="Normalized case identity to discovery results",
        ),
    ]
