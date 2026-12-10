"""Integration tests for ingestion with API token authentication."""

from datetime import date, datetime, timezone
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from fastapi import status

from app.api.version import API_BASE
from app.common.models.base import Base
from app.features.catalog.enums import ExecutionStatus
from app.features.catalog.models import Case, Execution
from app.features.catalog.schemas.execution import ExecutionCreate
from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.models import Ingestion
from app.features.machine.models import Machine
from app.features.user.auth.token import generate_token
from app.features.user.models import ApiToken, User, UserRole
from tests.conftest import engine
from tests.features.site.utils import get_or_create_site


@pytest.fixture(autouse=True, scope="module")
def _ensure_tables():
    """Recreate tables if they were dropped by async_db fixtures.

    The async_db fixture (conftest.py) calls Base.metadata.drop_all after
    each async test.  create_all is idempotent — it only creates tables
    that are missing.
    """
    Base.metadata.create_all(bind=engine)
    yield


def _create_service_account(db):
    """Helper to create a SERVICE_ACCOUNT user for integration tests."""
    user = User(
        email="hpc-bot@example.com",
        is_active=True,
        is_verified=True,
        role=UserRole.SERVICE_ACCOUNT,
    )
    db.add(user)
    db.flush()
    db.commit()
    db.refresh(user)
    return user


