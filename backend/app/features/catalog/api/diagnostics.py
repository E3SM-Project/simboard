from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.common.dependencies import get_database_session
from app.core.database import transaction
from app.features.catalog.enums import (
    ExternalLinkKind,
)
from app.features.catalog.models import (
    Case,
    DiagnosticProvenanceState,
    ExternalLink,
)
from app.features.catalog.schemas import (
    DiagnosticProvenanceStateOut,
    DiagnosticsLinkRequest,
    DiagnosticsScannerLinkRequest,
)
from app.features.machine.utils import resolve_machine_by_name
from app.features.user.manager import current_active_user
from app.features.user.models import User, UserRole

diagnostics_router = APIRouter(prefix="/diagnostics", tags=["Diagnostics"])


@diagnostics_router.post(
    "/link",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        204: {"description": "Diagnostics linked successfully."},
        401: {"description": "Unauthorized."},
        403: {"description": "Forbidden."},
        404: {"description": "Matching case not found."},
        422: {"description": "Validation error."},
    },
)
def link_case_diagnostics(
    payload: DiagnosticsLinkRequest,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> None:
    """Resolve one case and upsert case-scoped diagnostic links."""
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators and service accounts may link diagnostics.",
        )

    case_id = _resolve_case_id_for_diagnostics_link(
        db=db,
        case_name=payload.case_name,
        machine_name=payload.machine,
        hpc_username=payload.hpc_username,
    )
    _upsert_case_diagnostic_links(
        db=db,
        case_id=case_id,
        diagnostics=payload.diagnostics,
    )


@diagnostics_router.get(
    "/scanner-state", response_model=DiagnosticProvenanceStateOut | None
)
def get_diagnostics_scanner_state(
    machine: str,
    archive_relative_case_path: str,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> DiagnosticProvenanceStateOut | None:
    """Return successful scanner state for one machine/archive case path."""
    _require_diagnostics_scanner_role(user)
    resolved_machine = resolve_machine_by_name(db, machine)

    if resolved_machine is None:
        raise HTTPException(status_code=404, detail="Unknown machine.")

    state = (
        db.query(DiagnosticProvenanceState)
        .filter(DiagnosticProvenanceState.machine_name == resolved_machine.name)
        .filter(
            DiagnosticProvenanceState.archive_relative_case_path
            == archive_relative_case_path
        )
        .one_or_none()
    )

    return DiagnosticProvenanceStateOut.model_validate(state) if state else None


@diagnostics_router.post("/scanner/link", status_code=status.HTTP_204_NO_CONTENT)
def link_scanner_diagnostics(
    payload: DiagnosticsScannerLinkRequest,
    db: Session = Depends(get_database_session),
    user: User = Depends(current_active_user),
) -> None:
    """Atomically upsert one scanner-managed case diagnostic link and state."""
    _require_diagnostics_scanner_role(user)

    if len(payload.diagnostics) != 1:
        raise HTTPException(
            status_code=422, detail="Scanner payload requires one diagnostic."
        )

    if _unsafe_archive_relative_path(payload.provenance.archive_relative_case_path):
        raise HTTPException(
            status_code=422, detail="Invalid archive-relative case path."
        )

    machine = resolve_machine_by_name(db, payload.machine)
    if machine is None:
        raise HTTPException(status_code=404, detail="No matching case found.")

    case_id = _resolve_case_id_for_diagnostics_link(
        db=db,
        case_name=payload.case_name,
        machine_name=payload.machine,
        hpc_username=payload.hpc_username,
    )
    diagnostic = payload.diagnostics[0]
    now = datetime.now(timezone.utc)

    with transaction(db):
        link_id = db.execute(
            pg_insert(ExternalLink)
            .values(
                case_id=case_id,
                kind=ExternalLinkKind.DIAGNOSTIC,
                url=str(diagnostic.url),
                label=diagnostic.name,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[
                    ExternalLink.case_id,
                    ExternalLink.kind,
                    ExternalLink.url,
                ],
                index_where=ExternalLink.case_id.is_not(None),
                set_={"label": diagnostic.name, "updated_at": now},
            )
            .returning(ExternalLink.id)
        ).scalar_one()
        db.execute(
            pg_insert(DiagnosticProvenanceState)
            .values(
                link_id=link_id,
                machine_name=machine.name,
                archive_relative_case_path=payload.provenance.archive_relative_case_path,
                settings_filename=payload.provenance.settings_filename,
                provenance_timestamp=payload.provenance.provenance_timestamp,
                fingerprint=payload.provenance.fingerprint,
                linked_url=str(diagnostic.url),
                submitted_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_diagnostic_provenance_states_machine_path",
                set_={
                    "link_id": link_id,
                    "settings_filename": payload.provenance.settings_filename,
                    "provenance_timestamp": payload.provenance.provenance_timestamp,
                    "fingerprint": payload.provenance.fingerprint,
                    "linked_url": str(diagnostic.url),
                    "submitted_at": now,
                },
            )
        )


def _resolve_case_id_for_diagnostics_link(
    *,
    db: Session,
    case_name: str,
    machine_name: str,
    hpc_username: str,
) -> UUID:
    """Resolve a unique case ID from case, machine, and HPC username."""
    machine = resolve_machine_by_name(db, machine_name)

    if machine is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No case matched the provided case_name, machine, and hpc_username.",
        )

    match = (
        db.query(Case.id)
        .filter(Case.name == case_name)
        .filter(Case.machine_id == machine.id)
        .filter(Case.hpc_username == hpc_username)
        .one_or_none()
    )

    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No case matched the provided case_name, machine, and hpc_username.",
        )

    return match[0]


def _require_diagnostics_scanner_role(user: User) -> None:
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=403,
            detail="Scanner access requires an administrator or service account.",
        )


def _unsafe_archive_relative_path(value: str) -> bool:
    return value.startswith("/") or any(
        part in {"", ".", ".."} for part in value.split("/")
    )


def _upsert_case_diagnostic_links(
    *,
    db: Session,
    case_id: UUID,
    diagnostics: list,
) -> None:
    """Create or update case-owned diagnostic links idempotently."""
    now = datetime.now(timezone.utc)

    with transaction(db):
        for diagnostic in diagnostics:
            stmt = (
                pg_insert(ExternalLink)
                .values(
                    case_id=case_id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url=str(diagnostic.url),
                    label=diagnostic.name,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=[
                        ExternalLink.case_id,
                        ExternalLink.kind,
                        ExternalLink.url,
                    ],
                    index_where=ExternalLink.case_id.is_not(None),
                    set_={
                        "label": diagnostic.name,
                        "updated_at": now,
                    },
                )
            )
            db.execute(stmt)
