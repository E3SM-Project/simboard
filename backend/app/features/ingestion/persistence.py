from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import (
    HTTPException,
)
from sqlalchemy.orm import Session, joinedload

from app.core.database import transaction
from app.features.catalog.builders import (
    build_artifact_models,
    build_external_link_models,
)
from app.features.catalog.enums import CaseSimulationType
from app.features.catalog.models import Case, Execution
from app.features.catalog.schemas.execution import ExecutionCreate
from app.features.ingestion.enums import IngestionStatus
from app.features.ingestion.ingest import (
    IngestArchiveResult,
)
from app.features.ingestion.models import (
    Ingestion,
    IngestionSourceType,
)
from app.features.ingestion.schemas.ingest import (
    IngestionCreate,
    IngestionExecutionSummary,
    IngestionResponse,
)
from app.features.ingestion.schemas.source_directories import SourceDirectoryObservation
from app.features.ingestion.source_directories import persist_observed_directories
from app.features.user.models import User


def process_ingestion(
    ingest_result: IngestArchiveResult,
    source_type: IngestionSourceType,
    source_reference: str,
    machine_id: UUID,
    user: User,
    archive_sha256: str | None,
    db: Session,
    hpc_username: str | None = None,
    processed_execution_ids: list[str] | None = None,
    case_simulation_type: CaseSimulationType | None = None,
    case_name_for_simulation_type: str | None = None,
    hpc_username_for_simulation_type: str | None = None,
    source_directories: list[SourceDirectoryObservation] | None = None,
) -> IngestionResponse:
    """Finalize and persist an ingestion operation.

    This function completes the ingestion workflow after archive parsing has
    succeeded. It determines ingestion status, persists execution records and
    ingestion metadata within a transactional boundary, and returns a structured
    response model.

    Parameters
    ----------
    ingest_result : IngestArchiveResult
        Structured result produced by the archive ingestion step, including
        parsed executions, duplicate counts, and per-execution errors.
    source_type : IngestionSourceType
        Enumeration indicating the ingestion source (e.g., HPC_PATH,
        HPC_UPLOAD).
    source_reference : str
        Identifier for the ingestion source, such as a filesystem path
        or uploaded filename.
    machine_id : UUID
        Identifier of the machine associated with this ingestion.
    user : User
        Authenticated user who initiated the ingestion.
    archive_sha256 : str
        SHA256 checksum of the processed archive.
    db : Session
        Active SQLAlchemy database session used for persistence.
    hpc_username : str | None, optional
        HPC username for provenance (trusted, informational only)

    Returns
    -------
    IngestionResponse
        Response model summarizing ingestion results, including counts,
        created executions, and any recorded errors.
    """
    error_count = len(ingest_result.errors)
    status_value = _resolve_ingestion_status(ingest_result.created_count, error_count)

    with transaction(db):
        ingestion_create = IngestionCreate(
            source_type=source_type.value,
            source_reference=source_reference,
            machine_id=machine_id,
            triggered_by=user.id,
            status=status_value,
            created_count=ingest_result.created_count,
            duplicate_count=ingest_result.duplicate_count,
            error_count=error_count,
            archive_sha256=archive_sha256,
            processed_execution_ids=_successful_processed_execution_ids(
                processed_execution_ids, ingest_result.errors
            ),
        )
        ingestion = Ingestion(
            **ingestion_create.model_dump(),
            created_at=datetime.now(timezone.utc),
        )
        db.add(ingestion)
        db.flush()

        created_executions = _persist_executions(
            ingestion.id, ingest_result.executions, db, user, hpc_username
        )
        if source_directories:
            try:
                persist_observed_directories(db, machine_id, source_directories)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        if (
            case_simulation_type is not None
            and (
                case_name_for_simulation_type,
                machine_id,
                hpc_username_for_simulation_type,
            )
            in ingest_result.case_identities
        ):
            _set_ingested_case_simulation_type(
                machine_id,
                case_name_for_simulation_type,
                hpc_username_for_simulation_type,
                case_simulation_type,
                db,
            )

    return IngestionResponse(
        created_count=ingest_result.created_count,
        duplicate_count=ingest_result.duplicate_count,
        executions=_build_ingestion_execution_summaries(created_executions, db),
        errors=ingest_result.errors,
    )