class TestIngestionWithAPIToken:
    """Integration tests for ingestion using API token authentication."""

    def test_get_ingestion_state_with_api_token(self, client, db):
        """Service-account tokens can read DB-backed ingestion state."""
        svc_user = _create_service_account(db)
        raw_token, token_hash = generate_token()
        db.add(
            ApiToken(
                name="HPC Ingestion Token",
                token_hash=token_hash,
                user_id=svc_user.id,
                created_at=datetime.now(timezone.utc),
                revoked=False,
            )
        )

        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.flush()

        case = Case(
            name="state-token-case",
            machine_id=machine.id,
            hpc_username="token-user",
        )
        db.add(case)
        db.flush()

        ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/token-case",
            machine_id=machine.id,
            triggered_by=svc_user.id,
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=case.id,
                execution_id="1083012.260305-120012",
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="grid",
                grid_long_name="1x1",
                status=ExecutionStatus.COMPLETED,
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=svc_user.id,
                last_updated_by=svc_user.id,
                ingestion_id=ingestion.id,
            )
        )
        db.commit()

        response = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": "test-hpc"},
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["cases"]["/archive/token-case"][
            "processed_execution_ids"
        ] == ["1083012.260305-120012"]

    def test_ingest_from_path_with_api_token(self, client, db):
        """Test ingestion from path using API token authentication."""
        # Create SERVICE_ACCOUNT user and API token
        svc_user = _create_service_account(db)
        raw_token, token_hash = generate_token()
        api_token = ApiToken(
            name="HPC Ingestion Token",
            token_hash=token_hash,
            user_id=svc_user.id,
            created_at=datetime.now(timezone.utc),
            revoked=False,
        )
        db.add(api_token)
        db.commit()

        # Mock the necessary functions to avoid filesystem/parsing dependencies
        with (
            patch(
                "app.features.ingestion.api.archive._validate_archive_path"
            ) as mock_validate,
            patch(
                "app.features.ingestion.api.archive._run_ingest_archive"
            ) as mock_ingest,
        ):
            mock_validate.return_value = None

            # Mock ingest result
            mock_result = MagicMock()
            mock_result.created_count = 1
            mock_result.duplicate_count = 0
            mock_result.errors = []
            mock_result.executions = []
            mock_ingest.return_value = mock_result

            machine = Machine(
                name="test-hpc",
                site_record=get_or_create_site(db),
                architecture="x86_64",
                scheduler="slurm",
                gpu=False,
            )
            db.add(machine)
            db.commit()

            payload = {
                "archive_path": "/fake/path/archive.tar.gz",
                "machine_name": "test-hpc",
                "hpc_username": "hpc_user123",
            }

            # Make request with Bearer token
            response = client.post(
                f"{API_BASE}/ingestions/from-path",
                json=payload,
                headers={"Authorization": f"Bearer {raw_token}"},
            )

            assert response.status_code == status.HTTP_201_CREATED
            data = response.json()
            assert data["created_count"] == 1

    def test_ingest_from_hpc_upload_with_api_token(self, client, db):
        """Service-account tokens can call automated HPC upload endpoint."""
        svc_user = _create_service_account(db)
        raw_token, token_hash = generate_token()
        db.add(
            ApiToken(
                name="HPC Upload Token",
                token_hash=token_hash,
                user_id=svc_user.id,
                created_at=datetime.now(timezone.utc),
                revoked=False,
            )
        )
        db.commit()

        with patch(
            "app.features.ingestion.api.archive._run_ingest_archive"
        ) as mock_ingest:
            mock_result = MagicMock()
            mock_result.created_count = 0
            mock_result.duplicate_count = 1
            mock_result.errors = [{"execution_dir": "x", "error": "duplicate"}]
            mock_result.executions = []
            mock_ingest.return_value = mock_result

            machine = Machine(
                name="test-hpc-upload",
                site_record=get_or_create_site(db),
                architecture="x86_64",
                scheduler="slurm",
                gpu=False,
            )
            db.add(machine)
            db.commit()

            response = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": "test-hpc-upload",
                    "case_path": "/fake/path/case_a",
                    "processed_execution_ids": ["100.1-1"],
                },
                files={
                    "file": (
                        "case_a.tar.gz",
                        BytesIO(b"fake-archive"),
                        "application/gzip",
                    )
                },
                headers={"Authorization": f"Bearer {raw_token}"},
            )

            assert response.status_code == status.HTTP_201_CREATED
            assert response.json()["duplicate_count"] == 1

    def test_ingest_from_path_with_invalid_token(self, client, db):
        """Test that ingestion with invalid token returns 401."""
        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.commit()

        payload = {
            "archive_path": "/fake/path/archive.tar.gz",
            "machine_name": "test-hpc",
        }

        # Make request with invalid token
        response = client.post(
            f"{API_BASE}/ingestions/from-path",
            json=payload,
            headers={"Authorization": "Bearer invalid_token_12345"},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_ingest_from_path_with_revoked_token(self, client, db):
        """Test that ingestion with revoked token returns 401."""
        # Create SERVICE_ACCOUNT user and revoked API token
        svc_user = _create_service_account(db)
        raw_token, token_hash = generate_token()
        api_token = ApiToken(
            name="Revoked Token",
            token_hash=token_hash,
            user_id=svc_user.id,
            created_at=datetime.now(timezone.utc),
            revoked=True,
        )
        db.add(api_token)
        db.commit()

        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.commit()

        payload = {
            "archive_path": "/fake/path/archive.tar.gz",
            "machine_name": "test-hpc",
        }

        # Make request with revoked token
        response = client.post(
            f"{API_BASE}/ingestions/from-path",
            json=payload,
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_ingest_without_authentication(self, client, db):
        """Test that ingestion without authentication returns 401."""
        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.commit()

        payload = {
            "archive_path": "/fake/path/archive.tar.gz",
            "machine_name": "test-hpc",
        }

        # Make request without authentication
        response = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_ingest_with_non_service_account_token_rejected(
        self, client, admin_user_sync, db
    ):
        """Test that tokens for non-SERVICE_ACCOUNT users are rejected."""
        raw_token, token_hash = generate_token()
        api_token = ApiToken(
            name="Admin Token",
            token_hash=token_hash,
            user_id=admin_user_sync["id"],
            created_at=datetime.now(timezone.utc),
            revoked=False,
        )
        db.add(api_token)
        db.commit()

        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.commit()

        payload = {
            "archive_path": "/fake/path/archive.tar.gz",
            "machine_name": "test-hpc",
        }

        response = client.post(
            f"{API_BASE}/ingestions/from-path",
            json=payload,
            headers={"Authorization": f"Bearer {raw_token}"},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_hpc_username_stored_with_case(self, client, db):
        """Test that hpc_username is stored with the resolved case when provided."""
        # Create SERVICE_ACCOUNT user and API token
        svc_user = _create_service_account(db)
        raw_token, token_hash = generate_token()
        api_token = ApiToken(
            name="HPC Ingestion Token",
            token_hash=token_hash,
            user_id=svc_user.id,
            created_at=datetime.now(timezone.utc),
            revoked=False,
        )
        db.add(api_token)
        db.commit()

        machine = Machine(
            name="test-hpc",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.commit()

        # Create a case for the test execution
        case = Case(
            name="test_case",
            machine_id=machine.id,
            hpc_username="hpc_user_test",
        )
        db.add(case)
        db.flush()
        db.commit()

        # Mock the necessary functions
        with (
            patch(
                "app.features.ingestion.api.archive._validate_archive_path"
            ) as mock_validate,
            patch(
                "app.features.ingestion.api.archive._run_ingest_archive"
            ) as mock_ingest,
        ):
            mock_validate.return_value = None

            mock_sim = ExecutionCreate(
                caseHash="test-case-hash",
                caseId=case.id,
                executionId="1081156.251218-200923",
                compsetLongName="test_compset",
                compsetAlias="test_alias",
                gridAlias="test_grid",
                gridLongName="1x1",
                status=ExecutionStatus.RUNNING,
                initializationType="cold",
                simulationStartDate=date.today(),
            )

            mock_result = MagicMock()
            mock_result.created_count = 1
            mock_result.duplicate_count = 0
            mock_result.errors = []
            mock_result.executions = [mock_sim]
            mock_ingest.return_value = mock_result

            payload = {
                "archive_path": "/fake/path/archive.tar.gz",
                "machine_name": "test-hpc",
                "hpc_username": "hpc_user_test",
            }

            response = client.post(
                f"{API_BASE}/ingestions/from-path",
                json=payload,
                headers={"Authorization": f"Bearer {raw_token}"},
            )

            assert response.status_code == status.HTTP_201_CREATED
            mock_ingest.assert_called_once()
            assert mock_ingest.call_args.kwargs["hpc_username"] == "hpc_user_test"

            execution = (
                db.query(Execution)
                .filter(Execution.execution_id == "1081156.251218-200923")
                .first()
            )
            assert execution is not None
            persisted_case = db.query(Case).filter(Case.id == execution.case_id).first()
            assert persisted_case is not None
            assert persisted_case.hpc_username == "hpc_user_test"
