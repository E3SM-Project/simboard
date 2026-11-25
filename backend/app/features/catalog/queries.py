from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import String, and_, asc, desc, distinct, func, or_
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.features.catalog.enums import (
    CaseSimulationType,
    ExecutionStatus,
    ExternalLinkKind,
)
from app.features.catalog.history import EntityType
from app.features.catalog.models import (
    Case,
    Execution,
    ExternalLink,
    MetadataChange,
)
from app.features.catalog.schemas.common import FilterOptionOut
from app.features.catalog.schemas.execution import (
    ExecutionFilterOptionsOut,
    ExecutionListItemOut,
    ExecutionPageOut,
)
from app.features.catalog.schemas.history import MetadataHistoryPageOut
from app.features.machine.models import Machine
from app.features.machine.utils import resolve_machine_by_name
from app.features.user.models import User


def filtered_case_list_query(
    db: Session,
    *,
    search: str | None,
    name: str | None,
    case_group: str | None,
    machine_id: UUID | None,
    hpc_username: str | None,
    execution_id: str | None,
    status_filter: ExecutionStatus | None,
    campaign: str | None,
    initialization_type: str | None,
    compiler: str | None,
    git_tag: str | None,
    created_by: UUID | None,
    simulation_type: CaseSimulationType | None,
):
    """Apply the Case list's scalar and same-execution filters."""
    query = db.query(Case)
    if search:
        query = query.filter(Case.name.ilike(f"%{search.strip()}%"))
    for column, value in (
        (Case.name, name),
        (Case.case_group, case_group),
        (Case.machine_id, machine_id),
        (Case.hpc_username, hpc_username),
    ):
        if value:
            query = query.filter(column == value)
    if simulation_type is not None:
        query = query.filter(Case.simulation_type == simulation_type)

    predicates: list[ColumnElement[bool]] = []
    if execution_id:
        predicates.append(Execution.execution_id.ilike(f"%{execution_id.strip()}%"))
    if status_filter:
        predicates.append(Execution.status == ExecutionStatus(status_filter.value))
    for column, value in (
        (Execution.campaign, campaign),
        (Execution.initialization_type, initialization_type),
        (Execution.compiler, compiler),
        (Execution.git_tag, git_tag),
        (Execution.created_by, created_by),
    ):
        if value is not None:
            predicates.append(column == value)
    if predicates:
        query = query.filter(Case.executions.any(and_(*predicates)))
    return query


def case_execution_count_subquery(db: Session):
    """Return the per-case execution count correlated to a Case row."""
    return (
        db.query(func.count(Execution.id))
        .filter(Execution.case_id == Case.id)
        .correlate(Case)
        .scalar_subquery()
    )


def execution_count_bounds(
    db: Session, min_executions: int | None, max_executions: int | None
) -> list[ColumnElement[bool]]:
    """Predicates bounding each case's total execution count."""
    execution_count = case_execution_count_subquery(db)
    bounds: list[ColumnElement[bool]] = []
    if min_executions is not None:
        bounds.append(execution_count >= min_executions)
    if max_executions is not None:
        bounds.append(execution_count <= max_executions)
    return bounds


def completed_execution_summary_subquery(db: Session):
    """Rank completed runs by actual activity, never audit timestamps."""
    latest_run_activity = func.coalesce(
        Execution.run_end_date, Execution.run_start_date
    )
    return (
        db.query(
            Execution.case_id.label("case_id"),
            Execution.execution_id.label("latest_execution_id"),
            Execution.status.label("latest_execution_status"),
            Execution.run_start_date.label("latest_run_start_date"),
            Execution.run_end_date.label("latest_run_end_date"),
            latest_run_activity.label("latest_run_activity"),
            func.row_number()
            .over(
                partition_by=Execution.case_id,
                order_by=(
                    latest_run_activity.desc().nullslast(),
                    Execution.run_end_date.desc().nullslast(),
                    Execution.run_start_date.desc().nullslast(),
                    Execution.execution_id.collate("C").desc(),
                ),
            )
            .label("latest_execution_rank"),
        )
        .filter(Execution.status == ExecutionStatus.COMPLETED)
        .subquery()
    )


