import hashlib
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, or_, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.common.dependencies import get_database_session
from app.common.utils import _normalize_hpc_username
from app.core.config import settings
from app.core.database import transaction
from app.features.catalog.enums import CaseSimulationType
from app.features.catalog.models import Execution
from app.features.ingestion.access import (
    require_ingestion_state_access,
    resolve_request_machine,
)
from app.features.ingestion.ingest import (
    CaseIdentity,
    IngestArchiveResult,
    ingest_archive,
)
from app.features.ingestion.models import (
    ArchiveScanCheckpoint,
    ExecutionDiscoveryResult,
    Ingestion,
    IngestionSourceType,
)
from app.features.ingestion.parsers.parser import ArchiveValidationError
from app.features.ingestion.persistence import process_ingestion
from app.features.ingestion.schemas import (
    ArchiveCheckpointEntry,
    ArchiveCheckpointListResponse,
    ArchiveCheckpointsRequest,
    ArchiveCheckpointsResponse,
    ExecutionDiscoveryResultEntry,
    ExecutionDiscoveryResultsRequest,
    ExecutionDiscoveryResultsResponse,
    IngestFromHpcUploadRequest,
    IngestFromPathRequest,
    IngestionResponse,
    IngestionStateCase,
    IngestionStateResponse,
    SourceDirectoryObservation,
)
from app.features.ingestion.v3_classification import (
    CHRYSALIS_MACHINE_NAME,
    V3_CASE_NAMES,
)
from app.features.user.manager import current_active_user
from app.features.user.models import User, UserRole

router = APIRouter(prefix="/ingestions", tags=["Ingestions"])

# Keep this below the NGINX Ingress body-size limit to allow multipart overhead.
MAX_UPLOAD_SIZE_BYTES = 320 * 1024 * 1024
STATEFUL_INGESTION_SOURCE_TYPES = (
    IngestionSourceType.HPC_PATH,
    IngestionSourceType.HPC_UPLOAD,
)


