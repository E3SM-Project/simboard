from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.version import API_BASE
from app.core.config import settings
from app.features.catalog.api.executions import update_execution
from app.features.catalog.enums import (
    ExecutionStatus,
    ExternalLinkKind,
)
from app.features.catalog.models import (
    Artifact,
    Case,
    Execution,
    ExternalLink,
    MetadataChange,
)
from app.features.catalog.schemas import (
    ExecutionOut,
    ExecutionUpdate,
)
from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.models import Ingestion
from app.features.machine.models import Machine
from app.features.user.manager import current_active_user
from app.features.user.models import User, UserRole
from app.main import app
from tests.features.catalog.api_test_utils import (
    _capture_select_statements,
    _create_case,
    _create_execution_record,
    _create_ingestion,
    _create_matching_execution,
    _override_current_user,
)
from tests.features.catalog.api_test_utils import (
    override_auth_dependency as override_auth_dependency,
)
from tests.features.site.utils import get_or_create_site


@pytest.mark.parametrize("start", ["0000-01-01", "0000-01-02"])
def test_year_zero_dates_survive_create_storage_and_catalog_reads(
    client, db: Session, start: str
):
    case = _create_case(db, "year-zero")
    db.commit()
    response = client.post(
        f"{API_BASE}/executions",
        json={
            "caseId": str(case.id),
            "executionId": "year-zero-execution",
            "compsetLongName": "AQUAPLANET",
            "compsetAlias": "QPC4",
            "gridAlias": "f19_f19",
            "gridLongName": "1.9x2.5",
            "initializationType": "startup",
            "status": "created",
            "simulationStartDate": start,
            "simulationEndDate": "0000-12-31",
        },
    )
    assert response.status_code == 201, response.text
    record = response.json()
    execution = db.get(Execution, record["id"])
    db.refresh(execution)
    assert execution.simulation_start_date == start
    assert execution.simulation_end_date == "0000-12-31"

    for path in (f"executions/{execution.id}", f"cases/{case.id}"):
        response = client.get(f"{API_BASE}/{path}")
        assert response.status_code == 200, response.text
        record = response.json()
        if path.startswith("cases/"):
            record = record["executions"][0]
        assert record["simulationStartDate"] == start
        assert record["simulationEndDate"] == "0000-12-31"