def _successful_processed_execution_ids(
    execution_ids: list[str] | None, errors: list[dict[str, str]]
) -> list[str] | None:
    """Keep failure audits from marking rejected executions successfully processed."""
    if execution_ids is None:
        return None
    rejected_ids = {
        Path(error["execution_dir"]).name
        for error in errors
        if "execution_dir" in error
    }

    return [
        execution_id
        for execution_id in execution_ids
        if execution_id not in rejected_ids
    ]


def _set_ingested_case_simulation_type(
    machine_id: UUID,
    case_name: str | None,
    hpc_username: str | None,
    simulation_type: CaseSimulationType,
    db: Session,
) -> None:
    """Classify one case identity after trusted specialized ingestion.

    The source case path remains available even when every submitted execution
    was a duplicate, allowing a rerun to classify already-ingested cases.
    """
    if not case_name or not hpc_username:
        return

    (
        db.query(Case)
        .filter(
            Case.machine_id == machine_id,
            Case.name == case_name,
            Case.hpc_username == hpc_username,
            Case.simulation_type.is_(None),
        )
        .update(
            {Case.simulation_type: simulation_type.value}, synchronize_session=False
        )
    )


def _resolve_ingestion_status(created_count: int, error_count: int) -> str:
    if error_count == 0:
        return IngestionStatus.SUCCESS.value

    if error_count > 0 and created_count > 0:
        return IngestionStatus.PARTIAL.value

    return IngestionStatus.FAILED.value


def _persist_executions(
    ingestion_id: UUID,
    executions: list[ExecutionCreate],
    db: Session,
    user: User,
    hpc_username: str | None = None,
) -> list[Execution]:
    """Persist execution records with artifacts and links to the database.

    Parameters
    ----------
    ingestion_id : UUID
        Identifier of the parent ingestion record to associate with each
        execution.
    executions : list[ExecutionCreate]
        List of execution data to persist, including nested artifacts and
        links.
    db : Session
        Active SQLAlchemy database session used for persistence.
    user : User
        Authenticated user who initiated the ingestion, set as creator and
        last updater of each execution record.
    hpc_username : str | None, optional
        HPC username for provenance (trusted, informational only)
    """
    now = datetime.now(timezone.utc)
    created_executions: list[Execution] = []

    for execution_create in executions:
        data = execution_create.model_dump(
            by_alias=False,
            exclude={"artifacts", "links", "created_by", "last_updated_by"},
            exclude_unset=True,
        )

        execution = Execution(
            **data,
            ingestion_id=ingestion_id,
            created_by=user.id,
            last_updated_by=user.id,
            created_at=now,
            updated_at=now,
        )

        if execution_create.artifacts:
            execution.artifacts.extend(
                build_artifact_models(execution_create.artifacts)
            )
        if execution_create.links:
            execution.links.extend(build_external_link_models(execution_create.links))

        db.add(execution)
        created_executions.append(execution)

    db.flush()
    return created_executions


def _build_ingestion_execution_summaries(
    created_executions: list[Execution], db: Session
) -> list[IngestionExecutionSummary]:
    if not created_executions:
        return []

    case_ids = list({execution.case_id for execution in created_executions})
    cases = {
        case.id: case
        for case in db.query(Case)
        .options(joinedload(Case.machine))
        .filter(Case.id.in_(case_ids))
        .all()
    }

    return [
        IngestionExecutionSummary(
            id=execution.id,
            case_id=execution.case_id,
            case_name=cases[execution.case_id].name,
            machine_name=cases[execution.case_id].machine.name,
            hpc_username=cases[execution.case_id].hpc_username,
            execution_id=execution.execution_id,
        )
        for execution in created_executions
        if execution.id is not None and execution.case_id in cases
    ]