def case_list_projection(query, execution_count, latest_execution):
    """Attach the list projection and optional completed-run summary."""
    return (
        query.join(Case.machine)
        .outerjoin(
            latest_execution,
            and_(
                latest_execution.c.case_id == Case.id,
                latest_execution.c.latest_execution_rank == 1,
            ),
        )
        .with_entities(
            Case.id,
            Case.name,
            Case.case_group,
            Case.simulation_type,
            Case.machine_id,
            Machine.name.label("machine_name"),
            Case.hpc_username,
            execution_count.label("execution_count"),
            Case.links.any(ExternalLink.kind == ExternalLinkKind.DIAGNOSTIC).label(
                "has_diagnostics"
            ),
            Case.created_at,
            Case.updated_at,
            latest_execution.c.latest_execution_id,
            latest_execution.c.latest_execution_status,
            latest_execution.c.latest_run_start_date,
            latest_execution.c.latest_run_end_date,
            latest_execution.c.latest_run_activity,
        )
    )


def case_list_ordering(
    sort_by: str, sort_order: str, execution_count, latest_execution
):
    """Build nullable case-list ordering with a stable Case ID tiebreaker."""
    sort_column = {
        "updated_at": Case.updated_at,
        "created_at": Case.created_at,
        "name": Case.name,
        "case_group": Case.case_group,
        "machine_name": Machine.name,
        "hpc_username": Case.hpc_username,
        "execution_count": execution_count,
        "latest_run_activity": latest_execution.c.latest_run_activity,
    }[sort_by]
    ordering = (
        asc(sort_column).nullslast()
        if sort_order == "asc"
        else desc(sort_column).nullslast()
    )
    return ordering, Case.id.asc()


