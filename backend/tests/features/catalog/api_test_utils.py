from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.features.catalog.enums import (
    ExecutionStatus,
)
from app.features.catalog.models import (
    Case,
    Execution,
)
from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.models import Ingestion
from app.features.machine.models import Machine
from app.features.user.auth.token import generate_token
from app.features.user.manager import current_active_user
from app.features.user.models import ApiToken, User, UserRole
from app.main import app
from tests.conftest import engine


def use_real_auth(test_func):
    """Flag tests that should bypass the default auth override."""
    test_func._use_real_auth = True
    return test_func


@pytest.fixture(autouse=True)
def override_auth_dependency(request, normal_user_sync):
    """Auto-login a test user for endpoints requiring authentication."""
    if getattr(request.node.function, "_use_real_auth", False):
        yield
        app.dependency_overrides.clear()
        return

    def fake_current_user():
        return User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
            has_verified_e3sm_membership=True,
        )

    app.dependency_overrides[current_active_user] = fake_current_user

    yield
    app.dependency_overrides.clear()


def _override_current_user(
    *, user_id, email: str, role: UserRole, has_membership: bool
):
    def fake_current_user():
        return User(
            id=user_id,
            email=email,
            is_active=True,
            is_verified=True,
            role=role,
            has_verified_e3sm_membership=has_membership,
        )

    app.dependency_overrides[current_active_user] = fake_current_user


def _create_case(
    db: Session,
    name: str = "test_case",
    *,
    machine_id=None,
    hpc_username: str = "test-user",
) -> Case:
    """Helper to create a Case."""
    machine = (
        db.query(Machine).filter(Machine.id == machine_id).one_or_none()
        if machine_id is not None
        else db.query(Machine).first()
    )
    assert machine is not None

    case = Case(name=name, machine_id=machine.id, hpc_username=hpc_username)

    db.add(case)
    db.flush()

    return case


def _create_service_account_token(
    db: Session,
    *,
    email: str | None = None,
) -> tuple[User, str]:
    user = User(
        email=email or f"svc-{uuid4()}@example.com",
        is_active=True,
        is_verified=True,
        role=UserRole.SERVICE_ACCOUNT,
    )
    db.add(user)
    db.flush()

    raw_token, token_hash = generate_token()
    db.add(
        ApiToken(
            name="Diagnostics Link Token",
            token_hash=token_hash,
            user_id=user.id,
            created_at=datetime.now(timezone.utc),
            revoked=False,
        )
    )
    db.commit()
    db.refresh(user)

    return user, raw_token


def _create_matching_execution(
    db: Session,
    *,
    case_name: str,
    machine_id,
    machine_name: str,
    user_id,
    execution_id: str,
    hpc_username: str,
    source_reference: str,
) -> tuple[Case, Execution]:
    case = _create_case(
        db,
        case_name,
        machine_id=machine_id,
        hpc_username=hpc_username,
    )
    ingestion = _create_ingestion(
        db,
        machine_id,
        user_id,
        source_reference=source_reference,
    )

    execution = Execution(
        case_hash="test-case-hash",
        case_id=case.id,
        execution_id=execution_id,
        compset_long_name="AQUAPLANET",
        compset_alias="QPC4",
        grid_alias="f19_f19",
        grid_long_name="1.9x2.5",
        initialization_type="startup",
        status=ExecutionStatus.CREATED,
        simulation_start_date="2023-01-01",
        created_by=user_id,
        last_updated_by=user_id,
        ingestion_id=ingestion.id,
        extra={"machineName": machine_name},
    )
    db.add(execution)
    db.commit()

    return case, execution


def _create_ingestion(
    db: Session,
    machine_id,
    user_id,
    source_reference: str = "test_execution_ingestion",
) -> Ingestion:
    ingestion = Ingestion(
        source_type=IngestionSourceType.BROWSER_UPLOAD,
        source_reference=source_reference,
        machine_id=machine_id,
        triggered_by=user_id,
        status=IngestionStatus.SUCCESS,
        created_count=1,
        duplicate_count=0,
        error_count=0,
    )
    db.add(ingestion)
    db.flush()

    return ingestion


def _create_execution_record(
    db: Session,
    *,
    case: Case,
    machine_id=None,
    ingestion_id,
    created_by,
    last_updated_by,
    execution_id: str = "patch-test-exec-1",
    description: str | None = "Original description",
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    campaign: str | None = "campaign-original",
    compiler: str | None = "gcc",
    execution_status: ExecutionStatus = ExecutionStatus.CREATED,
) -> Execution:
    execution = Execution(
        case_hash="test-case-hash",
        case_id=case.id,
        execution_id=execution_id,
        description=description,
        compset_long_name="AQUAPLANET",
        compset_alias="QPC4",
        grid_alias="f19_f19",
        grid_long_name="1.9x2.5",
        initialization_type="startup",
        status=execution_status,
        campaign=campaign,
        experiment_type="historical",
        simulation_start_date="2023-01-01T00:00:00Z",
        compiler=compiler,
        key_features="Original features",
        known_issues="Original issues",
        notes_markdown="Original notes",
        git_repository_source="https://example.com/original",
        git_branch="main",
        git_tag="v1.0",
        git_commit_hash="abc123",
        created_by=created_by,
        last_updated_by=last_updated_by,
        ingestion_id=ingestion_id,
        created_at=created_at,
        updated_at=updated_at or datetime.now(timezone.utc) - timedelta(days=1),
    )
    db.add(execution)
    db.flush()

    return execution


@contextmanager
def _capture_select_statements():
    statements: list[str] = []

    def capture(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)