@router.get(
    "/archive-checkpoints",
    response_model=ArchiveCheckpointListResponse,
)
def get_archive_checkpoints(
    machine_name: str,
    archive_name: str,
    archive_start: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    archive_end: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> ArchiveCheckpointListResponse:
    """Return completed immutable archive snapshots."""
    require_ingestion_state_access(user)
    machine = resolve_request_machine(db, machine_name)
    query = db.query(ArchiveScanCheckpoint).filter(
        ArchiveScanCheckpoint.machine_id == machine.id,
        ArchiveScanCheckpoint.archive_name == archive_name,
    )

    if archive_start is not None:
        query = query.filter(ArchiveScanCheckpoint.archive_month >= archive_start)
    if archive_end is not None:
        query = query.filter(ArchiveScanCheckpoint.archive_month <= archive_end)

    rows = query.order_by(
        ArchiveScanCheckpoint.archive_month,
        ArchiveScanCheckpoint.snapshot_name,
    ).all()

    return ArchiveCheckpointListResponse(
        machine_name=machine.name,
        archive_name=archive_name,
        snapshots=[
            ArchiveCheckpointEntry(
                archive_month=row.archive_month,
                snapshot_name=row.snapshot_name,
            )
            for row in rows
        ],
    )


@router.post(
    "/archive-checkpoints",
    response_model=ArchiveCheckpointsResponse,
    status_code=status.HTTP_201_CREATED,
)
def persist_archive_checkpoints(
    payload: ArchiveCheckpointsRequest,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> ArchiveCheckpointsResponse:
    """Idempotently record fully resolved immutable archive snapshots."""
    require_ingestion_state_access(user)
    machine = resolve_request_machine(db, payload.machine_name)
    unique_snapshots = {
        (snapshot.archive_month, snapshot.snapshot_name)
        for snapshot in payload.snapshots
    }

    with transaction(db):
        statement = (
            insert(ArchiveScanCheckpoint)
            .values(
                [
                    {
                        "machine_id": machine.id,
                        "archive_name": payload.archive_name,
                        "archive_month": archive_month,
                        "snapshot_name": snapshot_name,
                    }
                    for archive_month, snapshot_name in unique_snapshots
                ]
            )
            .on_conflict_do_nothing(constraint="uq_archive_scan_checkpoint_identity")
            .returning(ArchiveScanCheckpoint.id)
        )
        inserted_count = len(db.execute(statement).all())

    return ArchiveCheckpointsResponse(
        inserted_count=inserted_count,
        existing_count=len(unique_snapshots) - inserted_count,
    )


@router.post(
    "/discovery-results",
    response_model=ExecutionDiscoveryResultsResponse,
    status_code=status.HTTP_201_CREATED,
)
def persist_execution_discovery_results(
    payload: ExecutionDiscoveryResultsRequest,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> ExecutionDiscoveryResultsResponse:
    """Refresh discovery outcomes and errors after current metadata validation."""
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators and service accounts may persist discovery results.",
        )

    machine = resolve_request_machine(db, payload.machine_name)
    unique_results = {
        (result.case_identity, result.execution_id): result
        for result in payload.results
    }

    with transaction(db):
        statement = (
            insert(ExecutionDiscoveryResult)
            .values(
                [
                    {
                        "machine_id": machine.id,
                        "case_identity": result.case_identity,
                        "execution_id": result.execution_id,
                        "outcome": result.outcome,
                        "errors": result.errors,
                    }
                    for _, result in sorted(unique_results.items())
                ]
            )
            .on_conflict_do_nothing(constraint="uq_execution_discovery_result_identity")
            .returning(ExecutionDiscoveryResult.id)
        )
        inserted_count = len(db.execute(statement).all())

        stored_rows = (
            db.query(ExecutionDiscoveryResult)
            .filter(
                ExecutionDiscoveryResult.machine_id == machine.id,
                tuple_(
                    ExecutionDiscoveryResult.case_identity,
                    ExecutionDiscoveryResult.execution_id,
                ).in_(unique_results),
            )
            .order_by(
                ExecutionDiscoveryResult.case_identity,
                ExecutionDiscoveryResult.execution_id,
            )
            .populate_existing()
            .with_for_update()
            .all()
        )
        stored_by_identity = {
            (row.case_identity, row.execution_id): row for row in stored_rows
        }

        for identity, requested in unique_results.items():
            stored = stored_by_identity.get(identity)
            if stored is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Discovery result conflicts with accepted stored outcome "
                        f"for case_identity={identity[0]!r}, execution_id={identity[1]!r}."
                    ),
                )
            stored.outcome = requested.outcome
            stored.errors = requested.errors

    return ExecutionDiscoveryResultsResponse(
        inserted_count=inserted_count,
        existing_count=len(unique_results) - inserted_count,
    )