def test_component_long_name_and_null_alias_round_trip(client, db):
    case = _create_case(db, "component-round-trip")
    db.commit()
    long_name = "1850_EAM%" + "MODIFIER" * 20 + "_ELM_MPASSI_MPASO"
    response = client.post(
        f"{API_BASE}/executions",
        json={
            "caseId": str(case.id),
            "executionId": "component-round-trip",
            "compsetLongName": long_name,
            "gridAlias": "ne30",
            "gridLongName": "ne30",
            "initializationType": "startup",
            "status": "created",
            "simulationStartDate": "1850-01-01",
        },
    )
    assert response.status_code == 201, response.text
    execution = db.get(Execution, response.json()["id"])
    db.refresh(execution)
    assert execution.compset_long_name == long_name
    assert execution.compset_alias is None

    # Historical empty values must remain readable until provenance repair.
    for value in (long_name, ""):
        execution.compset_long_name = value
        db.commit()
        response = client.get(f"{API_BASE}/executions/{execution.id}")
        assert response.status_code == 200, response.text
        record = response.json()
        assert record["compsetLongName"] == value
        assert record["compsetAlias"] is None
        assert "compset" not in record
        exported = ExecutionOut.model_validate(record).model_dump_json(by_alias=True)
        assert ExecutionOut.model_validate_json(exported).compset_alias is None
        assert ExecutionOut.model_validate_json(exported).compset_long_name == value
        response = client.get(
            f"{API_BASE}/executions", params={"case_id": str(case.id)}
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["compsetLongName"] == value


def test_openapi_exposes_only_canonical_execution_contract(client) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    components = schema["components"]["schemas"]
    expected_components = {
        "ExecutionCreate",
        "ExecutionFilterOptionsOut",
        "ExecutionListItemOut",
        "ExecutionOut",
        "ExecutionPageOut",
        "ExecutionStatus",
        "ExecutionSummaryCapabilitiesOut",
        "ExecutionSummaryOut",
        "ExecutionSummaryResponse",
        "ExecutionUpdate",
    }

    assert expected_components <= components.keys()
    assert f"{API_BASE}/executions" in schema["paths"]
    assert f"{API_BASE}/executions/{{execution_id}}" in schema["paths"]
    assert f"{API_BASE}/simulations" not in schema["paths"]
    assert f"{API_BASE}/simulations/{{sim_id}}" not in schema["paths"]
    assert {
        "SimulationCreate",
        "SimulationFilterOptionsOut",
        "SimulationListItemOut",
        "SimulationOut",
        "SimulationPageOut",
        "SimulationStatus",
        "SimulationSummaryCapabilitiesOut",
        "SimulationSummaryOut",
        "SimulationSummaryResponse",
        "SimulationUpdate",
    }.isdisjoint(components)

    execution_collection = schema["paths"][f"{API_BASE}/executions"]
    execution_detail = schema["paths"][f"{API_BASE}/executions/{{execution_id}}"]
    assert execution_collection["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]["$ref"].endswith("/ExecutionCreate")
    assert execution_collection["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/ExecutionPageOut")
    assert execution_detail["get"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"].endswith("/ExecutionOut")

    assert set(components["CaseDetailOut"]["properties"]) >= {"executions"}
    assert "simulations" not in components["CaseDetailOut"]["properties"]
    assert set(components["CatalogOverviewOut"]["properties"]) >= {"totalExecutions"}
    assert "totalSimulations" not in components["CatalogOverviewOut"]["properties"]
    assert set(components["IngestionResponse"]["properties"]) >= {"executions"}
    assert "simulations" not in components["IngestionResponse"]["properties"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", f"{API_BASE}/simulations"),
        ("POST", f"{API_BASE}/simulations"),
        ("GET", f"{API_BASE}/simulations/{uuid4()}"),
        ("PATCH", f"{API_BASE}/simulations/{uuid4()}"),
        ("POST", f"{API_BASE}/simulations/{uuid4()}/summary"),
    ],
)
def test_removed_simulation_routes_return_not_found(
    client, method: str, path: str
) -> None:
    response = client.request(method, path, json={})

    assert response.status_code == 404


class TestCreateExecution:
    def test_endpoint_succeeds_with_valid_payload(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"
        case = _create_case(db, "test_case_create")
        db.commit()

        payload = {
            "caseId": str(case.id),
            "executionId": "1081156.251218-200923",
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
                    "uri": "http://example.com/artifact2",
                    "label": "artifact2",
                }
            ],
            "links": [
                {
                    "kind": "diagnostic",
                    "url": "http://example.com/link2",
                    "label": "link2",
                }
            ],
        }

        res = client.post(f"{API_BASE}/executions", json=payload)
        assert res.status_code == 201
        data = res.json()
        assert data["caseId"] == str(case.id)
        assert data["caseName"] == "test_case_create"
        assert data["executionId"] == "1081156.251218-200923"
        assert data["createdBy"] == str(normal_user_sync["id"])
        assert data["lastUpdatedBy"] == str(normal_user_sync["id"])
        assert data["machineId"] == str(case.machine_id)
        assert data["hpcUsername"] == case.hpc_username
        assert len(data["artifacts"]) == 1
        assert len(data["links"]) == 1
        assert data["links"][0]["ownerType"] == "execution"

    def test_endpoint_returns_400_when_case_not_found(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        payload = {
            "caseId": str(uuid4()),
            "executionId": "1081156.251218-200923",
            "compsetLongName": "AQUAPLANET",
            "compsetAlias": "QPC4",
            "gridAlias": "f19_f19",
            "gridLongName": "1.9x2.5",
            "initializationType": "startup",
            "status": "created",
            "simulationStartDate": "2023-01-01T00:00:00Z",
        }

        res = client.post(f"{API_BASE}/executions", json=payload)
        assert res.status_code == 400
        assert res.json() == {"detail": f"Case '{payload['caseId']}' not found."}


class TestListExecutions:
    def test_endpoint_returns_empty_list(self, client):
        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        assert res.json() == {"items": [], "total": 0, "page": 1, "pageSize": 25}

    def test_exact_case_id_filter_and_empty_page(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        first_case = _create_case(db, "exact-case-a")
        second_case = _create_case(db, "exact-case-b")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for case, execution_id in (
            (first_case, "exact-a"),
            (second_case, "exact-b"),
        ):
            db.add(
                Execution(
                    case_id=case.id,
                    execution_id=execution_id,
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-01T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                )
            )
        db.commit()

        params = {"case_id": str(first_case.id)}
        data = client.get(f"{API_BASE}/executions", params=params).json()
        assert data["total"] == 1
        assert [item["executionId"] for item in data["items"]] == ["exact-a"]
        assert client.get(f"{API_BASE}/executions", params=params).json() == data

        empty = client.get(
            f"{API_BASE}/executions",
            params={"case_id": str(first_case.id), "page": 2},
        ).json()
        assert empty["items"] == []
        assert empty["total"] == 1

    def test_multi_value_filters_use_or_within_and_between_categories(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "multi-filter-case")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for execution_id, campaign, execution_status in (
            ("campaign-a-created", "campaign-a", ExecutionStatus.CREATED),
            ("campaign-b-running", "campaign-b", ExecutionStatus.RUNNING),
            ("campaign-c-created", "campaign-c", ExecutionStatus.CREATED),
        ):
            _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=execution_id,
                campaign=campaign,
                execution_status=execution_status,
            )
        db.commit()

        data = client.get(
            f"{API_BASE}/executions",
            params=[
                ("campaign", "campaign-a"),
                ("campaign", "campaign-b"),
                ("status", "created"),
                ("machine_id", str(machine.id)),
                ("hpc_username", case.hpc_username),
            ],
        ).json()

        assert data["total"] == 1
        assert [item["executionId"] for item in data["items"]] == ["campaign-a-created"]

    def test_list_uses_fixed_two_select_queries(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "execution-query-count")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for index in range(3):
            _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=f"query-count-{index}",
            )
        db.commit()

        for page_size in (1, 100):
            with _capture_select_statements() as statements:
                response = client.get(
                    f"{API_BASE}/executions",
                    params={
                        "page_size": page_size,
                        "search": "execution-query-count",
                        "sort_by": "machine_name",
                    },
                )

            assert response.status_code == 200
            assert len(statements) == 2

    def test_search_covers_advertised_execution_fields(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "unique-search-case")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        execution = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="unique-search-execution",
        )
        execution.git_branch = "unique-search-branch"
        execution.git_tag = "unique-search-tag"
        execution.git_commit_hash = "unique-search-commit"
        execution.grid_alias = "unique-search-grid"
        execution.grid_long_name = "unique-search-resolution"
        execution.compset_long_name = "unique-search-compset"
        execution.compset_alias = "unique-search-alias"
        db.commit()

        for term in (
            "unique-search-case",
            "unique-search-execution",
            "unique-search-branch",
            "unique-search-tag",
            "unique-search-commit",
            "unique-search-grid",
            "unique-search-resolution",
            "unique-search-compset",
            "unique-search-alias",
            machine.name,
        ):
            data = client.get(f"{API_BASE}/executions", params={"search": term}).json()
            assert data["total"] == 1
            assert data["items"][0]["id"] == str(execution.id)

    def test_supported_execution_sort_fields(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        first_machine = Machine(
            name="z-execution-sort-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        second_machine = Machine(
            name="a-execution-sort-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add_all([first_machine, second_machine])
        db.flush()
        first_case = _create_case(
            db, "z-execution-sort-case", machine_id=first_machine.id
        )
        second_case = _create_case(
            db, "a-execution-sort-case", machine_id=second_machine.id
        )
        first_case.case_group = "z-group"
        second_case.case_group = "a-group"
        first_ingestion = _create_ingestion(
            db, first_machine.id, normal_user_sync["id"]
        )
        second_ingestion = _create_ingestion(
            db, second_machine.id, normal_user_sync["id"]
        )
        first = _create_execution_record(
            db,
            case=first_case,
            ingestion_id=first_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="z-execution-sort",
            campaign="z-campaign",
            execution_status=ExecutionStatus.RUNNING,
        )
        second = _create_execution_record(
            db,
            case=second_case,
            ingestion_id=second_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="a-execution-sort",
            campaign="a-campaign",
            execution_status=ExecutionStatus.CREATED,
        )
        early = datetime(2026, 1, 1, tzinfo=timezone.utc)
        late = datetime(2026, 2, 1, tzinfo=timezone.utc)
        for execution, prefix, timestamp in (
            (first, "z", late),
            (second, "a", early),
        ):
            execution.case_hash = f"{prefix}-hash"
            execution.experiment_type = f"{prefix}-experiment"
            execution.git_branch = f"{prefix}-branch"
            execution.git_tag = f"{prefix}-tag"
            execution.git_commit_hash = f"{prefix}-commit"
            execution.simulation_start_date = timestamp
            execution.simulation_end_date = timestamp
            execution.run_start_date = timestamp
            execution.grid_long_name = f"{prefix}-resolution"
            execution.compset_long_name = f"{prefix}-compset"
            execution.grid_alias = f"{prefix}-grid"
            execution.created_at = timestamp
            execution.updated_at = timestamp
        db.commit()

        for sort_by in (
            "created_at",
            "updated_at",
            "execution_id",
            "case_name",
            "case_group",
            "case_hash",
            "campaign",
            "experiment_type",
            "status",
            "git_branch",
            "git_tag",
            "git_commit_hash",
            "simulation_start_date",
            "simulation_end_date",
            "run_start_date",
            "run_activity",
            "grid_long_name",
            "compset_long_name",
            "grid_alias",
            "machine_name",
        ):
            data = client.get(
                f"{API_BASE}/executions",
                params={"sort_by": sort_by, "sort_order": "asc"},
            ).json()
            assert [item["executionId"] for item in data["items"]] == [
                "a-execution-sort",
                "z-execution-sort",
            ]

        assert (
            client.get(
                f"{API_BASE}/executions", params={"sort_by": "invalid"}
            ).status_code
            == 422
        )

    def test_run_activity_sort_uses_run_end_and_places_missing_dates_last(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "run-activity-sort-case")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        completed = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="completed-last",
        )
        running = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="running-middle",
        )
        missing_dates = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="missing-dates",
        )
        completed.run_start_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        completed.run_end_date = datetime(2026, 1, 5, tzinfo=timezone.utc)
        running.run_start_date = datetime(2026, 1, 4, tzinfo=timezone.utc)
        assert missing_dates.run_start_date is None
        assert missing_dates.run_end_date is None
        db.commit()

        data = client.get(
            f"{API_BASE}/executions",
            params={
                "case_id": str(case.id),
                "sort_by": "run_activity",
                "sort_order": "desc",
            },
        ).json()

        assert [item["executionId"] for item in data["items"]] == [
            "completed-last",
            "running-middle",
            "missing-dates",
        ]

        ascending_data = client.get(
            f"{API_BASE}/executions",
            params={
                "case_id": str(case.id),
                "sort_by": "run_activity",
                "sort_order": "asc",
            },
        ).json()

        assert [item["executionId"] for item in ascending_data["items"]] == [
            "running-middle",
            "completed-last",
            "missing-dates",
        ]

    def test_case_scoped_results_continue_after_one_hundred(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "large-expanded-case")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for index in range(101):
            _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=f"large-case-{index:03d}",
            )
        db.commit()

        first = client.get(
            f"{API_BASE}/executions",
            params={"case_id": str(case.id), "page_size": 100},
        ).json()
        second = client.get(
            f"{API_BASE}/executions",
            params={"case_id": str(case.id), "page_size": 100, "page": 2},
        ).json()

        assert first["total"] == 101
        assert len(first["items"]) == 100
        assert len(second["items"]) == 1

    def test_filter_options_return_distinct_scalars(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "filter-option-case")
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        db.add(
            Execution(
                case_id=case.id,
                execution_id="filter-options",
                compset_long_name="AQUAPLANET",
                compset_alias="QPC4",
                grid_alias="f19_f19",
                grid_long_name="1.9x2.5",
                initialization_type="startup",
                status="created",
                simulation_start_date="2023-01-01T00:00:00Z",
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                ingestion_id=ingestion.id,
            )
        )
        db.commit()

        legacy_response = client.get(f"{API_BASE}/executions/filter-options")
        canonical_response = client.get(f"{API_BASE}/executions/filter-options")

        assert legacy_response.status_code == 200
        assert canonical_response.status_code == 200
        data = legacy_response.json()
        assert canonical_response.json() == data
        assert data["caseNames"] == ["filter-option-case"]
        assert data["compsets"] == ["AQUAPLANET"]
        assert data["statuses"] == ["created"]
        assert data["machines"] == [{"value": str(machine.id), "label": machine.name}]
        assert data["creators"] == [
            {
                "value": str(normal_user_sync["id"]),
                "label": normal_user_sync["email"],
            }
        ]

    def test_endpoint_returns_executions_with_data(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", False)
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case = _create_case(db, "test_case_list")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_execution_list",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="list-test-exec-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            git_tag="v1.0",
            git_commit_hash="abc123",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.commit()
        db.refresh(execution)

        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        assert data[0]["caseName"] == "test_case_list"
        assert data[0]["executionId"] == "list-test-exec-1"
        for heavy_field in (
            "artifacts",
            "links",
            "groupedArtifacts",
            "groupedLinks",
            "extra",
            "createdByUser",
            "lastUpdatedByUser",
            "summaryCapabilities",
        ):
            assert heavy_field not in data[0]

    def test_endpoint_reports_deterministic_only_capabilities_when_llm_misconfigured(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", True)
        monkeypatch.setattr(settings, "assistant_llm_provider", "ollama")
        monkeypatch.setattr(settings, "assistant_ollama_model", None)
        monkeypatch.setattr(
            settings, "assistant_ollama_base_url", "http://localhost:11434"
        )
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case = _create_case(db, "test_case_list_misconfigured")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_execution_list_misconfigured",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="list-test-exec-misconfigured",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.commit()

        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        data = res.json()["items"]
        assert "summaryCapabilities" not in data[0]

    def test_filter_by_case_name(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case_a = _create_case(db, "case_alpha")
        case_b = _create_case(db, "case_beta")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_filter_case_name",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=2,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        for case, exec_id in [(case_a, "exec-a"), (case_b, "exec-b")]:
            db.add(
                Execution(
                    case_id=case.id,
                    execution_id=exec_id,
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-01T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                )
            )
        db.commit()

        # No filter returns both
        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        assert res.json()["total"] == 2

        # Filter by case_name=case_alpha returns only one
        res = client.get(f"{API_BASE}/executions", params={"case_name": "case_alpha"})
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        assert data[0]["caseName"] == "case_alpha"

        # Non-matching filter returns empty
        res = client.get(f"{API_BASE}/executions", params={"case_name": "nonexistent"})
        assert res.status_code == 200
        assert res.json()["items"] == []

    def test_filter_by_case_group(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case_g1 = _create_case(db, "case_group1")
        case_g1.case_group = "ensemble_A"
        case_g2 = _create_case(db, "case_group2")
        case_g2.case_group = "ensemble_B"
        db.flush()

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_filter_case_group",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=2,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        for case, exec_id in [(case_g1, "exec-g1"), (case_g2, "exec-g2")]:
            db.add(
                Execution(
                    case_id=case.id,
                    execution_id=exec_id,
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-01T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                )
            )
        db.commit()

        res = client.get(f"{API_BASE}/executions", params={"case_group": "ensemble_A"})
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        assert data[0]["caseGroup"] == "ensemble_A"

    def test_filter_by_case_name_returns_executions_across_normalized_cases(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        second_machine = Machine(
            name="normalized-case-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(second_machine)
        db.flush()

        first_case = _create_case(db, "normalized_case")
        second_case = Case(
            name="normalized_case",
            machine_id=second_machine.id,
            hpc_username="other-user",
        )
        db.add(second_case)
        db.flush()

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_filter_normalized_case_name",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=2,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        db.add_all(
            [
                Execution(
                    case_id=first_case.id,
                    execution_id="normalized-exec-1",
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-01T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                ),
                Execution(
                    case_id=second_case.id,
                    execution_id="normalized-exec-2",
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-02T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                ),
            ]
        )
        db.commit()

        res = client.get(
            f"{API_BASE}/executions", params={"case_name": "normalized_case"}
        )
        assert res.status_code == 200
        assert {execution["executionId"] for execution in res.json()["items"]} == {
            "normalized-exec-1",
            "normalized-exec-2",
        }

    def test_filter_by_case_name_and_case_group(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "combo_case")
        case.case_group = "combo_group"
        case_other = _create_case(db, "other_case")
        case_other.case_group = "combo_group"
        db.flush()

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_filter_combo",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=2,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        for c, exec_id in [(case, "exec-combo"), (case_other, "exec-other")]:
            db.add(
                Execution(
                    case_id=c.id,
                    execution_id=exec_id,
                    compset_long_name="AQUAPLANET",
                    compset_alias="QPC4",
                    grid_alias="f19_f19",
                    grid_long_name="1.9x2.5",
                    initialization_type="startup",
                    status="created",
                    simulation_start_date="2023-01-01T00:00:00Z",
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    ingestion_id=ingestion.id,
                )
            )
        db.commit()

        # Both share same group, but filtering by both narrows to one
        res = client.get(
            f"{API_BASE}/executions",
            params={"case_name": "combo_case", "case_group": "combo_group"},
        )
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        assert data[0]["caseName"] == "combo_case"
        assert data[0]["caseGroup"] == "combo_group"

    def test_list_merges_case_owned_diagnostic_links_without_duplicates(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", False)
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_list_links")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_case_list_links",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="list-links-exec-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            compute_type="gpu",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.flush()
        db.add_all(
            [
                ExternalLink(
                    case_id=case.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/case-only-diagnostic",
                    label="Case-only diagnostic",
                ),
                ExternalLink(
                    case_id=case.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/shared-diagnostic",
                    label="Case shared diagnostic",
                ),
                ExternalLink(
                    execution_id=execution.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/shared-diagnostic",
                    label="Execution shared diagnostic",
                ),
            ]
        )
        db.commit()

        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        assert "links" not in data[0]
        assert "groupedLinks" not in data[0]
        assert data[0]["computeType"] == "gpu"


class TestGetExecution:
    def test_resolve_endpoint_returns_execution_by_human_readable_identity(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case, execution = _create_matching_execution(
            db,
            case_name="test_execution_resolve",
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=normal_user_sync["id"],
            execution_id="execution-resolve-id",
            hpc_username="execution-resolve-user",
            source_reference="test_execution_resolve",
        )

        response = client.get(
            f"{API_BASE}/executions/resolve",
            params={
                "machine": machine.name,
                "hpc_username": case.hpc_username,
                "case_name": case.name,
                "execution_id": execution.execution_id,
            },
        )

        assert response.status_code == 200
        assert response.json()["id"] == str(execution.id)

    def test_resolve_endpoint_raises_404_for_missing_execution(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case, _ = _create_matching_execution(
            db,
            case_name="test_execution_resolve_missing",
            machine_id=machine.id,
            machine_name=machine.name,
            user_id=normal_user_sync["id"],
            execution_id="existing-execution-id",
            hpc_username="execution-resolve-user",
            source_reference="test_execution_resolve_missing",
        )

        response = client.get(
            f"{API_BASE}/executions/resolve",
            params={
                "machine": machine.name,
                "hpc_username": case.hpc_username,
                "case_name": case.name,
                "execution_id": "missing-execution-id",
            },
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Execution not found"}

    def test_endpoint_succeeds_with_valid_id(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", True)
        monkeypatch.setattr(settings, "assistant_llm_provider", "ollama")
        monkeypatch.setattr(settings, "assistant_ollama_model", "gemma4:26b")
        monkeypatch.setattr(
            settings, "assistant_ollama_base_url", "http://localhost:11434"
        )
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case = _create_case(db, "test_case_get")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_execution_get",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="get-test-exec-1",
            case_hash="abc123casehash",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            compute_type="cpu",
            git_tag="v1.0",
            git_commit_hash="abc123",
            source_code_path="/model/source",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.commit()
        db.refresh(execution)

        res = client.get(f"{API_BASE}/executions/{execution.id}")
        assert res.status_code == 200
        data = res.json()
        assert data["caseName"] == "test_case_get"
        assert data["executionId"] == "get-test-exec-1"
        assert data["summaryCapabilities"] == {
            "llmAvailable": True,
            "autoGenerateDeterministicOnLoad": False,
        }
        assert data["caseHash"] == "abc123casehash"
        assert data["computeType"] == "cpu"
        assert data["gitCommitHash"] == "abc123"
        assert data["sourceCodePath"] == "/model/source"

        items = client.get(
            f"{API_BASE}/executions", params={"case_id": str(case.id)}
        ).json()["items"]
        assert items[0]["sourceCodePath"] == "/model/source"

    def test_endpoint_reports_deterministic_only_capabilities_when_llm_misconfigured(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", True)
        monkeypatch.setattr(settings, "assistant_llm_provider", "ollama")
        monkeypatch.setattr(settings, "assistant_ollama_model", None)
        monkeypatch.setattr(
            settings, "assistant_ollama_base_url", "http://localhost:11434"
        )
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case = _create_case(db, "test_case_get_misconfigured")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_execution_get_misconfigured",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="get-test-exec-misconfigured",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.commit()
        db.refresh(execution)

        res = client.get(f"{API_BASE}/executions/{execution.id}")
        assert res.status_code == 200
        data = res.json()
        assert data["summaryCapabilities"] == {
            "llmAvailable": False,
            "autoGenerateDeterministicOnLoad": True,
        }

    def test_endpoint_raises_404_if_execution_not_found(self, client):
        res = client.get(f"{API_BASE}/executions/{uuid4()}")
        assert res.status_code == 404
        assert res.json() == {"detail": "Execution not found"}

    def test_endpoint_merges_case_owned_diagnostic_links_with_execution_precedence(
        self, client, db: Session, normal_user_sync, admin_user_sync, monkeypatch
    ):
        monkeypatch.setattr(settings, "assistant_llm_enabled", False)
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_get_links")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_execution_get_links",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="get-links-exec-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.flush()
        db.add_all(
            [
                ExternalLink(
                    case_id=case.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/case-diagnostic-only",
                    label="Case diagnostic only",
                ),
                ExternalLink(
                    case_id=case.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/shared-diagnostic-detail",
                    label="Case duplicate",
                ),
                ExternalLink(
                    execution_id=execution.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/shared-diagnostic-detail",
                    label="Execution duplicate",
                ),
            ]
        )
        db.commit()
        db.refresh(execution)

        res = client.get(f"{API_BASE}/executions/{execution.id}")
        assert res.status_code == 200
        data = res.json()

        links_by_url = {link["url"]: link for link in data["links"]}
        assert set(links_by_url) == {
            "https://example.com/case-diagnostic-only",
            "https://example.com/shared-diagnostic-detail",
        }
        assert (
            links_by_url["https://example.com/case-diagnostic-only"]["ownerType"]
            == "case"
        )
        assert (
            links_by_url["https://example.com/shared-diagnostic-detail"]["label"]
            == "Execution duplicate"
        )
        assert (
            links_by_url["https://example.com/shared-diagnostic-detail"]["ownerType"]
            == "execution"
        )


class TestUpdateExecution:
    def test_endpoint_updates_sparse_metadata_and_audit_fields(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch",
        )
        original_updated_at = datetime.now(timezone.utc) - timedelta(days=2)
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            updated_at=original_updated_at,
        )
        db.commit()

        payload = {
            "status": "completed",
            "description": "Updated description",
            "campaign": "campaign-updated",
            "notesMarkdown": "Updated notes",
            "editReason": "Record corrected execution metadata",
        }

        res = client.patch(f"{API_BASE}/executions/{execution.id}", json=payload)

        assert res.status_code == 200
        data = res.json()
        assert data["status"] == payload["status"]
        assert data["description"] == payload["description"]
        assert data["campaign"] == payload["campaign"]
        assert data["notesMarkdown"] == payload["notesMarkdown"]
        assert data["compiler"] == "gcc"
        assert data["gitRepositorySource"] == "https://example.com/original"
        assert "gitRepositoryUrl" not in data
        assert data["gitTag"] == "v1.0"
        assert data["hpcUsername"] == "test-user"
        assert data["lastUpdatedBy"] == str(normal_user_sync["id"])
        assert data["lastUpdatedByUser"]["email"] == normal_user_sync["email"]
        assert data["updatedAt"] != original_updated_at.isoformat()

        db.expire_all()
        updated_execution = (
            db.query(Execution).filter(Execution.id == execution.id).one()
        )
        assert updated_execution.status == payload["status"]
        assert updated_execution.description == payload["description"]
        assert updated_execution.campaign == payload["campaign"]
        assert updated_execution.notes_markdown == payload["notesMarkdown"]
        assert updated_execution.compiler == "gcc"
        assert updated_execution.git_repository_source == "https://example.com/original"
        assert updated_execution.git_tag == "v1.0"
        assert updated_execution.last_updated_by == normal_user_sync["id"]
        assert updated_execution.updated_at > original_updated_at

        history = (
            db.query(MetadataChange)
            .filter(
                MetadataChange.entity_type == "execution",
                MetadataChange.entity_id == execution.id,
            )
            .all()
        )
        assert {entry.field_name for entry in history} == {
            "status",
            "description",
            "campaign",
            "notes_markdown",
        }
        assert {entry.reason for entry in history} == {
            "Record corrected execution metadata"
        }
        assert {entry.editor_id for entry in history} == {normal_user_sync["id"]}

        history_res = client.get(f"{API_BASE}/executions/{execution.id}/history")
        assert history_res.status_code == 200
        assert len(history_res.json()["items"]) == 4
        assert {entry["editor"]["email"] for entry in history_res.json()["items"]} == {
            normal_user_sync["email"]
        }

    def test_unchanged_payload_preserves_execution_audit_fields(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "test_execution_metadata_noop")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_metadata_noop",
        )
        original_updated_at = datetime.now(timezone.utc) - timedelta(days=2)
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            updated_at=original_updated_at,
            execution_id="metadata-noop-exec",
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={
                "description": "Original description",
                "editReason": "No effective change",
            },
        )

        assert res.status_code == 200
        db.expire_all()
        unchanged_execution = db.get(Execution, execution.id)
        assert unchanged_execution is not None
        assert unchanged_execution.updated_at == original_updated_at
        assert unchanged_execution.last_updated_by == admin_user_sync["id"]
        assert (
            db.query(MetadataChange)
            .filter(
                MetadataChange.entity_type == "execution",
                MetadataChange.entity_id == execution.id,
            )
            .count()
            == 0
        )

    def test_execution_history_honors_page_boundaries(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "test_execution_metadata_history_pages")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_metadata_history_pages",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="metadata-history-pages-exec",
        )
        db.commit()

        for description in ("First", "Second", "Third"):
            res = client.patch(
                f"{API_BASE}/executions/{execution.id}",
                json={"description": description},
            )
            assert res.status_code == 200

        first_page = client.get(
            f"{API_BASE}/executions/{execution.id}/history",
            params={"page": 1, "page_size": 2},
        )
        second_page = client.get(
            f"{API_BASE}/executions/{execution.id}/history",
            params={"page": 2, "page_size": 2},
        )

        assert first_page.status_code == 200
        assert first_page.json()["total"] == 3
        assert [item["newValue"] for item in first_page.json()["items"]] == [
            "Third",
            "Second",
        ]
        assert second_page.status_code == 200
        assert second_page.json()["page"] == 2
        assert [item["newValue"] for item in second_page.json()["items"]] == ["First"]

    def test_endpoint_replaces_artifacts_and_links(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_resources")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_resources",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-resources",
        )
        execution.artifacts.extend(
            [
                Artifact(kind="output", uri="/tmp/output-old", label="Old output"),
                Artifact(kind="archive", uri="/tmp/archive-old", label="Old archive"),
            ]
        )
        execution.links.extend(
            [
                ExternalLink(
                    kind="diagnostic",
                    url="https://example.com/diagnostic-old",
                    label="Old diagnostic",
                ),
                ExternalLink(
                    kind="performance",
                    url="https://example.com/performance-old",
                    label="Old performance",
                ),
            ]
        )
        db.commit()

        payload = {
            "artifacts": [
                {
                    "kind": "output",
                    "uri": "  /tmp/output-new  ",
                    "label": "  New output  ",
                },
                {
                    "kind": "run_script",
                    "uri": "s3://bucket/run.sh",
                    "label": "Run script",
                },
            ],
            "links": [
                {
                    "kind": "diagnostic",
                    "url": "https://example.com/diagnostic-new",
                    "label": "Updated diagnostics",
                },
                {
                    "kind": "docs",
                    "url": "https://example.com/docs/new",
                    "label": "Docs",
                },
            ],
        }

        res = client.patch(f"{API_BASE}/executions/{execution.id}", json=payload)

        assert res.status_code == 200
        data = res.json()
        assert {artifact["uri"] for artifact in data["artifacts"]} == {
            "/tmp/output-new",
            "s3://bucket/run.sh",
        }
        assert {artifact["kind"] for artifact in data["artifacts"]} == {
            "output",
            "run_script",
        }
        assert data["groupedArtifacts"]["output"][0]["label"] == "New output"
        assert (
            data["groupedLinks"]["diagnostic"][0]["url"]
            == "https://example.com/diagnostic-new"
        )
        assert data["groupedLinks"]["docs"][0]["label"] == "Docs"

        db.expire_all()
        updated_execution = (
            db.query(Execution).filter(Execution.id == execution.id).one()
        )
        assert {
            (artifact.kind.value, artifact.uri)
            for artifact in updated_execution.artifacts
        } == {
            ("output", "/tmp/output-new"),
            ("run_script", "s3://bucket/run.sh"),
        }
        assert {(link.kind.value, link.url) for link in updated_execution.links} == {
            ("diagnostic", "https://example.com/diagnostic-new"),
            ("docs", "https://example.com/docs/new"),
        }
        assert (
            db.query(Artifact).filter(Artifact.execution_id == execution.id).count()
            == 2
        )
        assert (
            db.query(ExternalLink)
            .filter(ExternalLink.execution_id == execution.id)
            .count()
            == 2
        )
        history = (
            db.query(MetadataChange)
            .filter(MetadataChange.entity_id == execution.id)
            .order_by(MetadataChange.field_name)
            .all()
        )
        assert [entry.field_name for entry in history] == ["artifacts", "links"]
        artifact_old_value = history[0].old_value
        artifact_new_value = history[0].new_value
        link_old_value = history[1].old_value
        link_new_value = history[1].new_value
        assert isinstance(artifact_old_value, list)
        assert isinstance(artifact_new_value, list)
        assert isinstance(link_old_value, list)
        assert isinstance(link_new_value, list)
        assert artifact_old_value[0]["uri"] == "/tmp/output-old"
        assert artifact_new_value[0]["uri"] == "/tmp/output-new"
        assert link_old_value[0]["url"].endswith("diagnostic-old")
        assert link_new_value[0]["url"].endswith("diagnostic-new")

    def test_endpoint_can_clear_artifacts_and_links(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_clear_resources")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_clear_resources",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-clear-resources",
        )
        execution.artifacts.append(
            Artifact(kind="output", uri="/tmp/output-old", label="Old output")
        )
        execution.links.append(
            ExternalLink(
                kind="diagnostic",
                url="https://example.com/diagnostic-old",
                label="Old diagnostic",
            )
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={"artifacts": [], "links": []},
        )

        assert res.status_code == 200
        data = res.json()
        assert data["artifacts"] == []
        assert data["links"] == []
        assert data["groupedArtifacts"] == {}
        assert data["groupedLinks"] == {}

        db.expire_all()
        assert (
            db.query(Artifact).filter(Artifact.execution_id == execution.id).count()
            == 0
        )
        assert (
            db.query(ExternalLink)
            .filter(ExternalLink.execution_id == execution.id)
            .count()
            == 0
        )

    def test_endpoint_replaces_only_execution_owned_links(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_preserves_case_links")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_preserves_case_links",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-preserve-case-links",
        )
        db.add(
            ExternalLink(
                case_id=case.id,
                kind="diagnostic",
                url="https://example.com/case-diagnostic",
                label="Case diagnostic",
            )
        )
        execution.links.append(
            ExternalLink(
                kind="diagnostic",
                url="https://example.com/execution-diagnostic-old",
                label="Old execution diagnostic",
            )
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={
                "links": [
                    {
                        "kind": "docs",
                        "url": "https://example.com/execution-docs-new",
                        "label": "Execution docs",
                    }
                ]
            },
        )

        assert res.status_code == 200
        data = res.json()
        links_by_url = {link["url"]: link for link in data["links"]}
        assert set(links_by_url) == {
            "https://example.com/case-diagnostic",
            "https://example.com/execution-docs-new",
        }
        assert (
            links_by_url["https://example.com/case-diagnostic"]["ownerType"] == "case"
        )
        assert (
            links_by_url["https://example.com/execution-docs-new"]["ownerType"]
            == "execution"
        )

        db.expire_all()
        assert (
            db.query(ExternalLink).filter(ExternalLink.case_id == case.id).count() == 1
        )
        execution_links = (
            db.query(ExternalLink)
            .filter(ExternalLink.execution_id == execution.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert [(link.kind.value, link.url) for link in execution_links] == [
            ("docs", "https://example.com/execution-docs-new")
        ]

    def test_endpoint_returns_401_without_authentication(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_unauth")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_unauth",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-unauth",
        )
        db.commit()

        app.dependency_overrides.pop(current_active_user, None)

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={"description": "Should fail"},
        )

        assert res.status_code == 401

    def test_plain_user_gets_403_for_patch(self, client, db: Session, normal_user_sync):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_forbidden_user")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_forbidden_user",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-forbidden-user",
        )
        db.commit()

        _override_current_user(
            user_id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            role=UserRole.USER,
            has_membership=False,
        )

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={"description": "Should fail"},
        )

        assert res.status_code == 403
        assert "verified E3SM GitHub organization membership" in res.json()["detail"]

    def test_admin_can_patch_without_org_membership(
        self, client, db: Session, admin_user_sync, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_admin")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_admin",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-admin",
        )
        db.commit()

        _override_current_user(
            user_id=admin_user_sync["id"],
            email=admin_user_sync["email"],
            role=UserRole.ADMIN,
            has_membership=False,
        )

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={"description": "Admin update"},
        )

        assert res.status_code == 200
        assert res.json()["description"] == "Admin update"

    def test_endpoint_returns_404_when_execution_not_found(self, client):
        res = client.patch(
            f"{API_BASE}/executions/{uuid4()}",
            json={"description": "Missing execution"},
        )

        assert res.status_code == 404
        assert res.json() == {"detail": "Execution not found"}

    def test_history_returns_404_when_execution_not_found(self, client):
        res = client.get(f"{API_BASE}/executions/{uuid4()}/history")

        assert res.status_code == 404
        assert res.json() == {"detail": "Execution not found"}

    @pytest.mark.parametrize(
        "payload",
        [
            {"compiler": "intel"},
            {"gitRepositorySource": "https://example.com/updated"},
            {"gitBranch": "feature/test"},
            {"gitTag": "v2.0"},
            {"gitCommitHash": "deadbeef"},
        ],
    )
    def test_endpoint_rejects_out_of_scope_fields(
        self, client, db: Session, normal_user_sync, payload
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_scope")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_scope",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-scope",
        )
        db.commit()

        res = client.patch(f"{API_BASE}/executions/{execution.id}", json=payload)

        assert res.status_code == 422

        db.expire_all()
        unchanged_execution = (
            db.query(Execution).filter(Execution.id == execution.id).one()
        )
        assert unchanged_execution.description == "Original description"
        assert unchanged_execution.compiler == "gcc"
        assert unchanged_execution.case_id == case.id

    @pytest.mark.parametrize("payload", [{"status": None}])
    def test_endpoint_rejects_explicit_null_for_enum_fields(
        self, client, db: Session, normal_user_sync, payload
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_null_enum")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_null_enum",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-null-enum",
        )
        db.commit()

        original_updated_at = execution.updated_at

        res = client.patch(f"{API_BASE}/executions/{execution.id}", json=payload)

        assert res.status_code == 422

        db.expire_all()
        unchanged_execution = (
            db.query(Execution).filter(Execution.id == execution.id).one()
        )
        assert unchanged_execution.status == ExecutionStatus.CREATED
        assert unchanged_execution.updated_at == original_updated_at

    @pytest.mark.parametrize(
        "payload",
        [
            {"links": [{"kind": "diagnostic", "url": "not-a-url", "label": "Bad"}]},
            {"artifacts": [{"kind": "output", "uri": "   ", "label": "Bad"}]},
            {"artifacts": [{"kind": "output", "uri": None, "label": "Bad"}]},
            {"artifacts": [{"kind": "output", "uri": 123, "label": "Bad"}]},
            {
                "links": [
                    {
                        "kind": "docs",
                        "url": "https://example.com/docs",
                        "label": "One",
                    },
                    {
                        "kind": "docs",
                        "url": "https://example.com/docs",
                        "label": "Two",
                    },
                ]
            },
        ],
    )
    def test_endpoint_rejects_invalid_resource_payloads(
        self, client, db: Session, normal_user_sync, payload
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_invalid_resources")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_invalid_resources",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-invalid-resources",
        )
        db.commit()

        res = client.patch(f"{API_BASE}/executions/{execution.id}", json=payload)

        assert res.status_code == 422

    def test_endpoint_rejects_hpc_username_update_field(
        self, client, db: Session, normal_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_patch_hpc_identity")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_execution_patch_hpc_identity",
        )
        execution = _create_execution_record(
            db,
            case=case,
            machine_id=machine.id,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=normal_user_sync["id"],
            execution_id="patch-test-hpc-identity",
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/executions/{execution.id}",
            json={"hpcUsername": "other-user"},
        )

        assert res.status_code == 422

        db.expire_all()
        unchanged_execution = (
            db.query(Execution).filter(Execution.id == execution.id).one()
        )
        assert unchanged_execution.case_id == case.id

    def test_update_execution_raises_500_when_reload_fails(self) -> None:
        execution_id = uuid4()
        user_id = uuid4()

        payload = ExecutionUpdate.model_validate({"description": "Updated"})

        user = User(
            id=user_id,
            email="reload-fail@example.com",
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
            has_verified_e3sm_membership=True,
        )

        execution = MagicMock()
        sim_query = MagicMock()
        sim_query.filter.return_value.one_or_none.return_value = execution

        detail_query = MagicMock()
        detail_query.filter.return_value.one_or_none.return_value = None

        db = MagicMock(spec=Session)
        db.query.return_value = sim_query

        with patch(
            "app.features.catalog.execution_service.execution_detail_query",
            return_value=detail_query,
        ):
            with patch(
                "app.features.catalog.execution_service.transaction",
                return_value=nullcontext(),
            ):
                with pytest.raises(HTTPException) as exc_info:
                    update_execution(
                        execution_id=execution_id,
                        payload=payload,
                        db=db,
                        user=user,
                    )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Failed to load updated execution."


class TestExecutionBrowserIncludesCaseMetadata:
    def test_execution_list_includes_case_name_and_id(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        """The flat /executions endpoint includes case metadata on each row."""
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_browser")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_sim_browser",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        execution = Execution(
            case_id=case.id,
            execution_id="browser-exec-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-01-01T00:00:00Z",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.commit()

        res = client.get(f"{API_BASE}/executions")
        assert res.status_code == 200
        data = res.json()["items"]
        assert len(data) == 1
        # Verify case metadata is present on the flat execution row
        assert data[0]["caseId"] == str(case.id)
        assert data[0]["caseName"] == "test_case_browser"
        assert data[0]["executionId"] == "browser-exec-1"
