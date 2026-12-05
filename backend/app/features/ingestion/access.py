from datetime import date
from uuid import UUID

from fastapi import (
    HTTPException,
    status,
)
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.features.machine.models import Machine
from app.features.machine.utils import resolve_machine_by_name
from app.features.site.models import Site
from app.features.user.models import User, UserRole

# Report endpoints span at most 90 UTC days; job runs are retained that long.
MAX_REPORT_RANGE_DAYS = 90


def require_ingestion_state_access(
    user: User, *, action: str = "manage ingestion state"
) -> None:
    if user.role not in (UserRole.ADMIN, UserRole.SERVICE_ACCOUNT):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Only administrators and service accounts may {action}.",
        )


def resolve_request_machine(db: Session, machine_name: str):
    machine = resolve_machine_by_name(db, machine_name)
    if not machine:
        raise HTTPException(
            status_code=404, detail=f"Machine '{machine_name}' not found."
        )

    return machine


def resolve_machine_ids(
    db: Session, machine_name: str | None, site_name: str | None
) -> list[UUID] | None:
    """Return IDs of machines matching both optional filters; None means all."""
    if machine_name is None and site_name is None:
        return None

    query = db.query(Machine.id)
    if machine_name is not None:
        query = query.filter(Machine.id == resolve_request_machine(db, machine_name).id)
    if site_name is not None:
        site = db.query(Site).filter(func.lower(Site.name) == site_name.lower()).first()
        if site is None:
            raise HTTPException(
                status_code=404, detail=f"Site '{site_name}' not found."
            )
        query = query.filter(Machine.site_id == site.id)

    return [machine_id for (machine_id,) in query.all()]


def validate_report_date_range(start_date: date, end_date: date) -> None:
    """Reject report ranges that are empty, reversed, or over 90 days."""
    if not 0 < (end_date - start_date).days <= MAX_REPORT_RANGE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"Date range must span between 1 and {MAX_REPORT_RANGE_DAYS} days.",
        )
