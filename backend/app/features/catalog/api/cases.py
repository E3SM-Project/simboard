from datetime import datetime, timezone
from uuid import UUID

from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import distinct, func
from sqlalchemy.orm import Session, lazyload, selectinload

from app.common.dependencies import get_database_session
from app.core.database import transaction
from app.features.catalog.builders import replace_case_links
from app.features.catalog.enums import (
    CaseSimulationType,
    ExecutionStatus,
    ExternalLinkKind,
)
from app.features.catalog.history import changed_metadata, snapshot_metadata
from app.features.catalog.mappers import case_list_item_from_row, case_to_detail_out
from app.features.catalog.models import (
    Case,
    Execution,
    ExternalLink,
    MetadataChange,
)
from app.features.catalog.queries import (
    case_execution_count_subquery,
    case_list_ordering,
    case_list_projection,
    completed_execution_summary_subquery,
    creator_filter_options_for_query,
    distinct_query_values,
    execution_count_bounds,
    filtered_case_list_query,
    filtered_cases_for_facets,
    filtered_executions_for_facets,
    get_case_by_identity,
    get_metadata_history,
    machine_filter_options_for_query,
)
from app.features.catalog.queries import (
    get_case as find_case,
)
from app.features.catalog.schemas.case import (
    CaseDetailOut,
    CaseFilterOptionsOut,
    CasePageOut,
    CaseUpdate,
    CatalogOverviewOut,
)
from app.features.catalog.schemas.history import MetadataHistoryPageOut
from app.features.user.manager import can_edit_managed_content, current_active_user
from app.features.user.models import User

case_router = APIRouter(prefix="/cases", tags=["Cases"])


