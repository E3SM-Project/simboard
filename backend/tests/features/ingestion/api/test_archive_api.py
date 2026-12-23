"""Tests for the ingestion API endpoints.

This test module provides comprehensive coverage for the ingestion API,
including path-based and upload-based ingestion endpoints.
"""

import gzip
import tarfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, ValidationError
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api.version import API_BASE
from app.core.config import settings
from app.features.catalog.enums import ArtifactKind
from app.features.catalog.models import Case, Execution
from app.features.catalog.schemas.execution import ExecutionCreate
from app.features.ingestion.api.archive import (
    _build_hpc_upload_payload,
    _build_ingestion_state_response,
    _normalize_processed_execution_ids,
    _run_ingest_archive,
    _save_uploaded_file_and_hash,
    _validate_archive_path,
    _validate_upload_file,
    ingest_from_hpc_upload,
    ingest_from_upload,
    persist_archive_checkpoints,
    persist_execution_discovery_results,
)
from app.features.ingestion.enums import (
    ExecutionDiscoveryOutcome,
    IngestionSourceType,
    IngestionStatus,
)
from app.features.ingestion.ingest import IngestArchiveResult
from app.features.ingestion.models import (
    ArchiveScanCheckpoint,
    ExecutionDiscoveryResult,
    Ingestion,
)
from app.features.ingestion.parsers.parser import ArchiveValidationError
from app.features.ingestion.parsers.types import ParsedExecution
from app.features.ingestion.persistence import _resolve_ingestion_status
from app.features.ingestion.schemas.archive_state import (
    ArchiveCheckpointsRequest,
    ExecutionDiscoveryResultsRequest,
    IngestionStateResponse,
)
from app.features.machine.models import Machine
from app.features.user.manager import current_active_user
from app.features.user.models import User, UserRole
from app.main import app
from tests.features.site.utils import get_or_create_site
from tests.fixtures.continuation_case import (
    CASE_NAME,
    ENV_BUILD,
    ENV_CASE,
    EXECUTIONS,
    stage_continuation_case,
)


@pytest.fixture(autouse=True)
def override_auth_dependency(normal_user_sync):
    """Auto-login a test user for endpoints requiring authentication."""

    def fake_current_user():
        return User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.ADMIN,
        )

    app.dependency_overrides[current_active_user] = fake_current_user

    yield
    app.dependency_overrides.clear()


# Override dependency to simulate a non-admin user
def fake_non_admin_user():
    return User(
        id=1,
        email="user@example.com",
        is_active=True,
        is_verified=True,
        role=UserRole.USER,
    )


def _create_case(
    db: Session,
    name: str,
    *,
    machine: Machine | None = None,
    hpc_username: str = "test-user",
    case_group: str | None = None,
) -> Case:
    if machine is None:
        machine = db.query(Machine).first()
        assert machine is not None

    case = Case(
        name=name,
        machine_id=machine.id,
        hpc_username=hpc_username,
        case_group=case_group,
    )
    db.add(case)
    db.flush()
    return case


@pytest.mark.parametrize(
    "created_count,error_count,expected_status",
    [
        (1, 0, "success"),
        (0, 0, "success"),
        (1, 1, "partial"),
        (0, 1, "failed"),
    ],
)
def test_resolve_ingestion_status(created_count, error_count, expected_status):
    assert _resolve_ingestion_status(created_count, error_count) == expected_status


@pytest.mark.parametrize("transport", ["path", "hpc-upload", "upload"])
@pytest.mark.parametrize("duplicate_count", [0, 2], ids=["empty", "duplicate-only"])
def test_error_free_noop_ingestion_records_success(
    client, db, tmp_path, transport, duplicate_count
):
    machine = db.query(Machine).first()
    archive_path = tmp_path / "noop.tar.gz"
    archive_path.write_bytes(b"noop-archive")
    payload = {"machine_name": machine.name}

    with patch(
        "app.features.ingestion.api.archive.ingest_archive",
        return_value=IngestArchiveResult(
            executions=[], created_count=0, duplicate_count=duplicate_count, errors=[]
        ),
    ):
        if transport == "path":
            response = client.post(
                f"{API_BASE}/ingestions/from-path",
                json={**payload, "archive_path": str(archive_path)},
            )
            source_reference = str(archive_path)
        else:
            source_reference = archive_path.name
            if transport == "hpc-upload":
                source_reference = "/archive/noop-case"
                payload.update(
                    case_path=source_reference, processed_execution_ids=["100.1-1"]
                )
            response = client.post(
                f"{API_BASE}/ingestions/from-{transport}",
                data=payload,
                files={
                    "file": (archive_path.name, b"noop-archive", "application/gzip")
                },
            )

    assert response.status_code == (200 if transport == "path" else 201), response.text
    assert response.json() == {
        "created_count": 0,
        "duplicate_count": duplicate_count,
        "executions": [],
        "errors": [],
    }
    ingestion = db.query(Ingestion).filter_by(source_reference=source_reference).one()
    assert ingestion.status == "success"
    assert ingestion.created_count == 0
    assert ingestion.duplicate_count == duplicate_count
    assert ingestion.error_count == 0


@pytest.mark.parametrize("transport", ["path", "hpc-upload", "upload"])
@pytest.mark.parametrize("existing_type", ["new", None, "development", "production"])
def test_ingested_case_defaults_preserve_existing_types(
    client, db, tmp_path, transport, existing_type
):
    case_path = stage_continuation_case(tmp_path)
    machine = db.query(Machine).filter_by(name="chrysalis").one()
    if existing_type != "new":
        case = _create_case(db, CASE_NAME, machine=machine, hpc_username="ac.kai.zhang")
        case.simulation_type = existing_type
        db.flush()

    payload = {"machine_name": machine.name, "hpc_username": "ac.kai.zhang"}
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as stream:
        stream.add(case_path, arcname=case_path.name)
    for attempt in range(2):
        if transport == "path":
            response = client.post(
                f"{API_BASE}/ingestions/from-path",
                json={**payload, "archive_path": str(case_path)},
            )
        else:
            if transport == "hpc-upload":
                payload.update(
                    case_path=str(case_path), processed_execution_ids=list(EXECUTIONS)
                )
            response = client.post(
                f"{API_BASE}/ingestions/from-{transport}",
                data=payload,
                files={"file": ("case.tar.gz", archive.getvalue(), "application/gzip")},
            )
        assert response.status_code == (
            200 if transport == "path" and attempt else 201
        ), response.text
        assert response.json()["created_count"] == (
            len(EXECUTIONS) if attempt == 0 else 0
        )
        case = db.query(Case).filter_by(name=CASE_NAME, machine_id=machine.id).one()
        db.refresh(case)
        assert case.simulation_type == (
            "development" if existing_type == "new" else existing_type
        )