@router.post(
    "/from-path",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "No executions created; duplicate-only or empty no-op."},
        201: {"description": "Ingestion successful, executions created."},
        400: {"description": "Invalid input or archive file."},
        403: {"description": "Forbidden: only administrators can ingest from paths."},
        404: {"description": "Machine not found."},
        409: {"description": "Conflict: ingestion error."},
        500: {"description": "Internal server error."},
    },
)
def ingest_from_path(
    payload: IngestFromPathRequest,
    response: Response,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> IngestionResponse:
    """Ingest an archive from a filesystem path and persist executions.

    NOTE: This endpoint is restricted to users with the ADMIN or SERVICE_ACCOUNT
    role, and archive_path must resolve within one of the configured
    ``ingestion_allowed_path_roots``.
    Path artifacts parsed from the archive are treated as opaque provenance
    metadata and stored exactly as they appear in the archive metadata.

    Parameters
    ----------
    payload : IngestFromPathRequest
        Request payload containing the archive path, machine name, and optional
        HPC username for provenance.
    db : Session
        Active SQLAlchemy database session used for persistence.
    user : User
        Authenticated user who initiated the ingestion, used for permission
        checks and recorded as the trigger of the ingestion.

    Returns
    -------
    IngestionResponse
        Response model summarizing ingestion results, including counts,
        created executions, and any recorded errors.
    """
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators and service accounts may ingest from filesystem paths.",
        )

    machine = resolve_request_machine(db, payload.machine_name)

    archive_path = Path(payload.archive_path)
    _validate_archive_path(archive_path)

    with tempfile.TemporaryDirectory() as tmpdir:
        ingest_result = _run_ingest_archive(
            archive_path=str(archive_path),
            output_dir=tmpdir,
            db=db,
            hpc_username=payload.hpc_username,
            selected_execution_ids=payload.selected_execution_ids,
        )

    result = process_ingestion(
        ingest_result=ingest_result,
        source_type=IngestionSourceType.HPC_PATH,
        source_reference=str(archive_path),
        machine_id=machine.id,
        user=user,
        archive_sha256=None,
        hpc_username=payload.hpc_username,
        processed_execution_ids=(
            payload.selected_execution_ids
            if payload.selected_execution_ids is not None
            else payload.processed_execution_ids
        ),
        source_directories=payload.source_directories,
        db=db,
    )

    if result.created_count:
        response.status_code = status.HTTP_201_CREATED
    elif result.errors:
        response.status_code = status.HTTP_400_BAD_REQUEST
    else:
        response.status_code = status.HTTP_200_OK

    return result


