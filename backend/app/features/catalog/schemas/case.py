from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    ConfigDict,
    Field,
    field_validator,
)

from app.common.schemas.base import CamelInBaseModel, CamelOutBaseModel
from app.features.catalog.enums import (
    CaseSimulationType,
    ExecutionStatus,
)
from app.features.catalog.schemas.common import (
    FilterOptionOut,
    _normalize_optional_text,
    _validate_unique_resources,
)
from app.features.catalog.schemas.execution import ExecutionSummaryOut
from app.features.catalog.schemas.resources import (
    CaseExecutionArtifactOut,
    ExecutionExternalLinkOut,
    ExternalLinkCreate,
    SourceDirectoryOut,
)


class LatestExecutionSummaryOut(CamelOutBaseModel):
    """Run-derived summary of the deterministically latest completed execution."""

    execution_id: str
    status: ExecutionStatus
    run_start_date: datetime | None = None
    run_end_date: datetime | None = None


class CaseListItemOut(CamelOutBaseModel):
    """Lightweight case row for paginated catalog views."""

    id: UUID
    name: str
    case_group: str | None = None
    simulation_type: CaseSimulationType | None = None
    machine_id: UUID
    machine_name: str
    hpc_username: str
    execution_count: int
    has_diagnostics: bool = False
    created_at: datetime
    updated_at: datetime
    latest_execution: LatestExecutionSummaryOut | None = None


class CasePageOut(CamelOutBaseModel):
    """Paginated case catalog response."""

    items: list[CaseListItemOut]
    total: int
    page: int
    page_size: int


class CaseFilterOptionsOut(CamelOutBaseModel):
    """Distinct scalar options supported by case catalog filters."""

    names: list[str]
    case_groups: list[str]
    hpc_usernames: list[str]
    machine_ids: list[UUID]
    machines: list[FilterOptionOut]
    statuses: list[ExecutionStatus]
    campaigns: list[str]
    initialization_types: list[str]
    compilers: list[str]
    git_tags: list[str]
    created_by_ids: list[UUID]
    creators: list[FilterOptionOut]


class CatalogOverviewOut(CamelOutBaseModel):
    """Fixed-size homepage catalog summary."""

    total_cases: int
    total_executions: int
    latest_submission: datetime | None = None
    machine_counts: dict[UUID, int]
    recent_cases: list[CaseListItemOut]


class CaseSummaryOut(CamelOutBaseModel):
    """Schema for representing a case summary with nested execution summaries."""

    id: Annotated[UUID, Field(..., description="The unique identifier of the case.")]
    name: Annotated[str, Field(..., description="The case name.")]
    case_group: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Optional case group (CASE_GROUP from env_case.xml). "
                "Groups related cases (e.g. ensemble members) together."
            ),
        ),
    ]
    simulation_type: CaseSimulationType | None = None
    diagnostics_tiers: list[CaseSimulationType] = Field(default_factory=list)
    executions: Annotated[
        list[ExecutionSummaryOut],
        Field(
            default_factory=list,
            description="Executions belonging to this case.",
        ),
    ]
    machine_names: Annotated[
        list[str],
        Field(
            default_factory=list,
            description="Unique machine names represented across this case's executions.",
        ),
    ]
    hpc_usernames: Annotated[
        list[str],
        Field(
            default_factory=list,
            description="Unique HPC usernames represented across this case's executions.",
        ),
    ]
    links: Annotated[
        list[ExecutionExternalLinkOut],
        Field(
            default_factory=list,
            description="Optional list of external links associated with the case.",
        ),
    ]
    created_at: Annotated[
        datetime, Field(..., description="Timestamp when the case was created")
    ]
    updated_at: Annotated[
        datetime, Field(..., description="Timestamp when the case was last updated")
    ]


class SimulationCoverageOut(CamelOutBaseModel):
    """Union of half-open simulation intervals, measured in Gregorian years."""

    years: float | None = None
    partial: bool = False
    excluded_execution_count: int = 0


class SimulationDurationOut(CamelOutBaseModel):
    """Cumulative execution time, not the union of simulated date ranges.

    Months use each date's zero-based day divided by its model month length.
    Mixed calendars expose days only. Absent calendars use the stored Gregorian
    date convention and explicitly flag that assumption.
    """

    days: int | None = None
    months: float | None = None
    years: float | None = None
    calendars: list[str] = Field(default_factory=list)
    calendar_assumed: bool = False
    partial: bool = False
    excluded_execution_count: int = 0