def list_executions(  # noqa: C901
    *,
    db: Session,
    page: int,
    page_size: int,
    search: str | None,
    case_id: UUID | None,
    case_name: list[str] | None,
    case_group: list[str] | None,
    status_filter: list[ExecutionStatus] | None,
    machine_id: list[UUID] | None,
    hpc_username: list[str] | None,
    campaign: list[str] | None,
    experiment_type: list[str] | None,
    compset_long_name: list[str] | None,
    grid_alias: list[str] | None,
    grid_long_name: list[str] | None,
    initialization_type: list[str] | None,
    compiler: list[str] | None,
    git_tag: list[str] | None,
    created_by: list[UUID] | None,
    sort_by: str,
    sort_order: str,
) -> ExecutionPageOut:
    """Build one lightweight, server-filtered execution page."""
    query = (
        db.query(Execution)
        .join(Case, Case.id == Execution.case_id)
        .join(Machine, Machine.id == Case.machine_id)
    )

    if search:
        term = f"%{search.strip()}%"
        query = query.filter(
            or_(
                Execution.execution_id.ilike(term),
                Case.name.ilike(term),
                Execution.git_branch.ilike(term),
                Execution.git_tag.ilike(term),
                Execution.git_commit_hash.ilike(term),
                Execution.grid_alias.ilike(term),
                Execution.grid_long_name.ilike(term),
                Execution.compset_long_name.ilike(term),
                Execution.compset_alias.ilike(term),
                Machine.name.ilike(term),
            )
        )
    if case_id is not None:
        query = query.filter(Execution.case_id == case_id)
    if case_name:
        query = query.filter(Case.name.in_(case_name))
    if case_group:
        query = query.filter(Case.case_group.in_(case_group))
    if status_filter:
        query = query.filter(Execution.status.in_(status_filter))
    if machine_id:
        query = query.filter(Case.machine_id.in_(machine_id))
    if hpc_username:
        query = query.filter(Case.hpc_username.in_(hpc_username))
    for column, values in (
        (Execution.campaign, campaign),
        (Execution.experiment_type, experiment_type),
        (Execution.compset_long_name, compset_long_name),
        (Execution.grid_alias, grid_alias),
        (Execution.grid_long_name, grid_long_name),
        (Execution.initialization_type, initialization_type),
        (Execution.compiler, compiler),
        (Execution.git_tag, git_tag),
        (Execution.created_by, created_by),
    ):
        if values:
            query = query.filter(column.in_(values))

    total = query.order_by(None).count()
    rows_query = query.with_entities(
        Execution.id,
        Execution.case_id,
        Case.name.label("case_name"),
        Case.case_group,
        Execution.execution_id,
        Execution.case_hash,
        Execution.status,
        Execution.campaign,
        Execution.experiment_type,
        Execution.compset_long_name,
        Execution.compset_alias,
        Execution.grid_alias,
        Execution.grid_long_name,
        Execution.initialization_type,
        Execution.simulation_start_date,
        Execution.simulation_end_date,
        Execution.run_start_date,
        Execution.run_end_date,
        Execution.compiler,
        Execution.compute_type,
        Execution.git_branch,
        Execution.git_tag,
        Execution.git_commit_hash,
        Execution.source_code_path,
        Case.machine_id,
        Machine.name.label("machine_name"),
        Case.hpc_username,
        Execution.created_by,
        Execution.last_updated_by,
        Execution.created_at,
        Execution.updated_at,
    )
    sort_column = {
        "created_at": Execution.created_at,
        "updated_at": Execution.updated_at,
        "execution_id": Execution.execution_id,
        "case_name": Case.name,
        "case_group": Case.case_group,
        "case_hash": Execution.case_hash,
        "campaign": Execution.campaign,
        "experiment_type": Execution.experiment_type,
        "status": Execution.status,
        "git_branch": Execution.git_branch,
        "git_tag": Execution.git_tag,
        "git_commit_hash": Execution.git_commit_hash,
        "simulation_start_date": Execution.simulation_start_date,
        "simulation_end_date": Execution.simulation_end_date,
        "run_start_date": Execution.run_start_date,
        "run_activity": func.coalesce(Execution.run_end_date, Execution.run_start_date),
        "grid_long_name": Execution.grid_long_name,
        "compset_long_name": Execution.compset_long_name,
        "grid_alias": Execution.grid_alias,
        "machine_name": Machine.name,
    }[sort_by]
    ordering = asc(sort_column) if sort_order == "asc" else desc(sort_column)
    if sort_by == "run_activity":
        ordering = ordering.nullslast()
    rows = (
        rows_query.order_by(ordering, Execution.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return ExecutionPageOut(
        items=[ExecutionListItemOut(**row._asdict()) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def get_execution_filter_options(db: Session) -> ExecutionFilterOptionsOut:
    """Build distinct scalar execution filter values."""
    return ExecutionFilterOptionsOut(
        case_names=_distinct_values(db, Case.name),
        case_groups=_distinct_values(db, Case.case_group),
        machine_ids=_distinct_values(db, Case.machine_id),
        machines=_machine_filter_options(db),
        hpc_usernames=_distinct_values(db, Case.hpc_username),
        campaigns=_distinct_values(db, Execution.campaign),
        experiment_types=_distinct_values(db, Execution.experiment_type),
        compsets=_distinct_values(db, Execution.compset_long_name),
        grid_aliases=_distinct_values(db, Execution.grid_alias),
        grid_long_names=_distinct_values(db, Execution.grid_long_name),
        initialization_types=_distinct_values(db, Execution.initialization_type),
        compilers=_distinct_values(db, Execution.compiler),
        statuses=_distinct_values(db, Execution.status),
        git_tags=_distinct_values(db, Execution.git_tag),
        created_by_ids=_distinct_values(db, Execution.created_by),
        creators=_creator_filter_options(db),
    )


def get_execution(
    execution_id: UUID,
    db: Session,
    *,
    entity_label: str,
) -> Execution:
    execution = (
        execution_detail_query(db).filter(Execution.id == execution_id).one_or_none()
    )

    if execution is None:
        raise HTTPException(
            status_code=404,
            detail=f"{entity_label.capitalize()} not found",
        )

    return execution


def case_detail_query(db: Session):
    """Return a case detail query with all data required by its response."""
    return (
        db.query(Case)
        .options(
            selectinload(Case.machine),
            selectinload(Case.executions).selectinload(Execution.artifacts),
            selectinload(Case.source_directories),
        )
        .options(
            selectinload(Case.links).selectinload(
                ExternalLink.diagnostic_provenance_state
            )
        )
    )


def get_case(case_id: UUID, db: Session) -> Case:
    """Retrieve a case by its immutable internal identifier."""
    case = case_detail_query(db).filter(Case.id == case_id).one_or_none()

    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")

    return case


def get_case_by_identity(
    *,
    db: Session,
    machine_name: str,
    hpc_username: str,
    case_name: str,
) -> Case:
    """Retrieve a case by its immutable machine, user, and name identity."""
    machine = resolve_machine_by_name(db, machine_name)

    if machine is None:
        raise HTTPException(status_code=404, detail="Case not found")

    case = (
        case_detail_query(db)
        .filter(Case.machine_id == machine.id)
        .filter(Case.hpc_username == hpc_username)
        .filter(Case.name == case_name)
        .one_or_none()
    )

    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")

    return case


def _distinct_values(db: Session, column) -> list:
    """Return sorted non-null scalar values for a filter-option column."""
    return [
        value
        for (value,) in db.query(distinct(column))
        .filter(column.is_not(None))
        .order_by(column)
        .all()
    ]


def distinct_query_values(query, column) -> list:
    """Return sorted non-null values from an already constrained query."""
    return [
        value
        for (value,) in query.with_entities(distinct(column))
        .filter(column.is_not(None))
        .order_by(column)
        .all()
    ]


def filtered_cases_for_facets(db: Session, filters: dict, *, exclude: str):
    """Apply list-case semantics while omitting one facet's own filter."""
    query = db.query(Case)
    if filters["search"] and exclude != "search":
        query = query.filter(Case.name.ilike(f"%{filters['search'].strip()}%"))
    for key, column in (
        ("name", Case.name),
        ("case_group", Case.case_group),
        ("machine_id", Case.machine_id),
        ("hpc_username", Case.hpc_username),
        ("simulation_type", Case.simulation_type),
    ):
        if filters[key] is not None and exclude != key:
            query = query.filter(column == filters[key])

    predicates = _case_execution_facet_predicates(filters, exclude=exclude)
    if predicates:
        query = query.filter(Case.executions.any(and_(*predicates)))
    return _with_execution_count_bounds(db, query, filters)


def filtered_executions_for_facets(db: Session, filters: dict, *, exclude: str):
    """Return executions matching the same-case execution filter semantics."""
    query = db.query(Execution).join(Case)
    if filters["search"] and exclude != "search":
        query = query.filter(Case.name.ilike(f"%{filters['search'].strip()}%"))
    for key, column in (
        ("name", Case.name),
        ("case_group", Case.case_group),
        ("machine_id", Case.machine_id),
        ("hpc_username", Case.hpc_username),
        ("simulation_type", Case.simulation_type),
    ):
        if filters[key] is not None and exclude != key:
            query = query.filter(column == filters[key])
    predicates = _case_execution_facet_predicates(filters, exclude=exclude)
    if predicates:
        query = query.filter(*predicates)
    return _with_execution_count_bounds(db, query, filters)


def _with_execution_count_bounds(db: Session, query, filters: dict):
    """Keep facets to cases inside the active execution-count bounds."""
    bounds = execution_count_bounds(
        db, filters.get("min_executions"), filters.get("max_executions")
    )
    return query.filter(*bounds) if bounds else query


def _case_execution_facet_predicates(filters: dict, *, exclude: str):
    """Build execution predicates shared by case and execution facet queries."""
    predicates: list[ColumnElement[bool]] = []
    if filters["execution_id"] and exclude != "execution_id":
        predicates.append(
            Execution.execution_id.ilike(f"%{filters['execution_id'].strip()}%")
        )
    for key, column in (
        ("status", Execution.status),
        ("campaign", Execution.campaign),
        ("initialization_type", Execution.initialization_type),
        ("compiler", Execution.compiler),
        ("git_tag", Execution.git_tag),
        ("created_by", Execution.created_by),
    ):
        if filters[key] is not None and exclude != key:
            predicates.append(column == filters[key])
    return predicates


def _machine_filter_options(db: Session) -> list[FilterOptionOut]:
    """Return machines referenced by catalog cases with display names."""
    rows = (
        db.query(Machine.id, Machine.name)
        .join(Case, Case.machine_id == Machine.id)
        .distinct()
        .order_by(Machine.name, Machine.id)
        .all()
    )
    return [
        FilterOptionOut(value=str(machine_id), label=name) for machine_id, name in rows
    ]


def machine_filter_options_for_query(query) -> list[FilterOptionOut]:
    """Return machine options represented by a constrained case query."""
    rows = (
        query.join(Machine, Machine.id == Case.machine_id)
        .with_entities(Machine.id, Machine.name)
        .distinct()
        .order_by(Machine.name, Machine.id)
        .all()
    )
    return [
        FilterOptionOut(value=str(machine_id), label=name) for machine_id, name in rows
    ]


def _creator_filter_options(db: Session) -> list[FilterOptionOut]:
    """Return execution creators with stable IDs and email labels."""
    rows = (
        db.query(User.id, User.email)  # ty: ignore[no-matching-overload] -- SQLAlchemy mapped descriptors are not recognized as query columns.
        .join(Execution, Execution.created_by == User.id)
        .distinct()
        .order_by(User.email, User.id)
        .all()
    )
    return [FilterOptionOut(value=str(user_id), label=email) for user_id, email in rows]


def creator_filter_options_for_query(query) -> list[FilterOptionOut]:
    """Return creator options represented by a constrained execution query."""
    rows = (
        query.join(User, Execution.created_by == User.id)
        .with_entities(User.id, User.email)
        .distinct()
        .order_by(User.email, User.id)
        .all()
    )
    return [FilterOptionOut(value=str(user_id), label=email) for user_id, email in rows]


def get_metadata_history(
    db: Session,
    *,
    entity_type: EntityType,
    entity_id: UUID,
    page: int,
    page_size: int,
) -> MetadataHistoryPageOut:
    event_query = (
        db.query(
            MetadataChange.changed_at,
            MetadataChange.editor_id,
            MetadataChange.reason,
            func.max(MetadataChange.id.cast(String)).label("sort_id"),
        )
        .filter(
            MetadataChange.entity_type == entity_type,
            MetadataChange.entity_id == entity_id,
        )
        .group_by(
            MetadataChange.changed_at,
            MetadataChange.editor_id,
            MetadataChange.reason,
        )
    )
    total = db.query(func.count()).select_from(event_query.subquery()).scalar() or 0
    events = (
        event_query.order_by(
            desc(MetadataChange.changed_at),
            desc("sort_id"),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    if not events:
        return MetadataHistoryPageOut(
            items=[],
            total=total,
            page=page,
            page_size=page_size,
        )

    event_filters = [
        and_(
            MetadataChange.changed_at == event.changed_at,
            MetadataChange.editor_id == event.editor_id,
            MetadataChange.reason.is_not_distinct_from(event.reason),
        )
        for event in events
    ]
    items = (
        db.query(MetadataChange)
        .options(joinedload(MetadataChange.editor))
        .filter(
            MetadataChange.entity_type == entity_type,
            MetadataChange.entity_id == entity_id,
            or_(*event_filters),
        )
        .order_by(desc(MetadataChange.changed_at), desc(MetadataChange.id))
        .all()
    )
    return MetadataHistoryPageOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


def execution_detail_query(db: Session):
    return db.query(Execution).options(
        joinedload(Execution.case).joinedload(Case.machine),
        joinedload(Execution.case).selectinload(Case.links),
        selectinload(Execution.artifacts),
        selectinload(Execution.links),
        selectinload(Execution.source_directories),
    )