@router.post(
    "/from-upload",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "Ingestion successful, executions created."},
        400: {"description": "Invalid input or upload file."},
        404: {"description": "Machine not found."},
        409: {"description": "Conflict: ingestion error."},
        413: {"description": "File too large."},
        500: {"description": "Internal server error."},
    },
)
def ingest_from_upload(
    file: UploadFile = File(...),
    machine_name: str = Form(...),
    hpc_username: str | None = Form(None),
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> IngestionResponse:
    """Ingest an archive via file upload and persist executions.

    Path artifacts parsed from uploaded archives are treated as opaque remote
    provenance metadata. SimBoard stores the filesystem paths exactly as
    reported in the archive metadata without validating them on the API host.

    Parameters
    ----------
    file : UploadFile
        Uploaded archive file, expected to be .zip, .tar.gz, or .tgz
    machine_name : str
        Name of the machine associated with this ingestion, used to look up the
        corresponding Machine record in the database.
    hpc_username : str, optional
        HPC username for provenance (trusted, informational only), included in
        the created Execution records if provided.
    db : Session
        Active SQLAlchemy database session used for persistence.
    user : User
        Authenticated user who initiated the ingestion, used for recorded as the
        trigger of the ingestion.

    Returns
    -------
    IngestionResponse
        Response model summarizing ingestion results, including counts,
        created executions, and any recorded errors.
    """
    machine = resolve_request_machine(db, machine_name)

    _validate_upload_file(file)
    filename = file.filename
    if filename is None:
        raise HTTPException(status_code=400, detail="Filename is required")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / filename
            sha256_hex = _save_uploaded_file_and_hash(file, archive_path)

            ingest_result = _run_ingest_archive(
                archive_path=str(archive_path),
                output_dir=tmpdir,
                db=db,
                strict_validation=True,
                hpc_username=hpc_username,
            )

        if ingest_result.errors:
            _raise_archive_validation_error(ingest_result.errors)

        response = process_ingestion(
            ingest_result=ingest_result,
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference=filename,
            machine_id=machine.id,
            user=user,
            archive_sha256=sha256_hex,
            hpc_username=hpc_username,
            db=db,
        )

        return response
    finally:
        try:
            file.file.close()
        except Exception:
            pass


@router.post(
    "/from-hpc-upload",
    response_model=IngestionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "Automated HPC upload ingestion completed."},
        400: {"description": "Invalid input or upload file."},
        403: {
            "description": (
                "Forbidden: only administrators and service accounts may upload "
                "automated HPC archives."
            )
        },
        404: {"description": "Machine not found."},
        409: {"description": "Conflict: ingestion error."},
        413: {"description": "File too large."},
        500: {"description": "Internal server error."},
    },
)
def ingest_from_hpc_upload(
    file: UploadFile = File(...),
    machine_name: str = Form(...),
    case_path: str = Form(...),
    hpc_username: str | None = Form(None),
    processed_execution_ids: list[str] | None = Form(None),
    simulation_type: CaseSimulationType | None = Form(None),
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
    source_directories: str | None = Form(None),
) -> IngestionResponse:
    """Ingest one service-account HPC archive upload with path-style semantics.

    Parameters
    ----------
    file : UploadFile
        Uploaded archive file, expected to be .zip, .tar.gz, or .tgz
    machine_name : str
        Name of the machine associated with this ingestion, used to look up the
        corresponding Machine record in the database.
    case_path : str
        Case path string parsed from the archive metadata, used as the
        source_reference for this ingestion and to validate that exactly one case
        is created from the archive.
    hpc_username : str, optional
        HPC username for provenance (trusted, informational only), included in
        the created Execution records if provided.
    processed_execution_ids : list[str], optional
        Full discovered execution IDs for this uploaded case. Scheduler jobs send
        this repeated form field so SimBoard can persist dedupe state even when
        the upload produces only duplicates or partial results.
    db : Session
        Active SQLAlchemy database session used for persistence.
    user : User
        Authenticated user who initiated the ingestion, used for permission
        checks and recorded as the trigger of the ingestion.
    """
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only administrators and service accounts may upload automated "
                "HPC archives."
            ),
        )

    # Direct unit-test and internal function calls use FastAPI's ``Form``
    # placeholder when this optional argument is omitted.
    if not isinstance(simulation_type, CaseSimulationType):
        simulation_type = None

    directories = []
    if isinstance(source_directories, str):
        try:
            directories = TypeAdapter(list[SourceDirectoryObservation]).validate_json(
                source_directories
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=exc.errors(include_context=False)
            ) from exc

    payload = _build_hpc_upload_payload(
        machine_name=machine_name,
        case_path=case_path,
        hpc_username=hpc_username,
        processed_execution_ids=processed_execution_ids,
    )
    machine = resolve_request_machine(db, payload.machine_name)
    _validate_v3_production_classification(
        simulation_type, Path(payload.case_path).name, machine.name
    )
    classification_username = _normalize_hpc_username(payload.hpc_username)

    _validate_upload_file(file)
    filename = file.filename
    if filename is None:
        raise HTTPException(status_code=400, detail="Filename is required")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / filename
            sha256_hex = _save_uploaded_file_and_hash(file, archive_path)

            ingest_result = _run_ingest_archive(
                archive_path=str(archive_path),
                output_dir=tmpdir,
                db=db,
                hpc_username=payload.hpc_username,
                production_case_identity=(
                    (Path(payload.case_path).name, machine.id, classification_username)
                    if simulation_type is CaseSimulationType.PRODUCTION
                    and classification_username
                    else None
                ),
            )

        _validate_single_case_upload_ingest_result(ingest_result, payload.case_path)

        return process_ingestion(
            ingest_result=ingest_result,
            source_type=IngestionSourceType.HPC_UPLOAD,
            source_reference=payload.case_path,
            machine_id=machine.id,
            user=user,
            archive_sha256=sha256_hex,
            hpc_username=payload.hpc_username,
            processed_execution_ids=payload.processed_execution_ids,
            db=db,
            case_simulation_type=simulation_type,
            case_name_for_simulation_type=Path(payload.case_path).name,
            hpc_username_for_simulation_type=classification_username,
            source_directories=directories,
        )
    finally:
        try:
            file.file.close()
        except Exception:
            pass


