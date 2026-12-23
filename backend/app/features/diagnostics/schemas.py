from typing import Literal
from uuid import UUID

from pydantic import Field

from app.common.schemas.base import CamelInBaseModel, CamelOutBaseModel

Tool = Literal["e3sm_diags", "mpas_analysis"]


class DiagnosticsRunOut(CamelOutBaseModel):
    """One E3SM Diags or MPAS-Analysis run published for a case."""

    tool: Tool
    url: str
    subsection: str | None = None
    comparison: Literal["model_vs_obs", "model_vs_model"] | None = None
    start_year: int | None = None
    end_year: int | None = None
    ts_start_year: int | None = None
    ts_end_year: int | None = None


class DiagnosticsSourceOut(CamelOutBaseModel):
    """The runs found under one of the case's ``diagnostic`` links."""

    root_url: str
    label: str | None = None
    runs: list[DiagnosticsRunOut]
    partial: bool = False
    error: str | None = None


class CaseDiagnosticsOut(CamelOutBaseModel):
    case_id: UUID
    case_name: str
    sources: list[DiagnosticsSourceOut]


class PanelOut(CamelOutBaseModel):
    """A window onto one panel of a composite image, in image pixels."""

    width: int
    height: int
    top: int
    left: int


class HighlightOut(CamelOutBaseModel):
    """One plot of a case's quick look."""

    key: str
    title: str
    path: str = Field(description="Image path, relative to imageBaseUrl.")
    variable: str | None = None
    reference: str | None = None
    season: str | None = None
    region: str | None = None
    composite: bool = Field(
        True,
        description="A test/reference/difference stack that ``panels`` can "
        "crop; false for a single summary figure.",
    )


class CaseHighlightsOut(CamelOutBaseModel):
    """A short default set of plots from one of the case's E3SM Diags runs."""

    case_id: UUID
    # The run the plots come from; null when the case has none to show.
    run: DiagnosticsRunOut | None = None
    image_base_url: str | None = None
    image_width: int | None = None
    panels: dict[str, PanelOut] = {}
    plots: list[HighlightOut] = []
    partial: bool = False
    error: str | None = None


class CompareRunIn(CamelInBaseModel):
    url: str = Field(min_length=1)
    label: str = ""


class CompareRequest(CamelInBaseModel):
    runs: list[CompareRunIn] = Field(min_length=1, max_length=12)
    set: str | None = Field(
        None, description="Plot set to detail; the first if omitted."
    )
    all_sets: bool = Field(
        False,
        description="Also detail every shared set in ``details``, so a caller "
        "that needs all of them sends one request instead of one per set.",
    )


class CompareRunOut(CamelOutBaseModel):
    url: str
    label: str
    tool: Tool | None = None
    image_base_url: str
    partial: bool = False
    error: str | None = None


class ComparedPlotOut(CamelOutBaseModel):
    key: str
    season: str | None = None
    region: str | None = None
    single_panel: bool = False
    # One entry per requested run, in order; null where it could not be read.
    paths: list[str | None] = Field(
        description="Image path in each run, relative to its imageBaseUrl."
    )
    references: list[str | None] = Field(
        description="What each run compared against: an observation set, or "
        "the reference case of a model-vs-model run."
    )


class GroupOut(CamelOutBaseModel):
    id: str
    title: str
    reference: str
    plots: list[ComparedPlotOut]


class SetSummaryOut(CamelOutBaseModel):
    name: str
    title: str
    plot_count: int
    missing: int


class SetDetailOut(SetSummaryOut):
    image_width: int | None = None
    panels: dict[str, PanelOut] = {}
    groups: list[GroupOut]


class CompareOut(CamelOutBaseModel):
    runs: list[CompareRunOut]
    sets: list[SetSummaryOut]
    set: SetDetailOut | None = None
    # Every shared set in detail, in ``sets`` order; only with ``all_sets``.
    details: list[SetDetailOut] | None = None
