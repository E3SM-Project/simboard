from collections import defaultdict
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    ConfigDict,
    Field,
    computed_field,
    field_validator,
)

from app.common.model_dates import ModelDate
from app.common.schemas.base import CamelInBaseModel, CamelOutBaseModel
from app.features.catalog.enums import (
    ExecutionStatus,
    ExperimentType,
)
from app.features.catalog.schemas.common import (
    ComputeType,
    FilterOptionOut,
    _normalize_optional_text,
    _validate_unique_resources,
)
from app.features.catalog.schemas.resources import (
    ArtifactCreate,
    ArtifactOut,
    ExecutionExternalLinkOut,
    ExternalLinkCreate,
    SourceDirectoryOut,
)
from app.features.machine.schemas import MachineOut
from app.features.user.schemas import UserPreview


class ExecutionCreate(CamelInBaseModel):
    """Schema for creating a new execution."""

    model_config = ConfigDict(extra="forbid")

    # Configuration
    # --------------
    case_id: Annotated[
        UUID, Field(..., description="ID of the Case this execution belongs to")
    ]
    execution_id: Annotated[
        str,
        Field(
            ...,
            description=(
                "Execution identifier for this run, derived from the timing-file "
                "LID (e.g. 1125772.260116-181605). Unique within its case."
            ),
        ),
    ]
    case_hash: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Optional CASE_HASH parsed from env_case.xml. Used to group "
                "related executions or sub-cases within a case; not top-level "
                "case identity."
            ),
        ),
    ]
    description: Annotated[
        str | None, Field(None, description="Optional description of the execution")
    ]
    compset_long_name: Annotated[
        str,
        Field(
            ...,
            min_length=1,
            pattern=r"\S",
            description="Component-set long name from XML COMPSET",
        ),
    ]
    compset_alias: Annotated[
        str | None, Field(None, description="Alias for the component set")
    ]
    grid_alias: Annotated[
        str | None,
        Field(None, description="Selected grid alias from README --res or -res"),
    ]
    grid_long_name: Annotated[
        str,
        Field(
            ...,
            min_length=1,
            pattern=r"\S",
            description="Resolved grid specification from XML GRID",
        ),
    ]

    status: Annotated[
        ExecutionStatus, Field(..., description="Current status of the execution")
    ]
    campaign: Annotated[
        str | None,
        Field(
            None, description="Campaign or run grouping (e.g. historical, amip, tuning)"
        ),
    ]
    experiment_type: Annotated[
        ExperimentType | str | None,
        Field(
            None,
            description=(
                "High-level experiment category (e.g. historical, amip, piControl). "
                "Often aligned with CMIP experiment identifiers."
            ),
        ),
    ]
    initialization_type: Annotated[
        str, Field(..., description="Initialization type for the simulation")
    ]
    # Model timeline
    # --------------
    simulation_start_date: Annotated[
        ModelDate, Field(..., description="Start date of the simulation")
    ]
    simulation_end_date: Annotated[
        ModelDate | None, Field(None, description="Optional end date of the simulation")
    ]
    run_start_date: Annotated[
        datetime | None,
        Field(None, description="Optional start date of the simulation run"),
    ]
    run_end_date: Annotated[
        datetime | None,
        Field(None, description="Optional end date of the simulation run"),
    ]
    compiler: Annotated[
        str | None, Field(None, description="Optional compiler used for the simulation")
    ]
    compute_type: Annotated[
        ComputeType | None,
        Field(
            None,
            description="CPU or GPU execution type when encoded by the machine alias",
        ),
    ]

    # Metadata & audit
    # -----------------
    key_features: Annotated[
        str | None, Field(None, description="Optional key features of the simulation")
    ]
    known_issues: Annotated[
        str | None, Field(None, description="Optional known issues with the simulation")
    ]
    notes_markdown: Annotated[
        str | None,
        Field(None, description="Optional additional notes in markdown format"),
    ]

    # Version control
    # ---------------
    git_repository_source: Annotated[
        str | None, Field(None, description="Original repository value from GIT_CONFIG")
    ]
    git_branch: Annotated[
        str | None,
        Field(
            None, description="Optional Git branch name associated with the execution"
        ),
    ]
    git_tag: Annotated[
        str | None, Field(None, description="Optional Git tag for the execution")
    ]
    git_commit_hash: Annotated[
        str | None,
        Field(
            None, description="Optional Git commit hash associated with the execution"
        ),
    ]
    source_code_path: Annotated[
        str | None,
        Field(None, description="Model source root directory from SRCROOT"),
    ]

    # Provenance & submission
    # -----------------------
    created_by: Annotated[
        UUID | None,
        Field(
            None,
            description="User ID who created the execution, defined at creation time.",
        ),
    ]
    last_updated_by: Annotated[
        UUID | None,
        Field(
            None,
            description="User ID who last updated the execution, defined at update time.",
        ),
    ]
    # Miscellaneous
    # -----------------
    extra: Annotated[
        dict,
        Field(
            default_factory=dict,
            description="Optional extra metadata in flexible dictionary/JSON format",
        ),
    ]
    # Relationships
    # --------------
    artifacts: Annotated[
        list[ArtifactCreate],
        Field(
            default_factory=list,
            description="Optional list of artifacts associated with the execution",
        ),
    ]
    links: Annotated[
        list[ExternalLinkCreate],
        Field(
            default_factory=list,
            description="Optional list of external links associated with the execution",
        ),
    ]

    @field_validator("artifacts")
    @classmethod
    def validate_unique_artifacts(
        cls, value: list[ArtifactCreate]
    ) -> list[ArtifactCreate]:
        return _validate_unique_resources(value, value_attr="uri")

    @field_validator("links")
    @classmethod
    def validate_unique_links(
        cls, value: list[ExternalLinkCreate]
    ) -> list[ExternalLinkCreate]:
        return _validate_unique_resources(value, value_attr="url")