@pytest.mark.parametrize(
    "argument,alias",
    [
        ("-compset F20TR-GHG", "F20TR-GHG"),
        ("--compset=F20TR-GHG", "F20TR-GHG"),
        ("-compset=1850_EAM_ELM", None),
        ("--compset 1850_EAM_ELM", None),
        ("", None),
    ],
)
def test_component_metadata_survives_api_ingestion_and_catalog_reads(
    client, db, tmp_path, argument, alias
):
    case_path = stage_continuation_case(tmp_path)
    for path in case_path.glob("*/CaseDocs.*/README.case.*.gz"):
        with gzip.open(path, "wt") as stream:
            stream.write(f"create_newcase {argument} --res ne30\n")
    response = client.post(
        f"{API_BASE}/ingestions/from-path",
        json={"machine_name": "chrysalis", "archive_path": str(case_path)},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created_count"] == len(EXECUTIONS)
    for execution in db.query(Execution).all():
        assert execution.compset_long_name.startswith("20TRSOI_EAM%")
        assert execution.compset_alias == alias
        response = client.get(f"{API_BASE}/executions/{execution.id}")
        assert response.status_code == 200, response.text
        assert response.json()["compsetLongName"] == execution.compset_long_name
        assert response.json()["compsetAlias"] == alias
        assert "compset" not in response.json()
    response = client.get(
        f"{API_BASE}/executions",
        params={
            "compset_long_name": execution.compset_long_name,
            "sort_by": "compset_long_name",
        },
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == len(EXECUTIONS)
    assert all(row["compsetAlias"] == alias for row in response.json()["items"])


def test_missing_xml_component_set_fails_before_case_creation(client, db, tmp_path):
    case_path = stage_continuation_case(tmp_path)
    for path in case_path.glob("*/CaseDocs.*/env_case.xml.*.gz"):
        with gzip.open(path, "wt") as stream:
            stream.write(
                "\n".join(
                    line for line in ENV_CASE.splitlines() if 'id="COMPSET"' not in line
                )
            )
    response = client.post(
        f"{API_BASE}/ingestions/from-path",
        json={"machine_name": "chrysalis", "archive_path": str(case_path)},
    )
    assert response.status_code == 400, response.text
    assert response.json()["created_count"] == 0
    assert all(
        error["field"] == "compset_long_name" for error in response.json()["errors"]
    )
    assert db.query(Case).count() == 0
    assert db.query(Execution).count() == 0


@pytest.mark.parametrize(
    "argument,alias",
    [
        ("--res arcticx4", "arcticx4"),
        ("-res arcticx4", "arcticx4"),
        ("--res=arcticx4", "arcticx4"),
        ("-res=arcticx4", "arcticx4"),
        ("", None),
    ],
)
def test_grid_metadata_survives_api_ingestion_and_catalog_reads(
    client, db, tmp_path, argument, alias
):
    case_path = stage_continuation_case(tmp_path)
    for path in case_path.glob("*/CaseDocs.*/README.case.*.gz"):
        with gzip.open(path, "wt") as stream:
            stream.write(f"create_newcase {argument}\n")
    response = client.post(
        f"{API_BASE}/ingestions/from-path",
        json={"machine_name": "chrysalis", "archive_path": str(case_path)},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created_count"] == len(EXECUTIONS)
    for execution in db.query(Execution).all():
        db.refresh(execution)
        assert execution.grid_alias == alias
        assert execution.grid_long_name.startswith("a%ne30np4.pg2_l%r05_")
        response = client.get(f"{API_BASE}/executions/{execution.id}")
        assert response.status_code == 200, response.text
        assert response.json()["gridAlias"] == alias
        assert response.json()["gridLongName"] == execution.grid_long_name
        assert "gridName" not in response.json()
        assert "gridResolution" not in response.json()
    params = {"grid_long_name": execution.grid_long_name, "sort_by": "grid_long_name"}
    if alias is not None:
        params["grid_alias"] = alias
    response = client.get(f"{API_BASE}/executions", params=params)
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == len(EXECUTIONS)
    assert all(row["gridAlias"] == alias for row in response.json()["items"])
    response = client.get(f"{API_BASE}/executions/filter-options")
    assert response.status_code == 200, response.text
    assert response.json()["gridAliases"] == ([alias] if alias else [])
    assert response.json()["gridLongNames"] == [execution.grid_long_name]


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_xml_grid_fails_before_case_creation(client, db, tmp_path, value):
    case_path = stage_continuation_case(tmp_path)
    for path in case_path.glob("*/CaseDocs.*/env_build.xml.*.gz"):
        with gzip.open(path, "wt") as stream:
            stream.write(
                "<config>"
                + (f'<entry id="GRID" value="{value}" />' if value is not None else "")
                + "</config>"
            )
    response = client.post(
        f"{API_BASE}/ingestions/from-path",
        json={"machine_name": "chrysalis", "archive_path": str(case_path)},
    )
    assert response.status_code == 400, response.text
    assert response.json()["created_count"] == 0
    assert len(response.json()["errors"]) == len(EXECUTIONS)
    assert all(
        error["field"] == "grid_long_name" for error in response.json()["errors"]
    )
    assert db.query(Case).count() == 0
    assert db.query(Execution).count() == 0


@pytest.mark.parametrize("all_invalid", [False, True])
@pytest.mark.parametrize("failure", ["missing", "ambiguous", "missing_lid"])
def test_path_parser_rejections_preserve_errors_and_partial_ingestion(
    client, db, tmp_path, all_invalid, failure
):
    case = stage_continuation_case(tmp_path)
    invalid_ids = set(EXECUTIONS) if all_invalid else {next(iter(EXECUTIONS))}
    for execution_id in invalid_ids:
        execution = case / execution_id
        if failure == "missing_lid":
            next(execution.glob("e3sm_timing.*")).write_text("Case : case\n")
        else:
            metadata = next(execution.glob("CaseDocs.*/env_build.xml.*.gz"))
            if failure == "missing":
                metadata.unlink()
            else:
                metadata.with_name("env_build.xml.extra.gz").write_bytes(
                    metadata.read_bytes()
                )
    response = client.post(
        f"{API_BASE}/ingestions/from-path",
        json={
            "archive_path": str(case),
            "machine_name": "chrysalis",
            "selected_execution_ids": list(EXECUTIONS),
        },
    )

    assert response.status_code == (400 if all_invalid else 201), response.text
    body = response.json()
    assert body["created_count"] == len(EXECUTIONS) - len(invalid_ids)
    assert len(body["errors"]) == len(invalid_ids)
    expected_code = {
        "missing": "missing_required_file",
        "ambiguous": "multiple_matching_files",
        "missing_lid": "missing_required_value",
    }[failure]
    assert all(
        error["code"] == expected_code and error["message"] for error in body["errors"]
    )
    assert {
        Path(error["execution_dir"]).name for error in body["errors"]
    } == invalid_ids
    audit = db.query(Ingestion).one()
    assert audit.status == ("failed" if all_invalid else "partial")
    assert audit.error_count == len(invalid_ids)
    assert set(audit.processed_execution_ids) == set(EXECUTIONS) - invalid_ids
    assert db.query(Execution).count() == body["created_count"]


@pytest.mark.parametrize("all_invalid", [False, True])
@pytest.mark.parametrize("transport", ["path", "hpc-upload"])
def test_hpc_validation_preserves_audit_and_only_tracks_successful_ids(
    client, db, tmp_path, all_invalid, transport
):
    case = stage_continuation_case(tmp_path)
    invalid_ids = set(EXECUTIONS) if all_invalid else {next(iter(EXECUTIONS))}
    for execution_id in invalid_ids:
        path = next((case / execution_id).glob("CaseDocs.*/env_build.xml.*.gz"))
        with gzip.open(path, "wt") as stream:
            stream.write("<config />")
    payload = {
        "machine_name": "chrysalis",
        "archive_path": str(case),
        "selected_execution_ids": list(EXECUTIONS),
    }
    if transport == "path":
        response = client.post(f"{API_BASE}/ingestions/from-path", json=payload)
    else:
        archive = BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as stream:
            stream.add(case, arcname=case.name)
        response = client.post(
            f"{API_BASE}/ingestions/from-hpc-upload",
            data={
                "machine_name": "chrysalis",
                "case_path": str(case),
                "processed_execution_ids": list(EXECUTIONS),
            },
            files={"file": ("case.tar.gz", archive.getvalue(), "application/gzip")},
        )

    assert response.status_code == (
        400 if all_invalid and transport == "path" else 201
    ), response.text
    assert response.json()["created_count"] == len(EXECUTIONS) - len(invalid_ids)
    assert len(response.json()["errors"]) == len(invalid_ids)
    assert all(
        error["field"] == "grid_long_name" for error in response.json()["errors"]
    )
    audit = db.query(Ingestion).one()
    assert audit.status == ("failed" if all_invalid else "partial")
    assert audit.error_count == len(invalid_ids)
    assert set(audit.processed_execution_ids) == set(EXECUTIONS) - invalid_ids
    state = client.get(
        f"{API_BASE}/ingestions/state", params={"machine_name": "chrysalis"}
    )
    assert (
        set(state.json()["cases"][str(case)]["processed_execution_ids"])
        == set(EXECUTIONS) - invalid_ids
    )

    # A retry with only successful executions is a duplicate-only no-op.
    if not all_invalid:
        payload["selected_execution_ids"] = sorted(set(EXECUTIONS) - invalid_ids)
        response = client.post(f"{API_BASE}/ingestions/from-path", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["duplicate_count"] == len(EXECUTIONS) - len(invalid_ids)
        assert response.json()["errors"] == []

    # Corrected metadata remains eligible after a failed or partial ingestion.
    for execution_id in invalid_ids:
        path = next((case / execution_id).glob("CaseDocs.*/env_build.xml.*.gz"))
        with gzip.open(path, "wt") as stream:
            stream.write(ENV_BUILD)
    payload["selected_execution_ids"] = sorted(invalid_ids)
    response = client.post(f"{API_BASE}/ingestions/from-path", json=payload)
    assert response.status_code == 201, response.text
    assert response.json()["created_count"] == len(invalid_ids)


@pytest.mark.parametrize("processed_ids", [None, [], list(EXECUTIONS)])
def test_path_selection_limits_persisted_processed_ids(
    client, db, tmp_path, processed_ids
):
    case_path = stage_continuation_case(tmp_path)
    selected_id = next(iter(EXECUTIONS))
    payload = {
        "archive_path": str(case_path),
        "machine_name": "chrysalis",
        "selected_execution_ids": [selected_id],
    }
    if processed_ids is not None:
        payload["processed_execution_ids"] = processed_ids

    response = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

    assert response.status_code == 201, response.text
    assert response.json()["created_count"] == 1
    assert [row.execution_id for row in db.query(Execution).all()] == [selected_id]
    ingestion = db.query(Ingestion).filter_by(source_reference=str(case_path)).one()
    assert ingestion.processed_execution_ids == [selected_id]
    state = client.get(
        f"{API_BASE}/ingestions/state", params={"machine_name": "chrysalis"}
    )
    assert state.status_code == 200, state.text
    assert state.json()["cases"][str(case_path)]["processed_execution_ids"] == [
        selected_id
    ]


@pytest.mark.parametrize(
    "username", ["ac.kai.zhang", " ac.kai.zhang ", "other-user", None]
)
def test_new_v3_upload_classifies_only_matching_identity(
    client, db, tmp_path, username
):
    case_path = stage_continuation_case(tmp_path)
    machine = db.query(Machine).filter_by(name="chrysalis").one()
    unrelated_case = _create_case(
        db, CASE_NAME, machine=machine, hpc_username="other-user"
    )
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as stream:
        stream.add(case_path, arcname=case_path.name)
    payload = {
        "machine_name": "chrysalis",
        "case_path": str(case_path),
        "processed_execution_ids": list(EXECUTIONS),
        "simulation_type": "production",
    }
    if username is not None:
        payload["hpc_username"] = username
    response = client.post(
        f"{API_BASE}/ingestions/from-hpc-upload",
        data=payload,
        files={"file": ("case.tar.gz", archive.getvalue(), "application/gzip")},
    )
    assert response.status_code == 201, response.text
    case = db.query(Case).filter_by(name=CASE_NAME, hpc_username="ac.kai.zhang").one()
    assert case.simulation_type == (
        "production"
        if username and username.strip() == "ac.kai.zhang"
        else "development"
    )
    db.refresh(unrelated_case)
    assert unrelated_case.simulation_type is None

    # Simulate a historical unclassified case, then exercise duplicate-only parsing.
    case.simulation_type = None
    db.flush()
    response = client.post(
        f"{API_BASE}/ingestions/from-hpc-upload",
        data=payload,
        files={"file": ("case.tar.gz", archive.getvalue(), "application/gzip")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created_count"] == 0
    assert response.json()["duplicate_count"] == len(EXECUTIONS)
    db.refresh(case)
    assert case.simulation_type == (
        "production" if username and username.strip() == "ac.kai.zhang" else None
    )
    db.refresh(unrelated_case)
    assert unrelated_case.simulation_type is None


class TestExecutionDiscoveryResultsEndpoint:
    @staticmethod
    def _persist_concurrently(
        bind, payloads: list[ExecutionDiscoveryResultsRequest]
    ) -> list[str]:
        user = User(
            id=uuid.uuid4(),
            email="concurrency@example.com",
            is_active=True,
            is_verified=True,
            role=UserRole.ADMIN,
        )

        def persist(payload: ExecutionDiscoveryResultsRequest) -> str:
            session = Session(bind=bind)
            try:
                persist_execution_discovery_results(
                    payload,
                    db=session,
                    user=user,
                )
                return "success"
            except HTTPException as exc:
                return f"http_{exc.status_code}"
            finally:
                session.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(persist, payloads))

    def test_batch_insert_is_idempotent_and_visible_in_state(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        payload = {
            "machine_name": machine.name,
            "results": [
                {
                    "case_identity": "campaign/case-a",
                    "execution_id": "100.1-1",
                    "outcome": "accepted",
                },
                {
                    "case_identity": "campaign/case-a",
                    "execution_id": "101.1-1",
                    "outcome": "rejected_incomplete",
                },
            ],
        }

        first = client.post(f"{API_BASE}/ingestions/discovery-results", json=payload)
        second = client.post(f"{API_BASE}/ingestions/discovery-results", json=payload)

        assert first.status_code == 201
        assert first.json() == {"inserted_count": 2, "existing_count": 0}
        assert second.status_code == 201
        assert second.json() == {"inserted_count": 0, "existing_count": 2}
        state = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": machine.name}
        )
        assert state.status_code == 200
        assert state.json()["discovery_results"]["campaign/case-a"] == [
            {**result, "errors": []} for result in payload["results"]
        ]

    def test_idempotency_reread_loads_only_requested_composite_identity(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        machine_name = machine.name
        case_identity = f"bounded-reread-{uuid.uuid4()}"
        db.add_all(
            [
                ExecutionDiscoveryResult(
                    machine_id=machine.id,
                    case_identity=case_identity,
                    execution_id=execution_id,
                    outcome=ExecutionDiscoveryOutcome.ACCEPTED,
                )
                for execution_id in ("100.1-1", "unrelated.1-1")
            ]
        )
        db.commit()
        db.expunge_all()
        loaded_execution_ids: list[str] = []

        def record_load(result: ExecutionDiscoveryResult, _: Any) -> None:
            loaded_execution_ids.append(result.execution_id)

        event.listen(ExecutionDiscoveryResult, "load", record_load)
        try:
            response = client.post(
                f"{API_BASE}/ingestions/discovery-results",
                json={
                    "machine_name": machine_name,
                    "results": [
                        {
                            "case_identity": case_identity,
                            "execution_id": "100.1-1",
                            "outcome": "accepted",
                        }
                    ],
                },
            )
        finally:
            event.remove(ExecutionDiscoveryResult, "load", record_load)

        assert response.status_code == 201
        assert loaded_execution_ids == ["100.1-1"]

    def test_current_validation_refreshes_accepted_outcome(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        base: dict[str, Any] = {
            "machine_name": machine.name,
            "results": [
                {
                    "case_identity": "case-a",
                    "execution_id": "100.1-1",
                    "outcome": "accepted",
                }
            ],
        }
        assert (
            client.post(
                f"{API_BASE}/ingestions/discovery-results", json=base
            ).status_code
            == 201
        )
        base["results"][0]["outcome"] = "rejected_invalid"
        errors = [
            {
                "field": "grid_long_name",
                "code": "string_type",
                "message": "Invalid grid",
            }
        ]
        base["results"][0]["errors"] = errors

        response = client.post(f"{API_BASE}/ingestions/discovery-results", json=base)

        assert response.status_code == 201
        stored = db.query(ExecutionDiscoveryResult).one()
        db.refresh(stored)
        assert stored.outcome == ExecutionDiscoveryOutcome.REJECTED_INVALID
        assert stored.errors == errors
        state = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": machine.name}
        )
        assert state.json()["discovery_results"]["case-a"][0]["errors"] == errors

    @pytest.mark.parametrize("previous", ["rejected_incomplete", "rejected_invalid"])
    @pytest.mark.parametrize(
        "current", ["accepted", "rejected_incomplete", "rejected_invalid"]
    )
    def test_revalidation_refreshes_rejected_outcomes(
        self, client, db: Session, previous, current
    ) -> None:
        machine = db.query(Machine).first()
        endpoint = f"{API_BASE}/ingestions/discovery-results"
        payload = {
            "machine_name": machine.name,
            "results": [
                {
                    "case_identity": "case-a",
                    "execution_id": "100.1-1",
                    "outcome": previous,
                }
            ],
        }
        assert client.post(endpoint, json=payload).status_code == 201
        original = db.query(ExecutionDiscoveryResult).one()
        original_id = original.id
        # Rejection reports count "new" rejections by first detection time.
        first_detected_at = original.created_at
        payload["results"][0]["outcome"] = current

        for _ in range(2):
            response = client.post(endpoint, json=payload)
            assert response.status_code == 201, response.text
            assert response.json() == {"inserted_count": 0, "existing_count": 1}
            db.refresh(original)
            assert original.outcome == current
            assert original.id == original_id
            assert original.created_at == first_detected_at
        assert db.query(ExecutionDiscoveryResult).count() == 1

    def test_current_validation_refreshes_batch(self, client, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        endpoint = f"{API_BASE}/ingestions/discovery-results"
        existing = {
            "case_identity": "case-a",
            "execution_id": "100.1-1",
            "outcome": "accepted",
        }
        assert (
            client.post(
                endpoint,
                json={
                    "machine_name": machine.name,
                    "results": [
                        existing,
                        {
                            **existing,
                            "execution_id": "102.1-1",
                            "outcome": "rejected_incomplete",
                        },
                    ],
                },
            ).status_code
            == 201
        )

        response = client.post(
            endpoint,
            json={
                "machine_name": machine.name,
                "results": [
                    {**existing, "execution_id": "102.1-1"},
                    {
                        "case_identity": "case-a",
                        "execution_id": "101.1-1",
                        "outcome": "accepted",
                    },
                    {**existing, "outcome": "rejected_invalid"},
                ],
            },
        )

        assert response.status_code == 201
        assert (
            db.query(ExecutionDiscoveryResult)
            .filter_by(execution_id="102.1-1")
            .one()
            .outcome
            == ExecutionDiscoveryOutcome.ACCEPTED
        )
        assert (
            db.query(ExecutionDiscoveryResult)
            .filter(ExecutionDiscoveryResult.execution_id == "101.1-1")
            .one_or_none()
            is not None
        )

    def test_concurrent_identical_inserts_both_succeed(self, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        identity = f"concurrent-identical-{uuid.uuid4()}"
        payload = ExecutionDiscoveryResultsRequest.model_validate(
            {
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": identity,
                        "execution_id": "100.1-1",
                        "outcome": "accepted",
                    }
                ],
            }
        )

        results = self._persist_concurrently(db.get_bind().engine, [payload, payload])

        assert results == ["success", "success"]
        assert (
            db.query(ExecutionDiscoveryResult)
            .filter(ExecutionDiscoveryResult.case_identity == identity)
            .count()
            == 1
        )

    def test_concurrent_differing_inserts_keep_one_current_outcome(
        self, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        identity = f"concurrent-conflict-{uuid.uuid4()}"
        base = ExecutionDiscoveryResultsRequest.model_validate(
            {
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": identity,
                        "execution_id": "100.1-1",
                        "outcome": "accepted",
                    }
                ],
            }
        )
        conflicting = ExecutionDiscoveryResultsRequest.model_validate(
            {
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": identity,
                        "execution_id": "100.1-1",
                        "outcome": "rejected_invalid",
                    }
                ],
            }
        )

        results = self._persist_concurrently(db.get_bind().engine, [base, conflicting])

        assert results[0] == "success"
        assert results[1] == "success"
        assert (
            db.query(ExecutionDiscoveryResult)
            .filter(ExecutionDiscoveryResult.case_identity == identity)
            .count()
            == 1
        )
        assert db.query(ExecutionDiscoveryResult).filter_by(
            case_identity=identity
        ).one().outcome in {
            ExecutionDiscoveryOutcome.ACCEPTED,
            ExecutionDiscoveryOutcome.REJECTED_INVALID,
        }

    @pytest.mark.parametrize("rejected", ["rejected_incomplete", "rejected_invalid"])
    def test_concurrent_revalidation_keeps_one_current_outcome(
        self, db: Session, rejected
    ):
        machine = db.query(Machine).first()
        identity = f"concurrent-revalidation-{uuid.uuid4()}"
        previous = ExecutionDiscoveryResultsRequest.model_validate(
            {
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": identity,
                        "execution_id": "100.1-1",
                        "outcome": rejected,
                    }
                ],
            }
        )
        accepted = previous.model_copy(deep=True)
        accepted.results[0].outcome = ExecutionDiscoveryOutcome.ACCEPTED
        bind = db.get_bind().engine
        assert self._persist_concurrently(bind, [previous]) == ["success"]

        results = self._persist_concurrently(bind, [previous, accepted])

        assert results[1] == "success"
        assert results[0] == "success"
        assert db.query(ExecutionDiscoveryResult).filter_by(
            case_identity=identity
        ).one().outcome in {ExecutionDiscoveryOutcome.ACCEPTED, rejected}

    def test_conflicting_batch_input_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionDiscoveryResultsRequest.model_validate(
                {
                    "machine_name": "perlmutter",
                    "results": [
                        {
                            "case_identity": "case-a",
                            "execution_id": "100.1-1",
                            "outcome": "accepted",
                        },
                        {
                            "case_identity": "case-a",
                            "execution_id": "100.1-1",
                            "outcome": "rejected_invalid",
                        },
                    ],
                }
            )

    def test_non_admin_is_forbidden(self, client, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        app.dependency_overrides[current_active_user] = fake_non_admin_user

        response = client.post(
            f"{API_BASE}/ingestions/discovery-results",
            json={
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": "case-a",
                        "execution_id": "100.1-1",
                        "outcome": "accepted",
                    }
                ],
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == (
            "Only administrators and service accounts may persist discovery results."
        )

    def test_blank_machine_name_is_rejected(self, client) -> None:
        response = client.post(
            f"{API_BASE}/ingestions/discovery-results",
            json={
                "machine_name": "   ",
                "results": [
                    {
                        "case_identity": "case-a",
                        "execution_id": "100.1-1",
                        "outcome": "accepted",
                    }
                ],
            },
        )

        assert response.status_code == 422

    @pytest.mark.parametrize("field", ["case_identity", "execution_id"])
    def test_blank_identifiers_are_rejected(
        self, client, db: Session, field: str
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        result = {
            "case_identity": "case-a",
            "execution_id": "100.1-1",
            "outcome": "accepted",
        }
        result[field] = "   "

        response = client.post(
            f"{API_BASE}/ingestions/discovery-results",
            json={"machine_name": machine.name, "results": [result]},
        )

        assert response.status_code == 422

    def test_machine_and_case_identity_are_isolated(self, client, db: Session) -> None:
        first_machine = TestGetIngestionStateEndpoint._create_machine(
            db, f"machine-a-{uuid.uuid4()}"
        )
        second_machine = TestGetIngestionStateEndpoint._create_machine(
            db, f"machine-b-{uuid.uuid4()}"
        )
        endpoint = f"{API_BASE}/ingestions/discovery-results"

        for machine, case_identity, outcome in (
            (first_machine, "case-a", "accepted"),
            (first_machine, "case-b", "rejected_invalid"),
            (second_machine, "case-a", "rejected_incomplete"),
        ):
            response = client.post(
                endpoint,
                json={
                    "machine_name": machine.name,
                    "results": [
                        {
                            "case_identity": case_identity,
                            "execution_id": "100.1-1",
                            "outcome": outcome,
                        }
                    ],
                },
            )
            assert response.status_code == 201

        first_state = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": first_machine.name},
        ).json()["discovery_results"]
        second_state = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": second_machine.name},
        ).json()["discovery_results"]

        assert set(first_state) == {"case-a", "case-b"}
        assert first_state["case-a"][0]["outcome"] == "accepted"
        assert second_state["case-a"][0]["outcome"] == "rejected_incomplete"

    def test_service_account_is_authorized(self, client, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        app.dependency_overrides[current_active_user] = lambda: User(
            id=uuid.uuid4(),
            email="service@example.com",
            is_active=True,
            is_verified=True,
            role=UserRole.SERVICE_ACCOUNT,
        )

        response = client.post(
            f"{API_BASE}/ingestions/discovery-results",
            json={
                "machine_name": machine.name,
                "results": [
                    {
                        "case_identity": "case-a",
                        "execution_id": "100.1-1",
                        "outcome": "accepted",
                    }
                ],
            },
        )

        assert response.status_code == 201

    def test_state_response_defaults_missing_discovery_results(self) -> None:
        state = IngestionStateResponse.model_validate(
            {"machine_name": "perlmutter", "cases": {}}
        )

        assert state.discovery_results == {}


class TestArchiveCheckpointsEndpoint:
    @pytest.mark.parametrize(
        "prefix", ["", "chrysalis_e3sm_", "compy_e3sm_", "machine_name_project_tag_"]
    )
    def test_batch_is_idempotent_and_get_is_range_filtered(
        self, client, db: Session, prefix: str
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        endpoint = f"{API_BASE}/ingestions/archive-checkpoints"
        payload = {
            "machine_name": machine.name,
            "archive_name": "OLD_PERF",
            "snapshots": [
                {
                    "archive_month": "2025-01",
                    "snapshot_name": f"performance_archive_{prefix}2025_01_10_00_00_00",
                },
                {
                    "archive_month": "2025-02",
                    "snapshot_name": f"performance_archive_{prefix}2025_02_10_00_00_00",
                },
            ],
        }

        first = client.post(endpoint, json=payload)
        second = client.post(endpoint, json=payload)
        response = client.get(
            endpoint,
            params={
                "machine_name": machine.name,
                "archive_name": "OLD_PERF",
                "archive_start": "2025-02",
                "archive_end": "2025-02",
            },
        )

        assert first.status_code == 201
        assert first.json() == {"inserted_count": 2, "existing_count": 0}
        assert second.json() == {"inserted_count": 0, "existing_count": 2}
        assert response.status_code == 200
        assert response.json()["snapshots"] == payload["snapshots"][1:]

    def test_non_admin_cannot_persist(self, db: Session) -> None:
        machine = db.query(Machine).first()
        assert machine is not None
        request = ArchiveCheckpointsRequest(
            machine_name=machine.name,
            archive_name="OLD_PERF",
            snapshots=[
                {
                    "archive_month": "2025-01",
                    "snapshot_name": "performance_archive_2025_01_10_00_00_00",
                }
            ],
        )

        with pytest.raises(HTTPException) as exc_info:
            persist_archive_checkpoints(
                request,
                db=db,
                user=fake_non_admin_user(),
            )

        assert exc_info.value.status_code == 403
        assert db.query(ArchiveScanCheckpoint).count() == 0


class TestGetIngestionStateEndpoint:
    @staticmethod
    def _create_machine(db: Session, name: str) -> Machine:
        machine = db.query(Machine).filter(Machine.name == name).one_or_none()
        if machine is not None:
            return machine

        machine = Machine(
            name=name,
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(machine)
        db.flush()
        return machine

    @staticmethod
    def _create_ingestion_with_execution(
        db: Session,
        *,
        user_id,
        machine: Machine,
        source_type: IngestionSourceType,
        source_reference: str,
        execution_id: str,
        case_name: str,
    ) -> None:
        case = _create_case(db, case_name, machine=machine)

        ingestion = Ingestion(
            source_type=source_type,
            source_reference=source_reference,
            machine_id=machine.id,
            triggered_by=user_id,
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
            processed_execution_ids=[execution_id],
        )
        db.add(ingestion)
        db.flush()

        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=case.id,
                execution_id=execution_id,
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="ne30pg2_r05_IcoswISC30E3r5",
                grid_long_name="1x1",
                status="completed",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=user_id,
                last_updated_by=user_id,
                ingestion_id=ingestion.id,
            )
        )

    def test_endpoint_aggregates_hpc_path_and_hpc_upload_state_and_excludes_browser_uploads(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        user_id = normal_user_sync["id"]

        self._create_ingestion_with_execution(
            db,
            user_id=user_id,
            machine=machine,
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case_a",
            execution_id="101.1-1",
            case_name="state_case_a_1",
        )
        self._create_ingestion_with_execution(
            db,
            user_id=user_id,
            machine=machine,
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case_a",
            execution_id="100.1-1",
            case_name="state_case_a_2",
        )
        self._create_ingestion_with_execution(
            db,
            user_id=user_id,
            machine=machine,
            source_type=IngestionSourceType.HPC_UPLOAD,
            source_reference="/archive/case_upload",
            execution_id="102.1-1",
            case_name="state_case_upload_hpc",
        )
        self._create_ingestion_with_execution(
            db,
            user_id=user_id,
            machine=machine,
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="upload.zip",
            execution_id="999.1-1",
            case_name="state_case_upload",
        )
        db.commit()

        res = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": "perlmutter"}
        )

        assert res.status_code == 200
        data = res.json()
        assert data["machine_name"] == "perlmutter"
        assert list(data["cases"]) == ["/archive/case_a", "/archive/case_upload"]
        assert data["cases"]["/archive/case_a"]["processed_execution_ids"] == [
            "100.1-1",
            "101.1-1",
        ]
        assert data["cases"]["/archive/case_upload"]["processed_execution_ids"] == [
            "102.1-1"
        ]
        assert isinstance(data["cases"]["/archive/case_a"]["fingerprint"], str)

    def test_endpoint_accepts_machine_alias(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        self._create_ingestion_with_execution(
            db,
            user_id=normal_user_sync["id"],
            machine=machine,
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case_alias",
            execution_id="200.1-1",
            case_name="state_case_alias",
        )
        db.commit()

        res = client.get(f"{API_BASE}/ingestions/state", params={"machine_name": "pm"})

        assert res.status_code == 200
        assert res.json()["machine_name"] == "perlmutter"

    def test_endpoint_uses_persisted_processed_execution_ids_for_partial_and_duplicate_only_cases(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        user_id = normal_user_sync["id"]

        partial_case = _create_case(db, "state_case_partial", machine=machine)

        partial_ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case_partial",
            machine_id=machine.id,
            triggered_by=user_id,
            status=IngestionStatus.PARTIAL,
            created_count=1,
            duplicate_count=0,
            error_count=1,
            processed_execution_ids=["100.1-1", "101.1-1"],
        )
        db.add(partial_ingestion)
        db.flush()
        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=partial_case.id,
                execution_id="100.1-1",
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="grid",
                grid_long_name="1x1",
                status="completed",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=user_id,
                last_updated_by=user_id,
                ingestion_id=partial_ingestion.id,
            )
        )

        duplicate_only_ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case_duplicate_only",
            machine_id=machine.id,
            triggered_by=user_id,
            status=IngestionStatus.FAILED,
            created_count=0,
            duplicate_count=1,
            error_count=0,
            processed_execution_ids=["200.1-1"],
        )
        db.add(duplicate_only_ingestion)
        db.commit()

        res = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": "perlmutter"}
        )

        assert res.status_code == 200
        data = res.json()["cases"]
        assert data["/archive/case_partial"]["processed_execution_ids"] == [
            "100.1-1",
            "101.1-1",
        ]
        assert data["/archive/case_duplicate_only"]["processed_execution_ids"] == [
            "200.1-1"
        ]

    def test_endpoint_falls_back_to_execution_ids_for_legacy_ingestions_without_persisted_state(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        case = _create_case(db, "legacy_state_case", machine=machine)

        ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/legacy_case",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
            processed_execution_ids=None,
        )
        db.add(ingestion)
        db.flush()
        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=case.id,
                execution_id="legacy-100.1-1",
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="grid",
                grid_long_name="1x1",
                status="completed",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=normal_user_sync["id"],
                last_updated_by=normal_user_sync["id"],
                ingestion_id=ingestion.id,
            )
        )
        db.commit()

        res = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": "perlmutter"}
        )

        assert res.status_code == 200
        assert res.json()["cases"]["/archive/legacy_case"][
            "processed_execution_ids"
        ] == ["legacy-100.1-1"]

    def test_endpoint_falls_back_to_execution_ids_for_legacy_hpc_upload_ingestions_without_persisted_state(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        case = _create_case(db, "legacy_hpc_upload_case", machine=machine)

        ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_UPLOAD,
            source_reference="/archive/legacy_upload_case",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
            processed_execution_ids=None,
        )
        db.add(ingestion)
        db.flush()
        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=case.id,
                execution_id="legacy-upload-100.1-1",
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="grid",
                grid_long_name="1x1",
                status="completed",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=normal_user_sync["id"],
                last_updated_by=normal_user_sync["id"],
                ingestion_id=ingestion.id,
            )
        )
        db.commit()

        res = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": "perlmutter"}
        )

        assert res.status_code == 200
        assert res.json()["cases"]["/archive/legacy_upload_case"][
            "processed_execution_ids"
        ] == ["legacy-upload-100.1-1"]

    def test_endpoint_handles_many_legacy_ingestions_without_persisted_state(
        self, client, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        user_id = normal_user_sync["id"]

        legacy_case_count = 200

        for index in range(legacy_case_count):
            case = _create_case(db, f"legacy_state_case_{index}", machine=machine)

            ingestion = Ingestion(
                source_type=IngestionSourceType.HPC_PATH,
                source_reference=f"/archive/legacy_case_{index}",
                machine_id=machine.id,
                triggered_by=user_id,
                status=IngestionStatus.SUCCESS,
                created_count=1,
                duplicate_count=0,
                error_count=0,
                processed_execution_ids=None,
            )
            db.add(ingestion)
            db.flush()

            db.add(
                Execution(
                    case_hash="test-case-hash",
                    case_id=case.id,
                    execution_id=f"legacy-{index}.1-1",
                    compset_long_name="FHIST",
                    compset_alias="fhist",
                    grid_alias="grid",
                    grid_long_name="1x1",
                    status="completed",
                    initialization_type="branch",
                    simulation_start_date="2020-01-01",
                    created_by=user_id,
                    last_updated_by=user_id,
                    ingestion_id=ingestion.id,
                )
            )

        db.commit()

        res = client.get(
            f"{API_BASE}/ingestions/state", params={"machine_name": "perlmutter"}
        )

        assert res.status_code == 200
        data = res.json()["cases"]
        assert len(data) == legacy_case_count
        assert data["/archive/legacy_case_0"]["processed_execution_ids"] == [
            "legacy-0.1-1"
        ]
        assert data["/archive/legacy_case_199"]["processed_execution_ids"] == [
            "legacy-199.1-1"
        ]

    def test_endpoint_returns_404_when_machine_missing(self, client) -> None:
        res = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": "does-not-exist-machine"},
        )

        assert res.status_code == 404

    def test_endpoint_returns_403_for_non_admin_user(self, client) -> None:
        app.dependency_overrides[current_active_user] = fake_non_admin_user

        res = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": "perlmutter"},
        )

        app.dependency_overrides.clear()

        assert res.status_code == 403
        assert (
            res.json()["detail"]
            == "Only administrators and service accounts may read ingestion state."
        )

    def test_endpoint_returns_401_without_authentication(self, client) -> None:
        app.dependency_overrides.clear()

        res = client.get(
            f"{API_BASE}/ingestions/state",
            params={"machine_name": "perlmutter"},
        )

        assert res.status_code == 401

    def test_build_ingestion_state_response_skips_blank_case_paths_and_blank_fallback_execution_ids(
        self, db: Session, normal_user_sync
    ) -> None:
        machine = self._create_machine(db, "perlmutter")
        user_id = normal_user_sync["id"]

        db.add(
            Ingestion(
                source_type=IngestionSourceType.HPC_PATH,
                source_reference="",
                machine_id=machine.id,
                triggered_by=user_id,
                status=IngestionStatus.SUCCESS,
                created_count=0,
                duplicate_count=1,
                error_count=0,
                processed_execution_ids=["100.1-1"],
            )
        )

        blank_execution_case = _create_case(db, "blank_execution_case", machine=machine)

        blank_execution_ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/blank_execution",
            machine_id=machine.id,
            triggered_by=user_id,
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
            processed_execution_ids=None,
        )
        db.add(blank_execution_ingestion)
        db.flush()
        db.add(
            Execution(
                case_hash="test-case-hash",
                case_id=blank_execution_case.id,
                execution_id="",
                compset_long_name="FHIST",
                compset_alias="fhist",
                grid_alias="grid",
                grid_long_name="1x1",
                status="completed",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                created_by=user_id,
                last_updated_by=user_id,
                ingestion_id=blank_execution_ingestion.id,
            )
        )

        self._create_ingestion_with_execution(
            db,
            user_id=user_id,
            machine=machine,
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/valid_case",
            execution_id="200.1-1",
            case_name="state_case_valid",
        )
        db.commit()

        response = _build_ingestion_state_response(db, machine.id, machine.name)

        assert response.cases.keys() == {"/archive/valid_case"}
        assert response.cases["/archive/valid_case"].processed_execution_ids == [
            "200.1-1"
        ]

    def test_normalize_processed_execution_ids_returns_none_for_non_list(self) -> None:
        assert _normalize_processed_execution_ids("not-a-list") is None


