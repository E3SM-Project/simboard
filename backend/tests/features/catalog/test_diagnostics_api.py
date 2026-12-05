from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.api.version import API_BASE
from app.common.dependencies import get_database_session
from app.features.catalog.enums import (
    ExternalLinkKind,
)
from app.features.catalog.models import (
    Case,
    Execution,
    ExternalLink,
)
from app.features.ingestion.models import Ingestion
from app.features.machine.models import Machine
from app.features.user.manager import current_active_user
from app.features.user.models import ApiToken, User, UserRole
from app.main import app
from tests.conftest import TestingSessionLocal, engine
from tests.features.catalog.api_test_utils import (
    _create_matching_execution,
    _create_service_account_token,
    use_real_auth,
)
from tests.features.catalog.api_test_utils import (
    override_auth_dependency as override_auth_dependency,
)
from tests.features.site.utils import get_or_create_site


class TestLinkCaseDiagnostics:
    @pytest.mark.parametrize(
        "machine_input",
        ["pm", "pm-cpu", "pm-gpu", "Perlmutter"],
    )
    @use_real_auth
    def test_endpoint_resolves_machine_aliases(
        self, client, db: Session, machine_input: str
    ) -> None:
        machine = db.query(Machine).filter(Machine.name == "perlmutter").one_or_none()
        if machine is None:
            machine = Machine(
                name="perlmutter",
                site_record=get_or_create_site(db, "NERSC"),
                architecture="gpu",
                scheduler="slurm",
                gpu=True,
            )
            db.add(machine)
            db.commit()
            db.refresh(machine)

        service_user, raw_token = _create_service_account_token(db)
        case_name = f"diagnostics-machine-alias-{uuid4()}"
        case, _ = _create_matching_execution(
            db,
            case_name=case_name,
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=service_user.id,
            execution_id=f"diag-machine-alias-{uuid4()}",
            hpc_username="alias-user",
            source_reference=f"diag-machine-alias-source-{uuid4()}",
        )

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": case_name,
                "machine": machine_input,
                "hpcUsername": "alias-user",
                "diagnostics": [
                    {
                        "name": f"Diagnostics via {machine_input}",
                        "url": f"https://example.com/diag/{uuid4()}",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 204
        links = db.query(ExternalLink).filter(ExternalLink.case_id == case.id).all()
        assert len(links) == 1

    @use_real_auth
    def test_endpoint_creates_case_scoped_diagnostic_links(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None

        _, raw_token = _create_service_account_token(db)
        case_name = f"diagnostics-case-{uuid4()}"
        case, _ = _create_matching_execution(
            db,
            case_name=case_name,
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=db.query(User)
            .filter(User.role == UserRole.SERVICE_ACCOUNT)
            .one()
            .id,
            execution_id=f"diag-exec-{uuid4()}",
            hpc_username="diag-user",
            source_reference=f"diag-source-{uuid4()}",
        )

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": case_name,
                "machine": machine.name,
                "hpcUsername": "diag-user",
                "diagnostics": [
                    {
                        "name": "Atmosphere diagnostics",
                        "url": "https://example.com/diag/atmosphere",
                    },
                    {
                        "name": "Ocean diagnostics",
                        "url": "https://example.com/diag/ocean",
                    },
                ],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 204
        links = (
            db.query(ExternalLink)
            .filter(ExternalLink.case_id == case.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert [(link.kind, link.label, link.url) for link in links] == [
            (
                ExternalLinkKind.DIAGNOSTIC,
                "Atmosphere diagnostics",
                "https://example.com/diag/atmosphere",
            ),
            (
                ExternalLinkKind.DIAGNOSTIC,
                "Ocean diagnostics",
                "https://example.com/diag/ocean",
            ),
        ]

    @use_real_auth
    def test_duplicate_request_remains_idempotent(self, client, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None

        service_user, raw_token = _create_service_account_token(db)
        case, _ = _create_matching_execution(
            db,
            case_name=f"diagnostics-idempotent-{uuid4()}",
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=service_user.id,
            execution_id=f"diag-idempotent-exec-{uuid4()}",
            hpc_username="idempotent-user",
            source_reference=f"diag-idempotent-source-{uuid4()}",
        )
        payload = {
            "caseName": case.name,
            "machine": machine.name,
            "hpcUsername": "idempotent-user",
            "diagnostics": [
                {
                    "name": "Shared diagnostics",
                    "url": "https://example.com/diag/shared",
                }
            ],
        }

        first = client.post(
            f"{API_BASE}/diagnostics/link",
            json=payload,
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        second = client.post(
            f"{API_BASE}/diagnostics/link",
            json=payload,
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert first.status_code == 204
        assert second.status_code == 204
        links = db.query(ExternalLink).filter(ExternalLink.case_id == case.id).all()
        assert len(links) == 1
        assert links[0].label == "Shared diagnostics"

    @use_real_auth
    def test_concurrent_duplicate_request_remains_idempotent(self) -> None:
        SessionFactory = TestingSessionLocal
        seed_session = SessionFactory(bind=engine.connect())
        cleanup_session = None
        service_user: User | None = None
        app.dependency_overrides.pop(current_active_user, None)

        def override_get_database_session():
            session = SessionFactory(bind=engine.connect())
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_database_session] = override_get_database_session

        try:
            machine = seed_session.query(Machine).first()
            assert machine is not None

            service_user, raw_token = _create_service_account_token(seed_session)
            case_name = f"diagnostics-concurrent-{uuid4()}"
            execution_id = f"diag-concurrent-exec-{uuid4()}"
            source_reference = f"diag-concurrent-source-{uuid4()}"
            case, _ = _create_matching_execution(
                seed_session,
                case_name=case_name,
                machine_id=machine.id,
                machine_name=machine.name,
                user_id=service_user.id,
                execution_id=execution_id,
                hpc_username="concurrent-user",
                source_reference=source_reference,
            )

            payload = {
                "caseName": case_name,
                "machine": machine.name,
                "hpcUsername": "concurrent-user",
                "diagnostics": [
                    {
                        "name": "Concurrent diagnostics",
                        "url": "https://example.com/diag/concurrent",
                    }
                ],
            }

            with TestClient(app) as local_client:

                def send_request() -> int:
                    response = local_client.post(
                        f"{API_BASE}/diagnostics/link",
                        json=payload,
                        headers={"Authorization": f"Bearer {raw_token}"},
                    )
                    return response.status_code

                with ThreadPoolExecutor(max_workers=2) as executor:
                    statuses = list(executor.map(lambda _: send_request(), range(2)))

            assert statuses == [204, 204]

            cleanup_session = SessionFactory(bind=engine.connect())
            links = (
                cleanup_session.query(ExternalLink)
                .filter(ExternalLink.case_id == case.id)
                .all()
            )
            assert len(links) == 1
        finally:
            app.dependency_overrides.pop(get_database_session, None)
            if cleanup_session is None:
                cleanup_session = SessionFactory(bind=engine.connect())
            cleanup_session.execute(
                delete(ExternalLink).where(
                    ExternalLink.url == "https://example.com/diag/concurrent"
                )
            )
            cleanup_session.execute(
                delete(Execution).where(
                    Execution.execution_id == locals().get("execution_id")
                )
            )
            cleanup_session.execute(
                delete(Ingestion).where(
                    Ingestion.source_reference == locals().get("source_reference")
                )
            )
            cleanup_session.execute(
                delete(Case).where(Case.name == locals().get("case_name"))
            )
            if service_user is not None:
                cleanup_session.execute(
                    delete(ApiToken).where(ApiToken.user_id == service_user.id)
                )
                cleanup_session.execute(
                    delete(User).where(User.email == service_user.email)
                )
            cleanup_session.commit()
            cleanup_session.close()
            seed_session.close()

    @use_real_auth
    def test_endpoint_requires_authentication(self, client) -> None:
        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": "missing-auth-case",
                "machine": "perlmutter",
                "hpcUsername": "diag-user",
                "diagnostics": [
                    {
                        "name": "Missing auth",
                        "url": "https://example.com/diag/auth",
                    }
                ],
            },
        )

        assert response.status_code == 401
        assert response.json()["detail"] == "Not authenticated"

    def test_endpoint_rejects_non_admin_non_service_account(self, client) -> None:
        def fake_non_admin_user():
            return User(
                id=uuid4(),
                email="forbidden@example.com",
                is_active=True,
                is_verified=True,
                role=UserRole.USER,
            )

        app.dependency_overrides[current_active_user] = fake_non_admin_user

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": "forbidden-case",
                "machine": "perlmutter",
                "hpcUsername": "diag-user",
                "diagnostics": [
                    {
                        "name": "Forbidden diagnostics",
                        "url": "https://example.com/diag/forbidden",
                    }
                ],
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == (
            "Only administrators and service accounts may link diagnostics."
        )

    @use_real_auth
    def test_endpoint_returns_404_when_case_match_is_missing(
        self, client, db: Session
    ) -> None:
        _, raw_token = _create_service_account_token(db)

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": "missing-case",
                "machine": "perlmutter",
                "hpcUsername": "diag-user",
                "diagnostics": [
                    {
                        "name": "Missing case diagnostics",
                        "url": "https://example.com/diag/missing-case",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 404

    @use_real_auth
    def test_endpoint_returns_404_for_unknown_machine(
        self, client, db: Session
    ) -> None:
        _, raw_token = _create_service_account_token(db)

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": "missing-machine-case",
                "machine": "unknown-machine",
                "hpcUsername": "diag-user",
                "diagnostics": [
                    {
                        "name": "Missing machine diagnostics",
                        "url": "https://example.com/diag/missing-machine",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 404

    @use_real_auth
    def test_endpoint_resolves_duplicate_case_name_by_hpc_username(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None

        service_user, raw_token = _create_service_account_token(db)
        case_name = f"diagnostics-shared-name-{uuid4()}"
        first_case, _ = _create_matching_execution(
            db,
            case_name=case_name,
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=service_user.id,
            execution_id=f"diag-shared-a-{uuid4()}",
            hpc_username="diag-user-a",
            source_reference=f"diag-shared-source-a-{uuid4()}",
        )
        second_case, _ = _create_matching_execution(
            db,
            case_name=case_name,
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=service_user.id,
            execution_id=f"diag-shared-b-{uuid4()}",
            hpc_username="diag-user-b",
            source_reference=f"diag-shared-source-b-{uuid4()}",
        )

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": case_name,
                "machine": machine.name,
                "hpcUsername": "diag-user-b",
                "diagnostics": [
                    {
                        "name": "Selected diagnostics",
                        "url": "https://example.com/diag/selected",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 204
        assert (
            db.query(ExternalLink).filter(ExternalLink.case_id == first_case.id).count()
            == 0
        )
        links = (
            db.query(ExternalLink).filter(ExternalLink.case_id == second_case.id).all()
        )
        assert len(links) == 1
        assert links[0].label == "Selected diagnostics"

    @use_real_auth
    def test_endpoint_returns_422_for_invalid_payload(
        self, client, db: Session
    ) -> None:
        _, raw_token = _create_service_account_token(db)

        response = client.post(
            f"{API_BASE}/diagnostics/link",
            json={
                "caseName": "invalid-payload-case",
                "machine": "perlmutter",
                "hpcUsername": "diag-user",
                "diagnostics": [{"name": "Broken diagnostics", "url": "not-a-url"}],
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == 422