@router.get(
    "/state",
    response_model=IngestionStateResponse,
    responses={
        200: {"description": "Database-backed ingestion state for one machine."},
        403: {
            "description": "Forbidden: only administrators can read ingestion state."
        },
        404: {"description": "Machine not found."},
    },
)
def get_ingestion_state(
    machine_name: str,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> IngestionStateResponse:
    """Return known ingested execution IDs for one machine."""
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators and service accounts may read ingestion state.",
        )

    machine = resolve_request_machine(db, machine_name)

    return _build_ingestion_state_response(db, machine.id, machine.name)


def _build_hpc_upload_payload(
    *,
    machine_name: str,
    case_path: str,
    hpc_username: str | None,
    processed_execution_ids: list[str] | None,
) -> IngestFromHpcUploadRequest:
    normalized_execution_ids = _normalize_processed_execution_ids(
        processed_execution_ids or []
    )

    try:
        return IngestFromHpcUploadRequest(
            machine_name=machine_name,
            case_path=case_path.strip(),
            hpc_username=hpc_username,
            processed_execution_ids=normalized_execution_ids or [],
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc


def _validate_archive_path(archive_path: Path) -> None:
    # Check the allowlist first so paths outside it cannot probe existence.
    roots = [
        Path(root).resolve() for root in settings.ingestion_allowed_path_roots_list
    ]
    try:
        resolved = archive_path.resolve()
    except (OSError, RuntimeError, ValueError):
        resolved = None

    if resolved is None or not any(resolved.is_relative_to(root) for root in roots):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Archive path '{archive_path}' is outside the allowed ingestion "
                f"roots: {', '.join(map(str, roots))}."
            ),
        )

    if not archive_path.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Archive path '{archive_path}' does not exist.",
        )

    if not (archive_path.is_file() or archive_path.is_dir()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"Archive path '{archive_path}' must be a file or directory."),
        )


def _build_ingestion_state_response(
    db: Session,
    machine_id: UUID,
    machine_name: str,
) -> IngestionStateResponse:
    execution_ids_by_case: dict[str, set[str]] = defaultdict(set)
    ingestion_rows = (
        db.query(
            Ingestion.id, Ingestion.source_reference, Ingestion.processed_execution_ids
        )
        .filter(
            Ingestion.source_type.in_(STATEFUL_INGESTION_SOURCE_TYPES),
            Ingestion.machine_id == machine_id,
        )
        .order_by(Ingestion.source_reference.asc(), Ingestion.created_at.asc())
        .all()
    )
    requires_legacy_fallback = False

    for _ingestion_id, case_path, processed_execution_ids in ingestion_rows:
        if not case_path:
            continue

        normalized_execution_ids = _normalize_processed_execution_ids(
            processed_execution_ids
        )
        if normalized_execution_ids is None:
            requires_legacy_fallback = True
            continue

        execution_ids_by_case[case_path].update(normalized_execution_ids)

    if requires_legacy_fallback:
        execution_rows = (
            db.query(Ingestion.source_reference, Execution.execution_id)
            .join(Execution, Execution.ingestion_id == Ingestion.id)
            .filter(
                Ingestion.source_type.in_(STATEFUL_INGESTION_SOURCE_TYPES),
                Ingestion.machine_id == machine_id,
                or_(
                    Ingestion.processed_execution_ids.is_(None),
                    func.jsonb_typeof(Ingestion.processed_execution_ids) == "null",
                ),
            )
            .order_by(Ingestion.source_reference.asc(), Execution.execution_id.asc())
            .all()
        )

        for case_path, execution_id in execution_rows:
            if not case_path or not execution_id:
                continue
            execution_ids_by_case[case_path].add(execution_id)

    cases = {
        case_path: IngestionStateCase(
            processed_execution_ids=processed_execution_ids,
            fingerprint=_compute_execution_fingerprint(processed_execution_ids),
        )
        for case_path, processed_execution_ids in (
            (case_path, sorted(execution_ids))
            for case_path, execution_ids in sorted(execution_ids_by_case.items())
        )
    }

    discovery_rows = (
        db.query(ExecutionDiscoveryResult)
        .filter(ExecutionDiscoveryResult.machine_id == machine_id)
        .order_by(
            ExecutionDiscoveryResult.case_identity.asc(),
            ExecutionDiscoveryResult.execution_id.asc(),
        )
        .all()
    )
    discovery_results: dict[str, list[ExecutionDiscoveryResultEntry]] = defaultdict(
        list
    )
    for result in discovery_rows:
        discovery_results[result.case_identity].append(
            ExecutionDiscoveryResultEntry(
                case_identity=result.case_identity,
                execution_id=result.execution_id,
                outcome=result.outcome,
                errors=result.errors or [],
            )
        )

    return IngestionStateResponse(
        machine_name=machine_name,
        cases=cases,
        discovery_results=dict(discovery_results),
    )