class TestIngestFromPathEndpoint:
    @staticmethod
    def _create_archive_file(
        tmp_path, name: str = "archive.tar.gz", content: bytes = b"x"
    ):
        archive_path = tmp_path / name
        archive_path.write_bytes(content)

        return archive_path

    def test_endpoint_returns_403_for_non_admin_user(
        self, client, db: Session, tmp_path
    ):
        """Test that non-admin users receive a 403 Forbidden response."""
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        app.dependency_overrides[current_active_user] = fake_non_admin_user

        res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        # Restore dependency overrides
        app.dependency_overrides.clear()

        assert res.status_code == 403
        assert (
            res.json()["detail"]
            == "Only administrators and service accounts may ingest from filesystem paths."
        )

    def test_endpoint_returns_summary(self, client, db: Session, tmp_path):
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case = _create_case(db, "test_case", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-summary-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201, res.text
        data = res.json()
        assert data["created_count"] == 1
        assert data["duplicate_count"] == 0

    def test_endpoint_returns_409_on_conflict(self, client, db: Session, tmp_path):
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=ValueError("Duplicate execution"),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 409
        assert res.json()["detail"] == "Duplicate execution"

    def test_endpoint_includes_errors_in_response(self, client, db: Session, tmp_path):
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case1 = _create_case(db, "test_case_errors", machine=machine)
        case2 = _create_case(
            db,
            "case2_errors",
            machine=machine,
            hpc_username="second-test-user",
        )

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case1.id),
                    "executionId": "exec-errors-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            ),
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case2.id),
                    "executionId": "exec-errors-2",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "def456",
                }
            ),
        ]
        mock_errors = [{"file": "sim2.json", "error": "Invalid format"}]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=2,
                duplicate_count=0,
                errors=mock_errors,
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201

        data = res.json()

        assert data["created_count"] == 2
        assert data["duplicate_count"] == 0
        assert data["errors"] == mock_errors

        assert len(data["executions"]) == 2
        assert {execution["execution_id"] for execution in data["executions"]} == {
            "exec-errors-1",
            "exec-errors-2",
        }
        assert {execution["case_name"] for execution in data["executions"]} == {
            "test_case_errors",
            "case2_errors",
        }
        assert {
            execution["execution_id"]: (
                execution["machine_name"],
                execution["hpc_username"],
            )
            for execution in data["executions"]
        } == {
            "exec-errors-1": (machine.name, case1.hpc_username),
            "exec-errors-2": (machine.name, case2.hpc_username),
        }
        assert data["executions"] == data["executions"]

    def test_endpoint_creates_audit_record(self, client, db: Session, tmp_path):
        """Test that ingestion creates an audit record in the database."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_content = b"audit-archive-content"
        archive_path = self._create_archive_file(
            tmp_path, "test.tar.gz", archive_content
        )
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case = _create_case(db, "test_case_audit", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-audit-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            client.post(f"{API_BASE}/ingestions/from-path", json=payload)
        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == str(archive_path))
            .first()
        )

        assert ingestion is not None
        assert str(ingestion.source_type) == "hpc_path"
        assert ingestion.status == "success"
        assert ingestion.created_count == 1
        assert ingestion.duplicate_count == 0
        assert ingestion.error_count == 0
        assert ingestion.archive_sha256 is None

    def test_endpoint_persists_processed_execution_ids_when_provided(
        self, client, db: Session, tmp_path
    ):
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {
            "archive_path": str(archive_path),
            "machine_name": machine.name,
            "processed_execution_ids": ["100.1-1", "101.1-1"],
        }

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[],
                created_count=0,
                duplicate_count=2,
                errors=[{"execution_dir": "x", "error": "duplicate"}],
            ),
        ):
            client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == str(archive_path))
            .first()
        )

        assert ingestion is not None
        assert ingestion.processed_execution_ids == ["100.1-1", "101.1-1"]

    def test_endpoint_returns_400_when_archive_path_missing(
        self, client, db: Session, tmp_path
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        missing_path = tmp_path / "missing.tar.gz"
        payload = {"archive_path": str(missing_path), "machine_name": machine.name}

        res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 400
        assert res.json()["detail"] == f"Archive path '{missing_path}' does not exist."

    def test_endpoint_returns_500_when_ingest_fails(
        self, client, db: Session, tmp_path
    ):
        """Test that a 500 is returned when archive processing fails."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "bad.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=RuntimeError("processing failed"),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 500
        assert "processing failed" in res.json()["detail"]

    def test_endpoint_returns_404_when_machine_not_found(self, client, tmp_path):
        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {
            "archive_path": str(archive_path),
            "machine_name": "does-not-exist-machine",
        }

        res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 404
        assert res.json()["detail"] == "Machine 'does-not-exist-machine' not found."

    @pytest.mark.parametrize("machine_alias", ["pm", "pm-cpu", "pm-gpu"])
    def test_endpoint_accepts_perlmutter_aliases(
        self, client, db: Session, tmp_path, machine_alias: str
    ):
        machine = db.query(Machine).filter(Machine.name == "perlmutter").first()
        if machine is None:
            machine = Machine(
                name="perlmutter",
                site_record=get_or_create_site(db, "NERSC"),
                architecture="AMD EPYC + NVIDIA A100",
                scheduler="slurm",
                gpu=True,
            )
            db.add(machine)
            db.commit()
            db.refresh(machine)

        archive_path = self._create_archive_file(tmp_path, "archive.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine_alias}

        case = _create_case(db, f"test_case_alias_{machine_alias}", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": f"exec-{machine_alias}",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201


class TestIngestFromUploadEndpoint:
    @staticmethod
    def _create_archive_file(
        tmp_path, name: str = "archive.tar.gz", content: bytes = b"x"
    ):
        archive_path = tmp_path / name
        archive_path.write_bytes(content)

        return archive_path

    def test_upload_valid_zip_file(self, client, db: Session):
        """Test uploading a valid .zip archive."""
        machine = db.query(Machine).first()
        assert machine is not None

        # Create a mock file
        file_content = b"PK\x03\x04"  # ZIP file magic bytes
        file = BytesIO(file_content)

        case = _create_case(db, "test_case_zip", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-zip-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("test.zip", file, "application/zip")},
            )

        assert res.status_code == 201
        data = res.json()
        assert data["created_count"] == 1
        assert data["duplicate_count"] == 0
        assert len(data["executions"]) == 1
        assert data["executions"][0]["execution_id"] == "exec-zip-1"
        assert data["executions"][0]["case_name"] == "test_case_zip"

    def test_upload_valid_tar_gz_file(self, client, db: Session):
        """Test uploading a valid .tar.gz archive."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"\x1f\x8b\x08"  # GZIP magic bytes
        file = BytesIO(file_content)

        case = _create_case(db, "test_case_targz", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-targz-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("test.tar.gz", file, "application/gzip")},
            )

        assert res.status_code == 201
        assert res.json()["executions"][0]["execution_id"] == "exec-targz-1"

    def test_upload_invalid_file_extension(self, client, db: Session):
        """Test that invalid file extensions are rejected."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"some content"
        file = BytesIO(file_content)

        res = client.post(
            f"{API_BASE}/ingestions/from-upload",
            data={"machine_name": machine.name},
            files={"file": ("test.txt", file, "text/plain")},
        )

        assert res.status_code == 400
        assert "File must be a .zip, .tar.gz, or .tgz archive" in res.json()["detail"]

    def test_upload_returns_404_when_machine_not_found(self, client):
        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)

        res = client.post(
            f"{API_BASE}/ingestions/from-upload",
            data={"machine_name": "does-not-exist-machine"},
            files={"file": ("test.zip", file, "application/zip")},
        )

        assert res.status_code == 404
        assert res.json()["detail"] == "Machine 'does-not-exist-machine' not found."

    def test_upload_creates_audit_record_with_sha256(self, client, db: Session):
        """Test that upload creates audit record with SHA256 hash."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04test content"
        file = BytesIO(file_content)

        case = _create_case(db, "test_case_sha256", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-sha256-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("test_upload.zip", file, "application/zip")},
            )

        assert res.status_code == 201

        # Verify audit record with SHA256
        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == "test_upload.zip")
            .first()
        )

        assert ingestion is not None
        assert str(ingestion.source_type) == "browser_upload"
        assert ingestion.status == "success"
        assert ingestion.archive_sha256 is not None
        assert len(ingestion.archive_sha256) == 64  # SHA256 hex length

    def test_upload_rejects_partial_ingestion_results(self, client, db: Session):
        """Upload endpoint should fail instead of persisting partial ingestion results."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)

        case = _create_case(db, "test_case_partial", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-partial-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]
        mock_errors = [{"file": "sim2.json", "error": "Invalid format"}]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=mock_errors,
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("test_partial.zip", file, "application/zip")},
            )

        assert res.status_code == 400
        assert res.json()["detail"] == {
            "message": "Archive validation failed.",
            "errors": mock_errors,
        }

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == "test_partial.zip")
            .first()
        )
        assert ingestion is None

    def test_upload_rejects_failed_ingestion_results(self, client, db: Session):
        """Upload endpoint should fail instead of persisting failed ingestion results."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)

        mock_errors = [
            {"file": "sim1.json", "error": "Invalid format"},
            {"file": "sim2.json", "error": "Missing required field"},
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[], created_count=0, duplicate_count=0, errors=mock_errors
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("test_failed.zip", file, "application/zip")},
            )

        assert res.status_code == 400
        assert res.json()["detail"] == {
            "message": "Archive validation failed.",
            "errors": mock_errors,
        }

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == "test_failed.zip")
            .first()
        )
        assert ingestion is None

    def test_upload_without_filename(self, client, db: Session):
        """Test that upload without filename is rejected."""
        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)

        # Create a mock UploadFile with no filename
        mock_file = MagicMock()
        mock_file.filename = None
        mock_file.file = file

        res = client.post(
            f"{API_BASE}/ingestions/from-upload",
            data={"machine_name": machine.name},
            files={"file": ("", file, "application/zip")},
        )

        # Should either reject or handle gracefully
        assert res.status_code in [400, 422]

    @pytest.mark.parametrize("include_run_script", [False, True])
    def test_upload_persists_remote_hpc_path_artifacts_as_metadata(
        self, client, db: Session, include_run_script
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        file = BytesIO(b"PK\x03\x04")
        execution_id = "1083010.260305-120010"
        run_script_path = "/lcrc/group/e3sm/case_scripts/run_script_provenance/run.v3.LR.historical_0121.sh.20250306-102912"
        parsed_executions = [
            ParsedExecution(
                case_hash="test-case-hash",
                execution_dir="/tmp/uploaded/archive/case/1083010.260305-120010",
                execution_id=execution_id,
                case_name="v3.LR.historical_0121",
                case_group=None,
                machine=machine.name,
                hpc_username="ac.golaz",
                compset_long_name="FHIST",
                compset_alias="test_alias",
                grid_alias="grid1",
                grid_long_name="0.9x1.25",
                campaign="v3.LR.historical",
                experiment_type="historical",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                simulation_end_date=None,
                run_start_date=None,
                run_end_date=None,
                compiler="gnu",
                git_repository_source="https://github.com/E3SM-Project/E3SM.git",
                git_branch="main",
                git_tag="v3",
                git_commit_hash="abc123",
                status="completed",
                output_path="/lcrc/group/e3sm/run",
                archive_path="/lcrc/group/e3sm/archive",
                case_root="/lcrc/group/e3sm/case_scripts",
                run_script_path=run_script_path if include_run_script else None,
                postprocessing_script="/global/homes/a/ac.golaz/post.sh --flag value",
            )
        ]

        with patch(
            "app.features.ingestion.ingest.main_parser",
            return_value=(parsed_executions, 0),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("remote-paths.zip", file, "application/zip")},
            )

        assert res.status_code == 201
        execution = (
            db.query(Execution).filter(Execution.execution_id == execution_id).first()
        )
        assert execution is not None
        by_kind = {artifact.kind: artifact.uri for artifact in execution.artifacts}
        assert by_kind[ArtifactKind.OUTPUT] == "/lcrc/group/e3sm/run"
        assert by_kind[ArtifactKind.ARCHIVE] == "/lcrc/group/e3sm/archive"
        if include_run_script:
            assert by_kind[ArtifactKind.RUN_SCRIPT] == run_script_path
        else:
            assert ArtifactKind.RUN_SCRIPT not in by_kind
        assert (
            by_kind[ArtifactKind.POSTPROCESS_SCRIPT]
            == "/global/homes/a/ac.golaz/post.sh"
        )

    def test_path_endpoint_handles_lookup_error(self, client, db: Session, tmp_path):
        """Test that LookupError is handled with 400 response."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "lookup_error.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=LookupError("Machine not found"),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 400
        assert res.json()["detail"] == "Machine not found"

    def test_path_endpoint_persists_remote_hpc_path_artifacts_as_metadata(
        self, client, db: Session, tmp_path
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "remote-paths.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}
        execution_id = "1083011.260305-120011"
        parsed_executions = [
            ParsedExecution(
                case_hash="test-case-hash",
                execution_dir=str(tmp_path / "archive" / "case" / execution_id),
                execution_id=execution_id,
                case_name="v3.LR.historical_0121",
                case_group=None,
                machine=machine.name,
                hpc_username="ac.golaz",
                compset_long_name="FHIST",
                compset_alias="test_alias",
                grid_alias="grid1",
                grid_long_name="0.9x1.25",
                campaign="v3.LR.historical",
                experiment_type="historical",
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                simulation_end_date=None,
                run_start_date=None,
                run_end_date=None,
                compiler="gnu",
                git_repository_source="https://github.com/E3SM-Project/E3SM.git",
                git_branch="main",
                git_tag="v3",
                git_commit_hash="abc123",
                status="completed",
                output_path="/pscratch/sd/a/ac.golaz/run",
                archive_path="/pscratch/sd/a/ac.golaz/archive",
                case_root="/pscratch/sd/a/ac.golaz/case_scripts",
                run_script_path="/pscratch/sd/a/ac.golaz/case_scripts/run_script_provenance/run.v3.LR.historical_0121.sh.20250306-102912",
                postprocessing_script="/pscratch/sd/a/ac.golaz/post.sh --flag value",
            )
        ]

        with patch(
            "app.features.ingestion.ingest.main_parser",
            return_value=(parsed_executions, 0),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201
        execution = (
            db.query(Execution).filter(Execution.execution_id == execution_id).first()
        )
        assert execution is not None
        by_kind = {artifact.kind: artifact.uri for artifact in execution.artifacts}
        assert by_kind[ArtifactKind.OUTPUT] == "/pscratch/sd/a/ac.golaz/run"
        assert by_kind[ArtifactKind.ARCHIVE] == "/pscratch/sd/a/ac.golaz/archive"
        assert (
            by_kind[ArtifactKind.RUN_SCRIPT]
            == "/pscratch/sd/a/ac.golaz/case_scripts/run_script_provenance/run.v3.LR.historical_0121.sh.20250306-102912"
        )
        assert (
            by_kind[ArtifactKind.POSTPROCESS_SCRIPT]
            == "/pscratch/sd/a/ac.golaz/post.sh"
        )

    def test_path_endpoint_handles_generic_exception(
        self, client, db: Session, tmp_path
    ):
        """Test that generic exceptions are handled with 500 response."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "exception.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=RuntimeError("Unexpected error"),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 500
        assert res.json()["detail"] == "Unexpected error"

    def test_path_endpoint_failed_status_no_executions_with_errors(
        self, client, db: Session, tmp_path
    ):
        """Test that failed status is set when no executions are created but errors exist."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "failed_status.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        mock_errors = [
            {
                "execution_dir": "/path/to/exec1",
                "error_type": "ValidationError",
                "field": "compset_long_name",
                "code": "string_type",
                "error": "Input should be a valid string",
            },
            {"file": "sim2.json", "error": "Missing field"},
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[], created_count=0, duplicate_count=0, errors=mock_errors
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 400

        # Verify failed status in audit record
        assert res.json() == {
            "created_count": 0,
            "duplicate_count": 0,
            "executions": [],
            "errors": mock_errors,
        }

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == str(archive_path))
            .first()
        )

        assert ingestion is not None
        assert ingestion.status == "failed"
        assert ingestion.created_count == 0
        assert ingestion.error_count == 2

    def test_path_endpoint_does_not_persist_empty_case_on_ingest_error(
        self, client, db: Session, tmp_path
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "orphan_case.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        parsed_execution = ParsedExecution(
            case_hash="test-case-hash",
            execution_dir="/path/to/1081175.251218-200942",
            execution_id="1081175.251218-200942",
            case_name="orphan_case_endpoint",
            case_group=None,
            machine=machine.name,
            hpc_username="test-user",
            compset_long_name="FHIST",
            compset_alias="test_alias",
            grid_alias="grid",
            grid_long_name="0.9x1.25",
            campaign=None,
            experiment_type=None,
            initialization_type="test",
            simulation_start_date=None,
            simulation_end_date=None,
            run_start_date=None,
            run_end_date=None,
            compiler=None,
            git_repository_source=None,
            git_branch=None,
            git_tag=None,
            git_commit_hash=None,
            status=None,
        )

        with patch(
            "app.features.ingestion.ingest.main_parser",
            return_value=([parsed_execution], 0),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 400
        assert res.json()["created_count"] == 0
        assert len(res.json()["errors"]) == 1
        error = res.json()["errors"][0]
        assert error["execution_dir"] == parsed_execution.execution_dir
        assert error["error_type"] == "ValidationError"
        assert error["field"] == "simulation_start_date"
        assert error["code"] == "value_error"
        assert "Model date must use YYYY-MM-DD" in error["error"]

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == str(archive_path))
            .first()
        )
        assert ingestion is not None
        assert ingestion.status == "failed"
        assert (
            db.query(Case).filter(Case.name == "orphan_case_endpoint").first() is None
        )

    def test_save_uploaded_file_rejects_large_files(self, tmp_path: Path):
        file_content = b"x" * 11
        upload_file = UploadFile(file=BytesIO(file_content), filename="large_file.zip")

        with (
            patch(
                "app.features.ingestion.api.archive.MAX_UPLOAD_SIZE_BYTES",
                10,
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            _save_uploaded_file_and_hash(upload_file, tmp_path / "large_file.zip")

        assert exc_info.value.status_code == 413
        assert exc_info.value.detail == "File too large"

    def test_upload_returns_structured_validation_errors(self, client, db: Session):
        machine = db.query(Machine).first()
        assert machine is not None

        file = BytesIO(b"PK\x03\x04")
        validation_errors = [
            {
                "code": "missing_required_file",
                "execution_dir": "/tmp/archive/1.0-0",
                "file_spec": "env_case.xml..*.gz",
                "location": "casedocs/",
                "message": "Missing required 'env_case.xml..*.gz' in casedocs/ for '/tmp/archive/1.0-0'.",
            }
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=ArchiveValidationError(validation_errors),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": ("invalid.zip", file, "application/zip")},
            )

        assert res.status_code == 400
        assert res.json()["detail"] == {
            "message": "Archive validation failed.",
            "errors": validation_errors,
        }

    def test_upload_handles_lookup_error(self, client, db: Session):
        """Test that LookupError in upload is handled with 400 response."""

        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)
        unique_filename = f"lookup_error_{uuid.uuid4().hex[:8]}.zip"

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=LookupError("Machine not found in upload"),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": (unique_filename, file, "application/zip")},
            )

        assert res.status_code == 400
        assert res.json()["detail"] == "Machine not found in upload"

    def test_upload_handles_generic_exception(self, client, db: Session):
        """Test that generic exceptions in upload are handled with 500 response."""

        machine = db.query(Machine).first()
        assert machine is not None

        file_content = b"PK\x03\x04"
        file = BytesIO(file_content)
        unique_filename = f"generic_error_{uuid.uuid4().hex[:8]}.zip"

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=RuntimeError("Unexpected upload error"),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-upload",
                data={"machine_name": machine.name},
                files={"file": (unique_filename, file, "application/zip")},
            )

        assert res.status_code == 500
        assert res.json()["detail"] == "Unexpected upload error"

    def test_persist_executions_with_artifacts(self, client, db: Session, tmp_path):
        """Test that executions with artifacts are persisted correctly."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(
            tmp_path, "archive_with_artifacts.tar.gz"
        )
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case = _create_case(db, "test_case_artifacts", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-artifacts-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                    "artifacts": [
                        {
                            "kind": "output",
                            "uri": "https://example.com/output.tar.gz",
                            "description": "Model output",
                        }
                    ],
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201

        execution = db.query(Execution).filter(Execution.case_id == case.id).first()

        assert execution is not None
        assert len(execution.artifacts) == 1
        assert execution.artifacts[0].kind == "output"
        assert execution.artifacts[0].uri == "https://example.com/output.tar.gz"

    def test_persist_executions_with_links(self, client, db: Session, tmp_path):
        """Test that executions with external links are persisted correctly."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(tmp_path, "archive_with_links.tar.gz")
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case = _create_case(db, "test_case_links", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-links-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                    "links": [
                        {
                            "kind": "diagnostic",
                            "url": "https://example.com/diagnostics",
                            "label": "Diagnostics Dashboard",
                        }
                    ],
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201

        execution = db.query(Execution).filter(Execution.case_id == case.id).first()

        assert execution is not None
        assert len(execution.links) == 1
        assert execution.links[0].kind == "diagnostic"
        assert execution.links[0].url == "https://example.com/diagnostics"

    def test_upload_with_none_filename_in_validation(self, client):
        """Test that upload with file.filename = None is rejected by validation."""

        file_content = b"PK\x03\x04"
        file_obj = BytesIO(file_content)

        # Create a real UploadFile with filename = None
        upload_file = UploadFile(file=file_obj, filename=None)

        with pytest.raises(HTTPException) as exc_info:
            _validate_upload_file(upload_file)

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Filename is required"

    @pytest.mark.parametrize(
        "source",
        [
            "ssh://git@github.com/E3SM-Project/E3SM.git",
            "/global/homes/user/E3SM",
            "git@private.example:owner/repo.git",
        ],
    )
    def test_persist_executions_with_git_repository_source(
        self, client, db: Session, tmp_path, source
    ):
        """Repository sources survive API persistence without URL normalization."""
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(
            tmp_path, "archive_with_git_url.tar.gz"
        )
        payload = {"archive_path": str(archive_path), "machine_name": machine.name}

        case = _create_case(db, "test_case_git_url", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-git-url-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                    "gitRepositorySource": source,
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201

        execution = db.query(Execution).filter(Execution.case_id == case.id).first()

        assert execution is not None
        db.refresh(execution)
        assert execution.git_repository_source == source

    def test_persist_executions_with_hpc_username(self, client, db: Session, tmp_path):
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(
            tmp_path, "archive_with_hpc_username.tar.gz"
        )
        payload = {
            "archive_path": str(archive_path),
            "machine_name": machine.name,
            "hpc_username": "nersc-user",
        }

        case = _create_case(
            db,
            "test_case_hpc_username",
            machine=machine,
            hpc_username="nersc-user",
        )

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-hpc-username-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                    "gitTag": "v1.0",
                    "gitCommitHash": "abc123",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201

        execution = db.query(Execution).filter(Execution.case_id == case.id).first()

        assert execution is not None
        persisted_case = db.query(Case).filter(Case.id == execution.case_id).first()
        assert persisted_case is not None
        assert persisted_case.hpc_username == "nersc-user"

    def test_path_ingestion_uses_request_hpc_username_when_metadata_missing(
        self, client, db: Session, tmp_path
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        archive_path = self._create_archive_file(
            tmp_path, "archive_with_request_hpc_username.tar.gz"
        )
        payload = {
            "archive_path": str(archive_path),
            "machine_name": machine.name,
            "hpc_username": "fallback-user",
        }
        execution_id = "1083012.260305-120012"
        parsed_executions = [
            ParsedExecution(
                case_hash="test-case-hash",
                execution_dir=str(tmp_path / "archive" / execution_id),
                execution_id=execution_id,
                case_name="request_fallback_case",
                case_group=None,
                machine=machine.name,
                hpc_username=None,
                compset_long_name="FHIST",
                compset_alias="test_alias",
                grid_alias="grid1",
                grid_long_name="0.9x1.25",
                campaign=None,
                experiment_type=None,
                initialization_type="branch",
                simulation_start_date="2020-01-01",
                simulation_end_date=None,
                run_start_date=None,
                run_end_date=None,
                compiler="gnu",
                git_repository_source=None,
                git_branch=None,
                git_tag=None,
                git_commit_hash=None,
                status="completed",
            )
        ]

        with patch(
            "app.features.ingestion.ingest.main_parser",
            return_value=(parsed_executions, 0),
        ):
            res = client.post(f"{API_BASE}/ingestions/from-path", json=payload)

        assert res.status_code == 201
        assert res.json()["executions"][0]["case_name"] == "request_fallback_case"

        execution = (
            db.query(Execution).filter(Execution.execution_id == execution_id).first()
        )
        assert execution is not None

        case = db.query(Case).filter(Case.id == execution.case_id).first()
        assert case is not None
        assert case.hpc_username == "fallback-user"


class TestIngestFromHpcUploadEndpoint:
    def test_endpoint_returns_403_for_non_admin_user(self, client, db: Session):
        machine = db.query(Machine).first()
        assert machine is not None

        app.dependency_overrides[current_active_user] = fake_non_admin_user

        res = client.post(
            f"{API_BASE}/ingestions/from-hpc-upload",
            data={
                "machine_name": machine.name,
                "case_path": "/archive/case_a",
                "processed_execution_ids": "100.1-1",
            },
            files={"file": ("case_a.tar.gz", BytesIO(b"fake"), "application/gzip")},
        )

        assert res.status_code == 403
        assert (
            res.json()["detail"]
            == "Only administrators and service accounts may upload automated HPC archives."
        )

    def test_endpoint_persists_hpc_upload_with_case_path_sha_and_processed_execution_ids(
        self, client, db: Session
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_hpc_upload", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(case.id),
                    "executionId": "exec-hpc-upload-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                }
            )
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=1,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/case_a",
                    "processed_execution_ids": ["101.1-1", "100.1-1"],
                },
                files={
                    "file": (
                        "case_a.tar.gz",
                        BytesIO(b"case-a-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 201
        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == "/archive/case_a")
            .first()
        )

        assert ingestion is not None
        assert ingestion.source_type == IngestionSourceType.HPC_UPLOAD
        assert ingestion.archive_sha256 is not None
        assert len(ingestion.archive_sha256) == 64
        assert ingestion.processed_execution_ids == ["100.1-1", "101.1-1"]

    @pytest.mark.parametrize("username", ["test-user", " test-user "])
    def test_endpoint_classifies_hpc_upload_case_when_requested(
        self, client, db: Session, username
    ):
        machine = db.query(Machine).filter(Machine.name == "chrysalis").one()
        assert machine is not None
        case = _create_case(db, "v3.LR.piControl", machine=machine)

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[],
                created_count=0,
                duplicate_count=1,
                errors=[],
                case_identities={(case.name, machine.id, case.hpc_username)},
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/v3.LR.piControl",
                    "hpc_username": username,
                    "processed_execution_ids": ["100.1-1"],
                    "simulation_type": "production",
                },
                files={
                    "file": (
                        "case.tar.gz",
                        BytesIO(b"case-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 201
        db.refresh(case)
        assert case.simulation_type == "production"

    def test_endpoint_skips_classification_without_hpc_username(
        self, client, db: Session
    ):
        machine = db.query(Machine).filter(Machine.name == "chrysalis").one()
        case = _create_case(db, "v3.LR.piControl", machine=machine)

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[], created_count=0, duplicate_count=1, errors=[]
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/v3.LR.piControl",
                    "processed_execution_ids": ["100.1-1"],
                    "simulation_type": "production",
                },
                files={
                    "file": (
                        "case.tar.gz",
                        BytesIO(b"case-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 201
        db.refresh(case)
        assert case.simulation_type is None

    def test_endpoint_classification_preserves_other_user_and_existing_type(
        self, client, db: Session
    ):
        machine = db.query(Machine).filter(Machine.name == "chrysalis").one()
        target = _create_case(
            db, "v3.LR.piControl", machine=machine, hpc_username="target-user"
        )
        other_user = _create_case(
            db,
            "v3.LR.piControl",
            machine=machine,
            hpc_username="other-user",
        )
        other_user.simulation_type = "development"
        target.simulation_type = "development"
        db.flush()

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[],
                created_count=0,
                duplicate_count=1,
                errors=[],
                case_identities={(target.name, machine.id, target.hpc_username)},
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/v3.LR.piControl",
                    "hpc_username": "target-user",
                    "processed_execution_ids": ["100.1-1"],
                    "simulation_type": "production",
                },
                files={
                    "file": (
                        "case.tar.gz",
                        BytesIO(b"case-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 201
        db.refresh(target)
        db.refresh(other_user)
        assert target.simulation_type == "development"
        assert other_user.simulation_type == "development"

    def test_endpoint_rejects_classification_outside_v3_allowlist(
        self, client, db: Session
    ):
        machine = db.query(Machine).filter(Machine.name == "chrysalis").one()
        assert machine is not None

        res = client.post(
            f"{API_BASE}/ingestions/from-hpc-upload",
            data={
                "machine_name": machine.name,
                "case_path": "/archive/not-a-v3-case",
                "processed_execution_ids": ["100.1-1"],
                "simulation_type": "production",
            },
            files={
                "file": ("case.tar.gz", BytesIO(b"case-archive"), "application/gzip")
            },
        )

        assert res.status_code == 400
        assert res.json()["detail"] == (
            "simulation_type is reserved for the Chrysalis E3SM v3 production "
            "allowlist."
        )

    @pytest.mark.parametrize(
        ("machine_name", "case_path", "simulation_type"),
        [
            ("chrysalis", "/archive/v3.LR.piControl", "development"),
            ("perlmutter", "/archive/v3.LR.piControl", "production"),
        ],
    )
    def test_endpoint_rejects_non_v3_production_classification(
        self,
        client,
        db: Session,
        machine_name: str,
        case_path: str,
        simulation_type: str,
    ):
        machine = db.query(Machine).filter(Machine.name == machine_name).one()

        res = client.post(
            f"{API_BASE}/ingestions/from-hpc-upload",
            data={
                "machine_name": machine.name,
                "case_path": case_path,
                "processed_execution_ids": ["100.1-1"],
                "simulation_type": simulation_type,
            },
            files={
                "file": ("case.tar.gz", BytesIO(b"case-archive"), "application/gzip")
            },
        )

        assert res.status_code == 400

    def test_endpoint_allows_partial_and_duplicate_only_results_for_stateful_dedupe(
        self, client, db: Session
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=[],
                created_count=0,
                duplicate_count=1,
                errors=[{"execution_dir": "x", "error": "duplicate"}],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/case_duplicate",
                    "processed_execution_ids": ["200.1-1"],
                },
                files={
                    "file": (
                        "case_duplicate.tar.gz",
                        BytesIO(b"case-duplicate-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 201
        assert res.json()["duplicate_count"] == 1
        assert res.json()["errors"] == [{"execution_dir": "x", "error": "duplicate"}]

        ingestion = (
            db.query(Ingestion)
            .filter(Ingestion.source_reference == "/archive/case_duplicate")
            .first()
        )
        assert ingestion is not None
        assert ingestion.source_type == IngestionSourceType.HPC_UPLOAD
        assert ingestion.processed_execution_ids == ["200.1-1"]

    def test_endpoint_rejects_multi_case_uploads(self, client, db: Session):
        machine = db.query(Machine).first()
        assert machine is not None

        first_case = _create_case(db, "multi_case_first", machine=machine)
        second_case = _create_case(db, "multi_case_second", machine=machine)

        mock_executions = [
            ExecutionCreate.model_validate(
                {
                    "caseId": str(first_case.id),
                    "executionId": "multi-1",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                }
            ),
            ExecutionCreate.model_validate(
                {
                    "caseId": str(second_case.id),
                    "executionId": "multi-2",
                    "caseHash": "test-case-hash",
                    "compsetLongName": "AQUAPLANET",
                    "compsetAlias": "QPC4",
                    "gridAlias": "f19_f19",
                    "gridLongName": "1.9x2.5",
                    "initializationType": "startup",
                    "status": "created",
                    "simulationStartDate": "2023-01-01T00:00:00Z",
                }
            ),
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=IngestArchiveResult(
                executions=mock_executions,
                created_count=2,
                duplicate_count=0,
                errors=[],
            ),
        ):
            res = client.post(
                f"{API_BASE}/ingestions/from-hpc-upload",
                data={
                    "machine_name": machine.name,
                    "case_path": "/archive/case_multi",
                    "processed_execution_ids": ["300.1-1"],
                },
                files={
                    "file": (
                        "case_multi.tar.gz",
                        BytesIO(b"case-multi-archive"),
                        "application/gzip",
                    )
                },
            )

        assert res.status_code == 400
        assert "must contain exactly one case" in res.json()["detail"]


class TestIngestionApiCoverage:
    def test_run_ingest_archive_handles_validation_error(self, db: Session):
        """Covers ValidationError branch in _run_ingest_archive."""

        class _InvalidSchema(BaseModel):
            value: int

        with pytest.raises(ValidationError) as validation_exc:
            _InvalidSchema.model_validate({"value": "not-an-int"})

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=validation_exc.value,
        ):
            with pytest.raises(HTTPException) as exc_info:
                _run_ingest_archive("/tmp/archive.tar.gz", "/tmp", db)

        assert exc_info.value.status_code == 400

    @pytest.mark.parametrize("selected_ids", [None, ["100.1-1"]])
    def test_run_ingest_archive_forwards_strict_validation_and_hpc_username(
        self, db: Session, selected_ids
    ):
        expected_result = IngestArchiveResult(
            executions=[],
            created_count=0,
            duplicate_count=0,
            errors=[],
        )

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            return_value=expected_result,
        ) as mock_ingest_archive:
            result = _run_ingest_archive(
                "/tmp/archive.tar.gz",
                "/tmp",
                db,
                strict_validation=True,
                hpc_username="request-user",
                selected_execution_ids=selected_ids,
            )

        assert result == expected_result
        mock_ingest_archive.assert_called_once_with(
            archive_path="/tmp/archive.tar.gz",
            output_dir="/tmp",
            db=db,
            strict_validation=True,
            hpc_username="request-user",
            production_case_identity=None,
            selected_execution_ids=selected_ids,
        )

    def test_run_ingest_archive_handles_archive_validation_error(self, db: Session):
        validation_errors = [
            {
                "code": "missing_required_file",
                "execution_dir": "/tmp/archive/1.0-0",
                "file_spec": "CaseStatus..*.gz",
                "location": "archive root",
                "message": "Missing required 'CaseStatus..*.gz' in archive root for '/tmp/archive/1.0-0'.",
            }
        ]

        with patch(
            "app.features.ingestion.api.archive.ingest_archive",
            side_effect=ArchiveValidationError(validation_errors),
        ):
            with pytest.raises(HTTPException) as exc_info:
                _run_ingest_archive("/tmp/archive.tar.gz", "/tmp", db)

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == {
            "message": "Archive validation failed.",
            "errors": validation_errors,
        }

    def test_ingest_from_upload_defensive_filename_none_branch(
        self, db: Session, normal_user_sync: dict
    ):
        """Covers defensive filename None branch in ingest_from_upload."""
        machine = db.query(Machine).first()
        assert machine is not None

        user = User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
        )
        upload_file = UploadFile(file=BytesIO(b"archive-bytes"), filename=None)

        with patch(
            "app.features.ingestion.api.archive._validate_upload_file",
            return_value=None,
        ):
            with pytest.raises(HTTPException) as exc_info:
                ingest_from_upload(
                    file=upload_file,
                    machine_name=machine.name,
                    db=db,
                    user=user,
                )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Filename is required"

    def test_ingest_from_upload_ignores_file_close_errors(
        self, db: Session, normal_user_sync: dict
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        user = User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
        )
        raw_file = MagicMock()
        raw_file.close.side_effect = RuntimeError("close failed")
        upload_file = UploadFile(file=raw_file, filename="archive.zip")
        response = MagicMock()

        with (
            patch(
                "app.features.ingestion.api.archive._validate_upload_file",
                return_value=None,
            ),
            patch(
                "app.features.ingestion.api.archive._save_uploaded_file_and_hash",
                return_value="deadbeef",
            ),
            patch(
                "app.features.ingestion.api.archive._run_ingest_archive",
                return_value=IngestArchiveResult(
                    executions=[],
                    created_count=0,
                    duplicate_count=0,
                    errors=[],
                ),
            ),
            patch(
                "app.features.ingestion.api.archive.process_ingestion",
                return_value=response,
            ),
        ):
            result = ingest_from_upload(
                file=upload_file,
                machine_name=machine.name,
                db=db,
                user=user,
            )

        assert result is response
        raw_file.close.assert_called_once_with()

    def test_build_hpc_upload_payload_translates_validation_errors(self):
        with pytest.raises(HTTPException) as exc_info:
            _build_hpc_upload_payload(
                machine_name="perlmutter",
                case_path="   ",
                hpc_username=None,
                processed_execution_ids=None,
            )

        assert exc_info.value.status_code == 422
        assert {error["loc"][-1] for error in exc_info.value.detail} == {
            "case_path",
            "processed_execution_ids",
        }

    def test_ingest_from_hpc_upload_defensive_filename_none_branch(
        self, db: Session, normal_user_sync: dict
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        user = User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.ADMIN,
        )
        upload_file = UploadFile(file=BytesIO(b"archive-bytes"), filename=None)

        with patch(
            "app.features.ingestion.api.archive._validate_upload_file",
            return_value=None,
        ):
            with pytest.raises(HTTPException) as exc_info:
                ingest_from_hpc_upload(
                    file=upload_file,
                    machine_name=machine.name,
                    case_path="/archive/case_a",
                    hpc_username=None,
                    processed_execution_ids=["100.1-1"],
                    db=db,
                    user=user,
                )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Filename is required"

    def test_ingest_from_hpc_upload_ignores_file_close_errors(
        self, db: Session, normal_user_sync: dict
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        user = User(
            id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            is_active=True,
            is_verified=True,
            role=UserRole.SERVICE_ACCOUNT,
        )
        raw_file = MagicMock()
        raw_file.close.side_effect = RuntimeError("close failed")
        upload_file = UploadFile(file=raw_file, filename="archive.tar.gz")
        response = MagicMock()

        with (
            patch(
                "app.features.ingestion.api.archive._validate_upload_file",
                return_value=None,
            ),
            patch(
                "app.features.ingestion.api.archive._save_uploaded_file_and_hash",
                return_value="deadbeef",
            ),
            patch(
                "app.features.ingestion.api.archive._run_ingest_archive",
                return_value=IngestArchiveResult(
                    executions=[],
                    created_count=0,
                    duplicate_count=0,
                    errors=[],
                ),
            ),
            patch(
                "app.features.ingestion.api.archive.process_ingestion",
                return_value=response,
            ),
        ):
            result = ingest_from_hpc_upload(
                file=upload_file,
                machine_name=machine.name,
                case_path="/archive/case_a",
                hpc_username=None,
                processed_execution_ids=["100.1-1"],
                db=db,
                user=user,
            )

        assert result is response
        raw_file.close.assert_called_once_with()

    def test_validate_archive_path_not_file_or_dir(self, tmp_path):
        """Covers the branch where path exists but is neither file nor dir."""
        archive_path = tmp_path / "special"
        archive_path.touch()

        with (
            patch.object(Path, "is_file", return_value=False),
            patch.object(Path, "is_dir", return_value=False),
        ):
            with pytest.raises(HTTPException) as exc_info:
                _validate_archive_path(archive_path)

        assert exc_info.value.status_code == 400
        assert "must be a file or directory" in exc_info.value.detail

    @staticmethod
    def _allow_only_root(tmp_path, monkeypatch) -> Path:
        root = tmp_path / "root"
        (root / "case").mkdir(parents=True)
        (tmp_path / "outside" / "case").mkdir(parents=True)
        (root / "link").symlink_to(tmp_path / "outside")
        monkeypatch.setattr(settings, "ingestion_allowed_path_roots", [str(root)])

        return root

    def test_validate_archive_path_accepts_path_under_allowed_root(
        self, tmp_path, monkeypatch
    ):
        root = self._allow_only_root(tmp_path, monkeypatch)

        _validate_archive_path(root / "case")

    @pytest.mark.parametrize(
        "relative_path",
        [
            "outside/case",
            "root/../outside/case",
            "root_evil/case",
            "root/link/case",
            "root/bad\x00name",
        ],
        ids=["outside", "dotdot-escape", "sibling-prefix", "symlink-escape", "null"],
    )
    def test_validate_archive_path_rejects_path_outside_allowed_roots(
        self, tmp_path, monkeypatch, relative_path
    ):
        self._allow_only_root(tmp_path, monkeypatch)

        with pytest.raises(HTTPException) as exc_info:
            _validate_archive_path(tmp_path / relative_path)

        assert exc_info.value.status_code == 400
        assert "outside the allowed ingestion roots" in exc_info.value.detail
