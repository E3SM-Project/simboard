from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.common.dependencies import get_database_session
from app.features.catalog import execution_service, queries
from app.features.catalog.enums import (
    ExecutionStatus,
)
from app.features.catalog.mappers import execution_to_out
from app.features.catalog.models import (
    Execution,
)
from app.features.catalog.queries import (
    execution_detail_query,
    get_case_by_identity,
    get_metadata_history,
)
from app.features.catalog.schemas.execution import (
    ExecutionCreate,
    ExecutionFilterOptionsOut,
    ExecutionOut,
    ExecutionPageOut,
    ExecutionUpdate,
)
from app.features.catalog.schemas.history import MetadataHistoryPageOut
from app.features.user.manager import current_active_user
from app.features.user.models import User

execution_router = APIRouter(prefix="/executions", tags=["Executions"])


@execution_router.post(
    "",
    response_model=ExecutionOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "Execution created successfully."},
        400: {"description": "Invalid input."},
        401: {"description": "Unauthorized."},
        422: {"description": "Validation error."},
        500: {"description": "Internal server error."},
    },
)
def create_execution(
    payload: ExecutionCreate,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> ExecutionOut:
    """Create a new execution record."""
    execution = execution_service.create_execution(
        payload,
        db,
        user,
        entity_label="execution",
    )
    return execution_to_out(execution)


@execution_router.get(
    "",
    response_model=ExecutionPageOut,
    responses={
        200: {"description": "List all executions."},
        401: {"description": "Unauthorized."},
        500: {"description": "Internal server error."},
    },
)
def list_executions(
    db: Session = Depends(get_database_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = Query(None),
    case_id: UUID | None = Query(None),
    case_name: list[str] | None = Query(
        None,
        description="Filter executions by exact case name.",
    ),
    case_group: list[str] | None = Query(
        None,
        description="Filter executions by exact case group.",
    ),
    status_filter: list[ExecutionStatus] | None = Query(None, alias="status"),
    machine_id: list[UUID] | None = Query(None),
    hpc_username: list[str] | None = Query(None),
    campaign: list[str] | None = Query(None),
    experiment_type: list[str] | None = Query(None),
    compset_long_name: list[str] | None = Query(None),
    grid_alias: list[str] | None = Query(None),
    grid_long_name: list[str] | None = Query(None),
    initialization_type: list[str] | None = Query(None),
    compiler: list[str] | None = Query(None),
    git_tag: list[str] | None = Query(None),
    created_by: list[UUID] | None = Query(None),
    sort_by: str = Query(
        "created_at",
        pattern=(
            "^(created_at|updated_at|execution_id|case_name|case_hash|campaign|"
            "case_group|experiment_type|status|git_branch|git_tag|"
            "git_commit_hash|simulation_start_date|simulation_end_date|run_start_date|run_activity|"
            "grid_long_name|compset_long_name|grid_alias|machine_name)$"
        ),
    ),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
) -> ExecutionPageOut:
    """Return one lightweight, server-filtered execution page."""
    return queries.list_executions(
        db=db,
        page=page,
        page_size=page_size,
        search=search,
        case_id=case_id,
        case_name=case_name,
        case_group=case_group,
        status_filter=status_filter,
        machine_id=machine_id,
        hpc_username=hpc_username,
        campaign=campaign,
        experiment_type=experiment_type,
        compset_long_name=compset_long_name,
        grid_alias=grid_alias,
        grid_long_name=grid_long_name,
        initialization_type=initialization_type,
        compiler=compiler,
        git_tag=git_tag,
        created_by=created_by,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@execution_router.get(
    "/filter-options",
    response_model=ExecutionFilterOptionsOut,
)
def get_execution_filter_options(
    db: Session = Depends(get_database_session),
) -> ExecutionFilterOptionsOut:
    """Return distinct scalar execution filter values."""
    return queries.get_execution_filter_options(db)


@execution_router.get(
    "/resolve",
    response_model=ExecutionOut,
    responses={
        200: {"description": "Execution found."},
        404: {"description": "Execution not found."},
        500: {"description": "Internal server error."},
    },
)
def resolve_execution(
    machine: str,
    hpc_username: str,
    case_name: str,
    execution_id: str,
    db: Session = Depends(get_database_session),
) -> ExecutionOut:
    """Retrieve an execution by its immutable human-readable identity."""
    case = get_case_by_identity(
        db=db,
        machine_name=machine,
        hpc_username=hpc_username,
        case_name=case_name,
    )
    execution = (
        execution_detail_query(db)
        .filter(Execution.case_id == case.id)
        .filter(Execution.execution_id == execution_id)
        .one_or_none()
    )

    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")

    return execution_to_out(execution)


@execution_router.get(
    "/{execution_id}",
    response_model=ExecutionOut,
    responses={
        200: {"description": "Execution found."},
        401: {"description": "Unauthorized."},
        404: {"description": "Execution not found."},
        500: {"description": "Internal server error."},
    },
)
def get_execution(
    execution_id: UUID,
    db: Session = Depends(get_database_session),
) -> ExecutionOut:
    """Retrieve an execution by its unique identifier."""
    execution = queries.get_execution(execution_id, db, entity_label="execution")
    return execution_to_out(execution)


@execution_router.get(
    "/{execution_id}/history",
    response_model=MetadataHistoryPageOut,
    responses={
        200: {"description": "Execution metadata history found."},
        404: {"description": "Execution not found."},
    },
)
def get_execution_history(
    execution_id: UUID,
    db: Session = Depends(get_database_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
) -> MetadataHistoryPageOut:
    """Return reverse-chronological managed metadata history for one execution."""
    if db.query(Execution.id).filter(Execution.id == execution_id).first() is None:
        raise HTTPException(status_code=404, detail="Execution not found")

    return get_metadata_history(
        db,
        entity_type="execution",
        entity_id=execution_id,
        page=page,
        page_size=page_size,
    )


@execution_router.patch(
    "/{execution_id}",
    response_model=ExecutionOut,
    responses={
        200: {"description": "Execution updated successfully."},
        401: {"description": "Unauthorized."},
        403: {"description": "Forbidden."},
        404: {"description": "Execution not found."},
        422: {"description": "Validation error."},
        500: {"description": "Internal server error."},
    },
)
def update_execution(
    execution_id: UUID,
    payload: ExecutionUpdate,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> ExecutionOut:
    """Partially update allowed user-managed execution fields."""
    execution = execution_service.update_execution(
        execution_id,
        payload,
        db,
        user,
        entity_label="execution",
    )
    return execution_to_out(execution)