class ExecutionUpdate(CamelInBaseModel):
    """Schema for narrow v1 execution metadata updates."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("status", mode="before")
    @classmethod
    def reject_null_enum_updates(cls, value: Any) -> Any:
        if value is None:
            msg = "Field may be omitted for PATCH requests, but cannot be null."
            raise ValueError(msg)
        return value

    @field_validator("artifacts", "links", mode="before")
    @classmethod
    def reject_null_resource_updates(cls, value: Any) -> Any:
        if value is None:
            msg = "Field may be omitted for PATCH requests, but cannot be null."
            raise ValueError(msg)
        return value

    status: Annotated[
        ExecutionStatus | None,
        Field(None, description="Current status of the execution"),
    ]
    description: Annotated[
        str | None, Field(None, description="Optional description of the execution")
    ]
    campaign: Annotated[
        str | None,
        Field(
            None, description="Campaign or run grouping (e.g. historical, amip, tuning)"
        ),
    ]
    experiment_type: Annotated[
        ExperimentType | str | None,
        Field(
            None,
            description=(
                "High-level experiment category (e.g. historical, amip, piControl). "
                "Often aligned with CMIP experiment identifiers."
            ),
        ),
    ]
    key_features: Annotated[
        str | None, Field(None, description="Optional key features of the simulation")
    ]
    known_issues: Annotated[
        str | None, Field(None, description="Optional known issues with the simulation")
    ]
    notes_markdown: Annotated[
        str | None,
        Field(None, description="Optional additional notes in markdown format"),
    ]
    artifacts: Annotated[
        list[ArtifactCreate] | None,
        Field(
            None,
            description="Full replacement list of artifacts associated with the execution",
        ),
    ]
    links: Annotated[
        list[ExternalLinkCreate] | None,
        Field(
            None,
            description="Full replacement list of external links associated with the execution",
        ),
    ]
    edit_reason: Annotated[
        str | None,
        Field(None, description="Optional reason recorded with metadata changes"),
    ]

    @field_validator("edit_reason", mode="before")
    @classmethod
    def normalize_edit_reason(cls, value: Any) -> Any:
        return _normalize_optional_text(value)

    @field_validator("artifacts")
    @classmethod
    def validate_update_artifacts(
        cls, value: list[ArtifactCreate] | None
    ) -> list[ArtifactCreate] | None:
        if value is None:
            return value
        return _validate_unique_resources(value, value_attr="uri")

    @field_validator("links")
    @classmethod
    def validate_update_links(
        cls, value: list[ExternalLinkCreate] | None
    ) -> list[ExternalLinkCreate] | None:
        if value is None:
            return value
        return _validate_unique_resources(value, value_attr="url")


class ExecutionSummaryOut(CamelOutBaseModel):
    """Lightweight schema for execution summaries nested inside case responses.

    Only includes the fields needed for case-level overview — avoids loading
    heavy relationships (machine, artifacts, links, user objects).
    """

    id: Annotated[
        UUID, Field(..., description="The unique identifier of the execution.")
    ]
    execution_id: Annotated[
        str,
        Field(
            ...,
            description=(
                "Execution identifier for this run, derived from the timing-file "
                "LID. Unique within its case."
            ),
        ),
    ]
    case_hash: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Optional CASE_HASH used to group related executions or "
                "sub-cases within a case."
            ),
        ),
    ]
    compute_type: ComputeType | None = None
    status: Annotated[
        ExecutionStatus, Field(..., description="Current status of the execution")
    ]
    simulation_start_date: Annotated[
        ModelDate, Field(..., description="Start date of the simulation")
    ]
    simulation_end_date: Annotated[
        ModelDate | None, Field(None, description="Optional end date of the simulation")
    ]


class ExecutionSummaryCapabilitiesOut(CamelOutBaseModel):
    """Summary-generation capabilities available for this deployment."""

    llm_available: Annotated[
        bool,
        Field(
            ...,
            description="Whether this deployment can generate LLM-backed summaries.",
        ),
    ]
    auto_generate_deterministic_on_load: Annotated[
        bool,
        Field(
            ...,
            description="Whether deterministic summaries should auto-load on page open.",
        ),
    ]


class ExecutionListItemOut(CamelOutBaseModel):
    """Scalar-only execution row for paginated catalog views."""

    id: UUID
    case_id: UUID
    case_name: str
    case_group: str | None = None
    execution_id: str
    case_hash: str | None = None
    status: ExecutionStatus
    campaign: str | None = None
    experiment_type: str | None = None
    compset_long_name: str
    compset_alias: str | None = None
    grid_alias: str | None
    grid_long_name: str
    initialization_type: str
    simulation_start_date: ModelDate
    simulation_end_date: ModelDate | None = None
    run_start_date: datetime | None = None
    run_end_date: datetime | None = None
    compiler: str | None = None
    compute_type: ComputeType | None = None
    git_branch: str | None = None
    git_tag: str | None = None
    git_commit_hash: str | None = None
    source_code_path: str | None = None
    machine_id: UUID
    machine_name: str
    hpc_username: str
    created_by: UUID | None = None
    last_updated_by: UUID | None = None
    created_at: datetime
    updated_at: datetime


class ExecutionPageOut(CamelOutBaseModel):
    """Paginated execution catalog response."""

    items: list[ExecutionListItemOut]
    total: int
    page: int
    page_size: int


class ExecutionFilterOptionsOut(CamelOutBaseModel):
    """Distinct scalar options supported by execution catalog filters."""

    case_names: list[str]
    case_groups: list[str]
    machine_ids: list[UUID]
    machines: list[FilterOptionOut]
    hpc_usernames: list[str]
    campaigns: list[str]
    experiment_types: list[str]
    compsets: list[str]
    grid_aliases: list[str]
    grid_long_names: list[str]
    initialization_types: list[str]
    compilers: list[str]
    statuses: list[ExecutionStatus]
    git_tags: list[str]
    created_by_ids: list[UUID]
    creators: list[FilterOptionOut]


class ExecutionOut(CamelOutBaseModel):
    """Schema for representing an execution with related entities."""

    source_directories: list[SourceDirectoryOut] = Field(default_factory=list)
    performance_source_directory: SourceDirectoryOut | None = None

    id: Annotated[
        UUID, Field(..., description="The unique identifier of the execution.")
    ]

    # Configuration
    # --------------
    case_id: Annotated[
        UUID, Field(..., description="ID of the Case this execution belongs to")
    ]
    case_name: Annotated[
        str, Field(..., description="Case name (derived from the associated Case)")
    ]
    case_group: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Case group (CASE_GROUP from env_case.xml, derived from Case). "
                "Groups related cases together."
            ),
        ),
    ]
    execution_id: Annotated[
        str,
        Field(
            ...,
            description=(
                "Execution identifier for this run, derived from the timing-file "
                "LID. Unique within its case."
            ),
        ),
    ]
    case_hash: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Optional CASE_HASH parsed from env_case.xml. Used to group "
                "related executions or sub-cases within a case; not top-level "
                "case identity."
            ),
        ),
    ]
    description: Annotated[
        str | None, Field(None, description="Optional description of the execution")
    ]
    compset_long_name: Annotated[
        str,
        Field(..., description="Component-set long name from XML COMPSET"),
    ]
    compset_alias: Annotated[
        str | None, Field(None, description="Alias for the component set")
    ]
    grid_alias: Annotated[
        str | None,
        Field(None, description="Selected grid alias from README --res or -res"),
    ]
    grid_long_name: Annotated[
        str,
        Field(
            ...,
            min_length=1,
            pattern=r"\S",
            description="Resolved grid specification from XML GRID",
        ),
    ]

    # Model setup/context
    # -------------------
    status: Annotated[
        ExecutionStatus, Field(..., description="Current status of the execution")
    ]
    campaign: Annotated[
        str | None,
        Field(
            None, description="Campaign or run grouping (e.g. historical, amip, tuning)"
        ),
    ]
    experiment_type: Annotated[
        ExperimentType | str | None,
        Field(
            None,
            description=(
                "High-level experiment category (e.g. historical, amip, piControl). "
                "Often aligned with CMIP experiment identifiers."
            ),
        ),
    ]
    initialization_type: Annotated[
        str, Field(..., description="Initialization type for the simulation")
    ]
    # Model timeline
    # --------------
    machine_id: Annotated[
        UUID,
        Field(
            ...,
            description="ID of machine in selected case identity (derived from Case)",
        ),
    ]
    simulation_start_date: Annotated[
        ModelDate, Field(..., description="Start date of the simulation")
    ]
    simulation_end_date: Annotated[
        ModelDate | None, Field(None, description="Optional end date of the simulation")
    ]
    run_start_date: Annotated[
        datetime | None,
        Field(None, description="Optional start date of the simulation run"),
    ]
    run_end_date: Annotated[
        datetime | None,
        Field(None, description="Optional end date of the simulation run"),
    ]
    compiler: Annotated[
        str | None, Field(None, description="Optional compiler used for the simulation")
    ]
    compute_type: Annotated[
        ComputeType | None,
        Field(
            None,
            description="CPU or GPU execution type when encoded by the machine alias",
        ),
    ]

    # Metadata & audit
    # -----------------
    key_features: Annotated[
        str | None, Field(None, description="Optional key features of the simulation")
    ]
    known_issues: Annotated[
        str | None, Field(None, description="Optional known issues with the simulation")
    ]
    notes_markdown: Annotated[
        str | None,
        Field(None, description="Optional additional notes in markdown format"),
    ]

    # Version control
    # ---------------
    git_repository_source: Annotated[
        str | None, Field(None, description="Original repository value from GIT_CONFIG")
    ]
    git_branch: Annotated[
        str | None,
        Field(
            None, description="Optional Git branch name associated with the execution"
        ),
    ]
    git_tag: Annotated[
        str | None, Field(None, description="Optional Git tag for the execution")
    ]
    git_commit_hash: Annotated[
        str | None,
        Field(
            None, description="Optional Git commit hash associated with the execution"
        ),
    ]
    source_code_path: Annotated[
        str | None,
        Field(None, description="Model source root directory from SRCROOT"),
    ]

    # Provenance & submission
    # -----------------------
    created_at: Annotated[
        datetime, Field(..., description="Timestamp when the execution was created")
    ]
    created_by: Annotated[
        UUID | None, Field(description="User ID who created the execution.")
    ]
    created_by_user: Annotated[
        UserPreview | None,
        Field(description="Full user info of who created the execution."),
    ]

    updated_at: Annotated[
        datetime,
        Field(..., description="Timestamp when the execution was last updated"),
    ]
    last_updated_by: Annotated[
        UUID | None, Field(description="User ID who last updated the execution.")
    ]
    last_updated_by_user: Annotated[
        UserPreview | None,
        Field(description="Full user info of who last updated the execution."),
    ]
    hpc_username: Annotated[
        str | None,
        Field(
            None,
            description="HPC username in selected case identity (derived from Case)",
        ),
    ]

    # Miscellaneous
    # -----------------
    extra: Annotated[
        dict,
        Field(
            default_factory=dict,
            description="Optional extra metadata in flexible dictionary/JSON format",
        ),
    ]
    summary_capabilities: Annotated[
        ExecutionSummaryCapabilitiesOut,
        Field(
            description=(
                "Deployment-level summary generation capabilities available to the UI."
            )
        ),
    ]

    # Relationships
    # --------------
    machine: Annotated[
        MachineOut, Field(description="Machine on which the execution ran.")
    ]
    artifacts: Annotated[
        list[ArtifactOut],
        Field(
            default_factory=list,
            description="Optional list of artifacts associated with the execution",
        ),
    ]
    links: Annotated[
        list[ExecutionExternalLinkOut],
        Field(
            default_factory=list,
            description="Optional list of external links associated with the execution",
        ),
    ]

    # Computed fields
    # ---------------
    @computed_field(return_type=dict[str, list[ArtifactOut]])
    def grouped_artifacts(self) -> dict[str, list[ArtifactOut]]:
        return self._group_by_kind(self.artifacts)

    @computed_field(return_type=dict[str, list[ExecutionExternalLinkOut]])
    def grouped_links(self) -> dict[str, list[ExecutionExternalLinkOut]]:
        return self._group_by_kind(self.links)

    def _group_by_kind(self, items: list[Any]) -> dict[str, list[Any]]:
        grouped = defaultdict(list)

        for item in items:
            grouped[item.kind].append(item)

        return dict(grouped)