def _compute_execution_fingerprint(execution_ids: list[str]) -> str:
    digest = hashlib.sha256()

    for execution_id in execution_ids:
        digest.update(execution_id.encode("utf-8"))
        digest.update(b"\n")

    return digest.hexdigest()


def _normalize_processed_execution_ids(raw_execution_ids: Any) -> list[str] | None:
    if raw_execution_ids is None:
        return None
    if not isinstance(raw_execution_ids, list):
        return None

    normalized_values = {
        value.strip()
        for value in raw_execution_ids
        if isinstance(value, str) and value.strip()
    }
    return sorted(normalized_values)


def _validate_upload_file(file: UploadFile) -> None:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    filename = file.filename.lower()

    if not (
        filename.endswith(".zip")
        or filename.endswith(".tar.gz")
        or filename.endswith(".tgz")
    ):
        raise HTTPException(
            status_code=400, detail="File must be a .zip, .tar.gz, or .tgz archive"
        )


def _save_uploaded_file_and_hash(
    file: UploadFile,
    archive_path: Path,
) -> str:
    sha256_hash = hashlib.sha256()
    total_bytes = 0

    with archive_path.open("wb") as out_file:
        for chunk in iter(lambda: file.file.read(8192), b""):
            total_bytes += len(chunk)
            if total_bytes > MAX_UPLOAD_SIZE_BYTES:
                raise HTTPException(status_code=413, detail="File too large")

            out_file.write(chunk)
            sha256_hash.update(chunk)

    return sha256_hash.hexdigest()


def _run_ingest_archive(
    archive_path: str,
    output_dir: str,
    db: Session,
    *,
    strict_validation: bool = False,
    hpc_username: str | None = None,
    production_case_identity: CaseIdentity | None = None,
    selected_execution_ids: list[str] | None = None,
) -> IngestArchiveResult:
    try:
        return ingest_archive(
            archive_path=archive_path,
            output_dir=output_dir,
            db=db,
            strict_validation=strict_validation,
            hpc_username=hpc_username,
            production_case_identity=production_case_identity,
            selected_execution_ids=selected_execution_ids,
        )
    except ArchiveValidationError as exc:
        _raise_archive_validation_error(exc.errors)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc


def _raise_archive_validation_error(errors: list[dict[str, str]]) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "message": "Archive validation failed.",
            "errors": errors,
        },
    )


def _validate_single_case_upload_ingest_result(
    ingest_result: IngestArchiveResult,
    case_path: str,
) -> None:
    created_case_ids = {
        execution.case_id
        for execution in ingest_result.executions
        if execution.case_id is not None
    }
    if len(created_case_ids) <= 1:
        return

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            "Automated HPC upload archives must contain exactly one case. "
            f"Received created executions for multiple cases under '{case_path}'."
        ),
    )


def _validate_v3_production_classification(
    simulation_type: CaseSimulationType | None,
    case_name: str,
    machine_name: str,
) -> None:
    """Allow automated classification only for the Chrysalis v3 allowlist."""
    if simulation_type is None:
        return

    if (
        simulation_type is not CaseSimulationType.PRODUCTION
        or machine_name != CHRYSALIS_MACHINE_NAME
        or case_name not in V3_CASE_NAMES
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "simulation_type is reserved for the Chrysalis E3SM v3 "
                "production allowlist."
            ),
        )