@case_router.get(
    "",
    response_model=CasePageOut,
    responses={
        200: {"description": "List all cases."},
        500: {"description": "Internal server error."},
    },
)
def list_cases(
    db: Session = Depends(get_database_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = Query(None),
    name: str | None = Query(None),
    case_group: str | None = Query(None),
    machine_id: UUID | None = Query(None),
    hpc_username: str | None = Query(None),
    execution_id: str | None = Query(None),
    status_filter: ExecutionStatus | None = Query(None, alias="status"),
    campaign: str | None = Query(None),
    initialization_type: str | None = Query(None),
    compiler: str | None = Query(None),
    git_tag: str | None = Query(None),
    created_by: UUID | None = Query(None),
    simulation_type: CaseSimulationType | None = Query(None),
    recent_execution: bool = Query(
        False,
        description="Only cases with a completed run in the last six calendar months.",
    ),
    past_execution: bool = Query(
        False,
        description=(
            "Only cases whose latest completed run is older than six calendar months."
        ),
    ),
    has_diagnostics: bool = Query(
        False,
        description="Only cases that link to published diagnostics.",
    ),
    min_executions: int | None = Query(
        None, ge=0, description="Only cases with at least this many executions."
    ),
    max_executions: int | None = Query(
        None, ge=0, description="Only cases with at most this many executions."
    ),
    sort_by: str = Query(
        "updated_at",
        pattern=(
            "^(updated_at|created_at|name|case_group|machine_name|hpc_username|"
            "execution_count|latest_run_activity)$"
        ),
    ),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
) -> CasePageOut:
    """Return one lightweight, server-filtered case page."""
    query = filtered_case_list_query(
        db,
        search=search,
        name=name,
        case_group=case_group,
        machine_id=machine_id,
        hpc_username=hpc_username,
        execution_id=execution_id,
        status_filter=status_filter,
        campaign=campaign,
        initialization_type=initialization_type,
        compiler=compiler,
        git_tag=git_tag,
        created_by=created_by,
        simulation_type=simulation_type,
    )
    if has_diagnostics:
        query = query.filter(
            Case.links.any(ExternalLink.kind == ExternalLinkKind.DIAGNOSTIC)
        )
    latest_execution = completed_execution_summary_subquery(db)
    execution_count = case_execution_count_subquery(db)
    rows_query = case_list_projection(query, execution_count, latest_execution)

    cutoff = datetime.now(timezone.utc) - relativedelta(months=6)
    if recent_execution:
        rows_query = rows_query.filter(latest_execution.c.latest_run_activity >= cutoff)
    if past_execution:
        rows_query = rows_query.filter(latest_execution.c.latest_run_activity < cutoff)
    if bounds := execution_count_bounds(db, min_executions, max_executions):
        rows_query = rows_query.filter(*bounds)

    total = rows_query.order_by(None).count()
    ordering = case_list_ordering(
        sort_by, sort_order, execution_count, latest_execution
    )
    rows = (
        rows_query.order_by(*ordering)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return CasePageOut(
        items=[case_list_item_from_row(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@case_router.get("/overview", response_model=CatalogOverviewOut)
def get_catalog_overview(
    db: Session = Depends(get_database_session),
) -> CatalogOverviewOut:
    """Return fixed-size aggregate data used by homepage."""
    total_cases = db.query(func.count(Case.id)).scalar() or 0
    total_executions = db.query(func.count(Execution.id)).scalar() or 0
    latest_submission = db.query(func.max(Execution.created_at)).scalar()
    machine_count_rows = (
        db.query(Case.machine_id, func.count(Case.id)).group_by(Case.machine_id).all()
    )
    machine_counts: dict[UUID, int] = {
        machine_id: count for machine_id, count in machine_count_rows
    }
    execution_count = case_execution_count_subquery(db)
    latest_execution = completed_execution_summary_subquery(db)
    ordering = case_list_ordering(
        "latest_run_activity", "desc", execution_count, latest_execution
    )
    rows = (
        case_list_projection(db.query(Case), execution_count, latest_execution)
        .order_by(*ordering)
        .limit(6)
        .all()
    )
    return CatalogOverviewOut(
        total_cases=total_cases,
        total_executions=total_executions,
        latest_submission=latest_submission,
        machine_counts=machine_counts,
        recent_cases=[case_list_item_from_row(row) for row in rows],
    )


@case_router.get("/filter-options", response_model=CaseFilterOptionsOut)
def get_case_filter_options(
    db: Session = Depends(get_database_session),
    search: str | None = Query(None),
    name: str | None = Query(None),
    case_group: str | None = Query(None),
    machine_id: UUID | None = Query(None),
    hpc_username: str | None = Query(None),
    execution_id: str | None = Query(None),
    status_filter: ExecutionStatus | None = Query(None, alias="status"),
    campaign: str | None = Query(None),
    initialization_type: str | None = Query(None),
    compiler: str | None = Query(None),
    git_tag: str | None = Query(None),
    created_by: UUID | None = Query(None),
    simulation_type: CaseSimulationType | None = Query(None),
    min_executions: int | None = Query(None, ge=0),
    max_executions: int | None = Query(None, ge=0),
) -> CaseFilterOptionsOut:
    """Return scalar case facets constrained by all other active filters."""
    filters = {
        "search": search,
        "name": name,
        "case_group": case_group,
        "machine_id": machine_id,
        "hpc_username": hpc_username,
        "execution_id": execution_id,
        "status": status_filter,
        "campaign": campaign,
        "initialization_type": initialization_type,
        "compiler": compiler,
        "git_tag": git_tag,
        "created_by": created_by,
        "simulation_type": simulation_type,
        "min_executions": min_executions,
        "max_executions": max_executions,
    }

    def case_query(exclude: str):
        return filtered_cases_for_facets(db, filters, exclude=exclude)

    def execution_query(exclude: str):
        return filtered_executions_for_facets(db, filters, exclude=exclude)

    return CaseFilterOptionsOut(
        names=distinct_query_values(case_query("name"), Case.name),
        case_groups=distinct_query_values(case_query("case_group"), Case.case_group),
        hpc_usernames=distinct_query_values(
            case_query("hpc_username"), Case.hpc_username
        ),
        machine_ids=distinct_query_values(case_query("machine_id"), Case.machine_id),
        machines=machine_filter_options_for_query(case_query("machine_id")),
        statuses=distinct_query_values(execution_query("status"), Execution.status),
        campaigns=distinct_query_values(
            execution_query("campaign"), Execution.campaign
        ),
        initialization_types=distinct_query_values(
            execution_query("initialization_type"), Execution.initialization_type
        ),
        compilers=distinct_query_values(
            execution_query("compiler"), Execution.compiler
        ),
        git_tags=distinct_query_values(execution_query("git_tag"), Execution.git_tag),
        created_by_ids=distinct_query_values(
            execution_query("created_by"), Execution.created_by
        ),
        creators=creator_filter_options_for_query(execution_query("created_by")),
    )


@case_router.get(
    "/names",
    response_model=list[str],
    responses={
        200: {"description": "List all case names."},
        500: {"description": "Internal server error."},
    },
)
def list_case_names(db: Session = Depends(get_database_session)) -> list[str]:
    """Return a sorted list of all case names.

    This lightweight endpoint avoids loading nested execution data,
    making it suitable for populating filter dropdowns.

    Parameters
    ----------
    db : Session, optional
        The database session dependency, by default provided by
        `Depends(get_database_session)`.

    Returns
    -------
    list[str]
        Alphabetically sorted case names.
    """
    names = db.query(distinct(Case.name)).order_by(Case.name).all()

    return [n[0] for n in names]


@case_router.get(
    "/resolve",
    response_model=CaseDetailOut,
    responses={
        200: {"description": "Case found."},
        404: {"description": "Case not found."},
        500: {"description": "Internal server error."},
    },
)
def resolve_case(
    machine: str,
    hpc_username: str,
    case_name: str,
    db: Session = Depends(get_database_session),
) -> CaseDetailOut:
    """Retrieve a case by its immutable human-readable identity."""
    case = get_case_by_identity(
        db=db,
        machine_name=machine,
        hpc_username=hpc_username,
        case_name=case_name,
    )

    return case_to_detail_out(case)


@case_router.get(
    "/{case_id}",
    response_model=CaseDetailOut,
    responses={
        200: {"description": "Case found."},
        404: {"description": "Case not found."},
        500: {"description": "Internal server error."},
    },
)
def get_case(
    case_id: UUID, db: Session = Depends(get_database_session)
) -> CaseDetailOut:
    """Retrieve a case by its unique identifier.

    Parameters
    ----------
    case_id : UUID
        The unique identifier of the case to retrieve.
    db : Session, optional
        The database session dependency, by default provided by
        `Depends(get_database_session)`.

    Returns
    -------
    CaseDetailOut
        The case object with nested execution summaries if found.
    """
    return case_to_detail_out(find_case(case_id, db))


@case_router.get(
    "/{case_id}/history",
    response_model=MetadataHistoryPageOut,
    responses={
        200: {"description": "Case metadata history found."},
        404: {"description": "Case not found."},
    },
)
def get_case_history(
    case_id: UUID,
    db: Session = Depends(get_database_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
) -> MetadataHistoryPageOut:
    """Return reverse-chronological managed metadata history for one case."""
    if db.query(Case.id).filter(Case.id == case_id).first() is None:
        raise HTTPException(status_code=404, detail="Case not found")

    return get_metadata_history(
        db,
        entity_type="case",
        entity_id=case_id,
        page=page,
        page_size=page_size,
    )


@case_router.patch(
    "/{case_id}",
    response_model=CaseDetailOut,
    responses={
        200: {"description": "Case updated successfully."},
        401: {"description": "Unauthorized."},
        403: {"description": "Forbidden."},
        404: {"description": "Case not found."},
        422: {"description": "Validation error."},
        500: {"description": "Internal server error."},
    },
)
def update_case(
    case_id: UUID,
    payload: CaseUpdate,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> CaseDetailOut:
    """Partially update allowed user-managed case metadata fields."""
    if not can_edit_managed_content(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Editing case metadata requires SimBoard admin access or "
                "verified E3SM GitHub organization membership."
            ),
        )

    with transaction(db):
        case = (
            db.query(Case)
            .options(lazyload("*"), selectinload(Case.links))
            .filter(Case.id == case_id)
            .with_for_update()
            .one_or_none()
        )

        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")

        audit_fields = set(payload.model_fields_set) - {"edit_reason"}
        previous_metadata = snapshot_metadata(case, audit_fields)
        updates = payload.model_dump(by_alias=False, exclude_unset=True)
        updates.pop("edit_reason", None)
        updates.pop("links", None)
        for field, value in updates.items():
            setattr(case, field, value)

        if "links" in payload.model_fields_set:
            replace_case_links(case, payload.links or [])

        current_metadata = snapshot_metadata(case, audit_fields)
        changes = changed_metadata(previous_metadata, current_metadata)
        if changes:
            now = datetime.now(timezone.utc)
            case.updated_at = now
            db.add(case)
            db.add_all(
                [
                    MetadataChange(
                        entity_type="case",
                        entity_id=case.id,
                        field_name=field_name,
                        old_value=old_value,
                        new_value=new_value,
                        editor_id=user.id,
                        changed_at=now,
                        reason=payload.edit_reason,
                    )
                    for field_name, old_value, new_value in changes
                ]
            )
            db.flush()
        else:
            db.rollback()

    db.expire_all()
    case_loaded = (
        db.query(Case)
        .options(
            selectinload(Case.machine),
            selectinload(Case.executions),
            selectinload(Case.source_directories),
            selectinload(Case.links).selectinload(
                ExternalLink.diagnostic_provenance_state
            ),
        )
        .filter(Case.id == case_id)
        .one_or_none()
    )

    if case_loaded is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load updated case.",
        )

    return case_to_detail_out(case_loaded)
