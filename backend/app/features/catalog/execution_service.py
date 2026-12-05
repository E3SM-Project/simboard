from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, lazyload, selectinload

from app.core.database import transaction
from app.features.catalog.builders import (
    build_artifact_models,
    build_external_link_models,
)
from app.features.catalog.enums import (
    ExecutionStatus,
)
from app.features.catalog.history import changed_metadata, snapshot_metadata
from app.features.catalog.models import (
    Case,
    Execution,
    MetadataChange,
)
from app.features.catalog.queries import execution_detail_query
from app.features.catalog.schemas import (
    ExecutionCreate,
    ExecutionUpdate,
)
from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.models import Ingestion
from app.features.user.manager import can_edit_managed_content
from app.features.user.models import User


def create_execution(
    payload: ExecutionCreate,
    db: Session,
    user: User,
    *,
    entity_label: str,
) -> Execution:
    """Persist one execution."""
    now = datetime.now(timezone.utc)

    # Verify the case exists
    case = db.query(Case).filter(Case.id == payload.case_id).first()
    if not case:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Case '{payload.case_id}' not found.",
        )

    execution_data = payload.model_dump(
        by_alias=False,
        exclude={"artifacts", "links"},
        exclude_unset=True,
    )
    execution_data["status"] = ExecutionStatus(payload.status.value)
    execution = Execution(
        **execution_data,
        created_by=user.id,
        last_updated_by=user.id,
        created_at=now,
        updated_at=now,
    )

    ingestion = Ingestion(
        source_type=IngestionSourceType.BROWSER_UPLOAD,
        source_reference=f"manual_{entity_label}_create",
        machine_id=case.machine_id,
        triggered_by=user.id,
        status=IngestionStatus.SUCCESS,
        created_count=1,
        duplicate_count=0,
        error_count=0,
        created_at=now,
        archive_sha256=None,
    )

    execution.ingestion = ingestion

    if payload.artifacts:
        execution.artifacts.extend(build_artifact_models(payload.artifacts))

    if payload.links:
        execution.links.extend(build_external_link_models(payload.links))

    with transaction(db):
        db.add(execution)
        db.flush()

    # Re-query with relationships loaded
    sim_loaded = (
        execution_detail_query(db).filter(Execution.id == execution.id).one_or_none()
    )

    if sim_loaded is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load newly created {entity_label}.",
        )

    return sim_loaded


def update_execution(
    execution_id: UUID,
    payload: ExecutionUpdate,
    db: Session,
    user: User,
    *,
    entity_label: str,
) -> Execution:
    """Update one execution."""
    if not can_edit_managed_content(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Editing {entity_label} metadata requires SimBoard admin access or "
                "verified E3SM GitHub organization membership."
            ),
        )

    with transaction(db):
        execution = (
            db.query(Execution)
            .options(
                lazyload("*"),
                selectinload(Execution.artifacts),
                selectinload(Execution.links),
            )
            .filter(Execution.id == execution_id)
            .with_for_update()
            .one_or_none()
        )

        if execution is None:
            raise HTTPException(
                status_code=404,
                detail=f"{entity_label.capitalize()} not found",
            )

        audit_fields = set(payload.model_fields_set) - {"edit_reason"}
        previous_metadata = snapshot_metadata(execution, audit_fields)
        updates = payload.model_dump(by_alias=False, exclude_unset=True)
        updates.pop("edit_reason", None)
        updates.pop("artifacts", None)
        updates.pop("links", None)

        for field, value in updates.items():
            if field == "status":
                value = ExecutionStatus(value.value)
            setattr(execution, field, value)

        if "artifacts" in payload.model_fields_set:
            execution.artifacts = build_artifact_models(payload.artifacts or [])

        if "links" in payload.model_fields_set:
            execution.links = build_external_link_models(payload.links or [])

        current_metadata = snapshot_metadata(execution, audit_fields)
        changes = changed_metadata(previous_metadata, current_metadata)
        if changes:
            now = datetime.now(timezone.utc)
            execution.last_updated_by = user.id
            execution.updated_at = now
            db.add(execution)
            db.add_all(
                [
                    MetadataChange(
                        entity_type="execution",
                        entity_id=execution.id,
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
    sim_loaded = (
        execution_detail_query(db).filter(Execution.id == execution_id).one_or_none()
    )

    if sim_loaded is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load updated {entity_label}.",
        )

    return sim_loaded