class ConfigurationObservationOut(CamelOutBaseModel):
    """An execution's configuration value and ordering timestamp."""

    value: str
    execution_uuid: UUID
    execution_id: str
    run_date: datetime | None = None


class ConfigurationFieldOut(CamelOutBaseModel):
    """Earliest available value, conflicting observations, and missing sources."""

    source: ConfigurationObservationOut | None = None
    differences: list[ConfigurationObservationOut] = Field(default_factory=list)
    missing_execution_ids: list[str] = Field(default_factory=list)


class SharedConfigurationFieldOut(CamelOutBaseModel):
    """Agreement across group baselines; missing groups never imply agreement."""

    value: str | None = None
    varies: bool = False
    incomplete: bool = False
    has_differences: bool = False


class CaseHashConfigurationOut(CamelOutBaseModel):
    """One hash's baseline; hashless executions each retain their own identity."""

    key: str
    case_hash: str | None = None
    execution_ids: list[str]
    configuration: dict[str, ConfigurationFieldOut]
    coverage: SimulationCoverageOut
    simulated_duration: SimulationDurationOut = Field(
        default_factory=SimulationDurationOut
    )


class CaseDetailOut(CaseSummaryOut):
    """Schema for representing full case details used by Case Details."""

    source_directories: list[SourceDirectoryOut] = Field(default_factory=list)
    performance_source_directory: SourceDirectoryOut | None = None
    configuration_groups: list[CaseHashConfigurationOut] = Field(default_factory=list)
    shared_configuration: dict[str, SharedConfigurationFieldOut] = Field(
        default_factory=dict
    )
    simulation_coverage: SimulationCoverageOut = Field(
        default_factory=SimulationCoverageOut
    )
    simulated_duration: SimulationDurationOut = Field(
        default_factory=SimulationDurationOut
    )
    latest_execution: LatestExecutionSummaryOut | None = None

    artifacts: Annotated[
        list[CaseExecutionArtifactOut],
        Field(
            default_factory=list,
            description="Execution-owned artifacts associated with this case.",
        ),
    ]
    description: Annotated[
        str | None, Field(None, description="Optional shared description of the case")
    ]
    key_features: Annotated[
        str | None, Field(None, description="Optional shared key features of the case")
    ]
    known_issues: Annotated[
        str | None, Field(None, description="Optional shared known issues of the case")
    ]
    notes_markdown: Annotated[
        str | None,
        Field(
            None, description="Optional shared notes for the case in markdown format"
        ),
    ]


class CaseUpdate(CamelInBaseModel):
    """Schema for narrow v1 case metadata updates."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("links", mode="before")
    @classmethod
    def reject_null_link_updates(cls, value: Any) -> Any:
        if value is None:
            msg = "Field may be omitted for PATCH requests, but cannot be null."
            raise ValueError(msg)
        return value

    case_group: Annotated[
        str | None,
        Field(
            None,
            description=(
                "Case group shared by all executions. Omit to leave unchanged; send "
                "null to clear. Ingestion may populate a cleared group again."
            ),
        ),
    ]
    description: Annotated[
        str | None, Field(None, description="Optional shared description of the case")
    ]
    key_features: Annotated[
        str | None, Field(None, description="Optional shared key features of the case")
    ]
    known_issues: Annotated[
        str | None, Field(None, description="Optional shared known issues of the case")
    ]
    notes_markdown: Annotated[
        str | None,
        Field(
            None, description="Optional shared notes for the case in markdown format"
        ),
    ]
    simulation_type: Annotated[
        CaseSimulationType | None,
        Field(
            None,
            description=(
                "User-managed case classification. Omit to leave unchanged; send null "
                "to clear."
            ),
        ),
    ]
    links: Annotated[
        list[ExternalLinkCreate] | None,
        Field(
            None,
            description="Full replacement list of external links associated with the case",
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

    @field_validator(
        "case_group",
        "description",
        "key_features",
        "known_issues",
        "notes_markdown",
        mode="before",
    )
    @classmethod
    def normalize_optional_metadata(cls, value: Any) -> Any:
        return _normalize_optional_text(value)

    @field_validator("links")
    @classmethod
    def validate_update_links(
        cls, value: list[ExternalLinkCreate] | None
    ) -> list[ExternalLinkCreate] | None:
        if value is None:
            return value
        return _validate_unique_resources(value, value_attr="url")
