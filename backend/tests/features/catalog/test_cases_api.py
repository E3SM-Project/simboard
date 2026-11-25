from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.api.version import API_BASE
from app.features.catalog.api.cases import update_case
from app.features.catalog.api.executions import create_execution
from app.features.catalog.enums import (
    ArtifactKind,
    CaseSimulationType,
    ExecutionStatus,
    ExternalLinkKind,
)
from app.features.catalog.mappers import case_to_summary_out
from app.features.catalog.models import (
    Artifact,
    Case,
    Execution,
    ExternalLink,
    MetadataChange,
)
from app.features.catalog.schemas.case import CaseUpdate
from app.features.catalog.schemas.execution import ExecutionCreate
from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.ingest import ingest_archive
from app.features.ingestion.models import Ingestion
from app.features.ingestion.parsers.types import ParsedExecution
from app.features.machine.models import Machine
from app.features.user.manager import current_active_user
from app.features.user.models import User, UserRole
from app.main import app
from tests.conftest import TestingSessionLocal, engine
from tests.features.catalog.api_test_utils import (
    _capture_select_statements,
    _create_case,
    _create_execution_record,
    _create_ingestion,
    _override_current_user,
)
from tests.features.catalog.api_test_utils import (
    override_auth_dependency as override_auth_dependency,
)
from tests.features.site.utils import get_or_create_site


class TestListCases:
    def test_endpoint_returns_empty_list(self, client):
        res = client.get(f"{API_BASE}/cases")
        assert res.status_code == 200
        assert res.json() == {"items": [], "total": 0, "page": 1, "pageSize": 25}

    def test_endpoint_returns_cases_with_nested_executions(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_nested")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_case_nested",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=2,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        # Create two executions under the same case
        sim1 = Execution(
            case_id=case.id,
            execution_id="case-nested-exec-1",
            case_hash="nested-hash-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date=date(2023, 1, 1),
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        sim2 = Execution(
            case_id=case.id,
            execution_id="case-nested-exec-2",
            case_hash="nested-hash-2",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date="2023-02-01T00:00:00Z",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(sim1)
        db.flush()
        db.add(sim2)
        db.commit()

        res = client.get(f"{API_BASE}/cases")
        assert res.status_code == 200
        page = res.json()
        data = page["items"]
        assert page["total"] == 1
        assert len(data) == 1

        case_data = data[0]
        assert case_data["name"] == "test_case_nested"
        assert case_data["machineName"] == machine.name
        assert case_data["hpcUsername"] == "test-user"
        assert case_data["executionCount"] == 2
        assert case_data["executionCount"] == 2
        assert case_data["latestExecution"] is None
        assert "description" not in case_data
        assert "keyFeatures" not in case_data
        assert "knownIssues" not in case_data
        assert "notesMarkdown" not in case_data

        assert "executions" not in case_data
        assert "links" not in case_data

    def test_simulation_type_filter_returns_only_matching_cases(
        self, client, db: Session
    ):
        production_case = _create_case(db, "production-filter-case")
        development_case = _create_case(db, "development-filter-case")
        unclassified_case = _create_case(db, "unclassified-filter-case")
        production_case.simulation_type = CaseSimulationType.PRODUCTION
        development_case.simulation_type = CaseSimulationType.DEVELOPMENT
        db.commit()

        unfiltered = client.get(f"{API_BASE}/cases").json()
        assert unfiltered["total"] == 3

        response = client.get(
            f"{API_BASE}/cases",
            params={
                "simulation_type": "production",
                "sort_by": "name",
                "sort_order": "asc",
            },
        )

        assert response.status_code == 200
        page = response.json()
        assert page["total"] == 1
        assert [item["name"] for item in page["items"]] == [production_case.name]
        assert page["items"][0]["simulationType"] == "production"
        assert development_case.name not in [item["name"] for item in page["items"]]
        assert unclassified_case.name not in [item["name"] for item in page["items"]]

        paged = client.get(
            f"{API_BASE}/cases",
            params={
                "simulation_type": "production",
                "machine_id": str(production_case.machine_id),
                "search": "production-filter",
                "page": 1,
                "page_size": 1,
            },
        ).json()
        assert paged["total"] == 1
        assert paged["pageSize"] == 1
        assert [item["name"] for item in paged["items"]] == [production_case.name]

    def test_pagination_defaults_limits_totals_and_empty_pages(
        self, client, db: Session
    ):
        for index in range(30):
            _create_case(db, f"page-case-{index:02d}")
        db.commit()

        first = client.get(f"{API_BASE}/cases").json()
        assert first["page"] == 1
        assert first["pageSize"] == 25
        assert first["total"] == 30
        assert len(first["items"]) == 25

        empty = client.get(
            f"{API_BASE}/cases", params={"page": 4, "page_size": 10}
        ).json()
        assert empty == {"items": [], "total": 30, "page": 4, "pageSize": 10}
        assert (
            client.get(f"{API_BASE}/cases", params={"page_size": 101}).status_code
            == 422
        )

    def test_combined_execution_filters_must_match_one_execution(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        split_case = _create_case(db, "split-filter-case")
        matching_case = _create_case(
            db, "matching-filter-case", hpc_username="matching-user"
        )
        matching_case.case_group = "matching-group"
        matching_case.simulation_type = CaseSimulationType.PRODUCTION
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for case, execution_id, campaign, compiler in (
            (split_case, "split-campaign", "campaign-a", "intel"),
            (split_case, "split-compiler", "campaign-b", "gcc"),
            (matching_case, "combined-match", "campaign-a", "gcc"),
        ):
            _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=execution_id,
                campaign=campaign,
                compiler=compiler,
            )
        db.commit()

        data = client.get(
            f"{API_BASE}/cases",
            params={
                "name": matching_case.name,
                "case_group": matching_case.case_group,
                "machine_id": str(machine.id),
                "hpc_username": matching_case.hpc_username,
                "execution_id": "combined-match",
                "status": ExecutionStatus.CREATED.value,
                "campaign": "campaign-a",
                "compiler": "gcc",
                "simulation_type": "production",
            },
        ).json()

        assert data["total"] == 1
        assert [item["name"] for item in data["items"]] == ["matching-filter-case"]

    def test_list_uses_fixed_two_select_queries(self, client, db: Session):
        for index in range(3):
            _create_case(db, f"query-count-case-{index}")
        db.commit()

        for page_size in (1, 100):
            with _capture_select_statements() as statements:
                response = client.get(
                    f"{API_BASE}/cases",
                    params={
                        "page_size": page_size,
                        "search": "query-count-case",
                        "sort_by": "machine_name",
                    },
                )

            assert response.status_code == 200
            assert len(statements) == 2

    def test_supported_case_sort_fields(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        first_machine = Machine(
            name="z-case-sort-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        second_machine = Machine(
            name="a-case-sort-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add_all([first_machine, second_machine])
        db.flush()
        first = _create_case(
            db,
            "z-case-sort",
            machine_id=first_machine.id,
            hpc_username="z-user",
        )
        second = _create_case(
            db,
            "a-case-sort",
            machine_id=second_machine.id,
            hpc_username="a-user",
        )
        first.case_group = "z-group"
        second.case_group = "a-group"
        first.created_at = first.updated_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
        second.created_at = second.updated_at = datetime(
            2026, 1, 1, tzinfo=timezone.utc
        )
        first_ingestion = _create_ingestion(
            db, first_machine.id, normal_user_sync["id"]
        )
        second_ingestion = _create_ingestion(
            db, second_machine.id, normal_user_sync["id"]
        )
        for index in range(2):
            _create_execution_record(
                db,
                case=first,
                ingestion_id=first_ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=f"z-case-sort-{index}",
            )
        _create_execution_record(
            db,
            case=second,
            ingestion_id=second_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="a-case-sort-0",
        )
        db.commit()

        for sort_by in (
            "updated_at",
            "created_at",
            "name",
            "case_group",
            "machine_name",
            "hpc_username",
            "execution_count",
        ):
            data = client.get(
                f"{API_BASE}/cases",
                params={"sort_by": sort_by, "sort_order": "asc"},
            ).json()
            assert [item["name"] for item in data["items"]] == [
                "a-case-sort",
                "z-case-sort",
            ]

        assert (
            client.get(f"{API_BASE}/cases", params={"sort_by": "invalid"}).status_code
            == 422
        )

    def test_latest_execution_summary_and_activity_sort_use_run_timestamps(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        archive_case = _create_case(db, "archive-run-case")
        browser_case = _create_case(db, "browser-run-case")
        no_run_case = _create_case(db, "no-run-case")
        # Case audit data must not be treated as run activity.
        no_run_case.updated_at = datetime(2030, 1, 1, tzinfo=timezone.utc)
        archive_ingestion = Ingestion(
            source_type=IngestionSourceType.HPC_PATH,
            source_reference="/archive/case",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        browser_ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        db.add(archive_ingestion)
        db.flush()
        archive_execution = _create_execution_record(
            db,
            case=archive_case,
            ingestion_id=archive_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="archive-completed",
            execution_status=ExecutionStatus.COMPLETED,
        )
        archive_execution.run_start_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        archive_execution.run_end_date = datetime(2026, 1, 3, tzinfo=timezone.utc)
        older_archive_execution = _create_execution_record(
            db,
            case=archive_case,
            ingestion_id=archive_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="archive-failed-earlier",
            execution_status=ExecutionStatus.FAILED,
        )
        older_archive_execution.run_start_date = datetime(
            2025, 12, 30, tzinfo=timezone.utc
        )
        older_archive_execution.run_end_date = datetime(
            2025, 12, 31, tzinfo=timezone.utc
        )
        newer_running_execution = _create_execution_record(
            db,
            case=archive_case,
            ingestion_id=archive_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="archive-running-newer",
            execution_status=ExecutionStatus.RUNNING,
        )
        newer_running_execution.run_start_date = datetime(
            2026, 1, 4, tzinfo=timezone.utc
        )
        browser_execution = _create_execution_record(
            db,
            case=browser_case,
            ingestion_id=browser_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="browser-running",
            execution_status=ExecutionStatus.RUNNING,
        )
        browser_execution.run_start_date = datetime(2026, 1, 2, tzinfo=timezone.utc)
        _create_execution_record(
            db,
            case=no_run_case,
            ingestion_id=browser_ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="no-run",
        )
        db.commit()

        data = client.get(
            f"{API_BASE}/cases",
            params={"sort_by": "latest_run_activity", "sort_order": "desc"},
        ).json()

        assert data["items"][0]["name"] == "archive-run-case"
        assert data["items"][0]["latestExecution"] == {
            "executionId": "archive-completed",
            "status": ExecutionStatus.COMPLETED.value,
            "runStartDate": "2026-01-01T00:00:00Z",
            "runEndDate": "2026-01-03T00:00:00Z",
        }
        summaries = {item["name"]: item["latestExecution"] for item in data["items"]}
        assert summaries["browser-run-case"] is None
        assert summaries["no-run-case"] is None

    def test_filter_options_include_complete_values_and_display_labels(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "case-option-name")
        case.case_group = "case-option-group"
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            campaign="case-option-campaign",
        )
        db.commit()

        data = client.get(f"{API_BASE}/cases/filter-options").json()

        assert data["caseGroups"] == ["case-option-group"]
        assert data["campaigns"] == ["case-option-campaign"]
        assert data["machines"] == [{"value": str(machine.id), "label": machine.name}]
        assert data["creators"] == [
            {
                "value": str(normal_user_sync["id"]),
                "label": normal_user_sync["email"],
            }
        ]

    def test_filter_options_cascade_case_and_execution_facets(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        first_machine = db.query(Machine).first()
        assert first_machine is not None
        second_machine = Machine(
            name="cascade-second-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(second_machine)
        db.flush()
        first_case = _create_case(
            db, "cascade-first", machine_id=first_machine.id, hpc_username="alpha"
        )
        first_case.simulation_type = CaseSimulationType.PRODUCTION
        second_case = _create_case(
            db, "cascade-second", machine_id=first_machine.id, hpc_username="beta"
        )
        third_case = _create_case(
            db, "cascade-third", machine_id=second_machine.id, hpc_username="gamma"
        )
        first_ingestion = _create_ingestion(
            db, first_machine.id, normal_user_sync["id"]
        )
        second_ingestion = _create_ingestion(
            db, second_machine.id, normal_user_sync["id"]
        )
        for case, ingestion, campaign, execution_status in (
            (first_case, first_ingestion, "campaign-a", ExecutionStatus.CREATED),
            (second_case, first_ingestion, "campaign-b", ExecutionStatus.RUNNING),
            (third_case, second_ingestion, "campaign-c", ExecutionStatus.COMPLETED),
        ):
            _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=f"{case.name}-execution",
                campaign=campaign,
                execution_status=execution_status,
            )
        db.commit()

        machine_facets = client.get(
            f"{API_BASE}/cases/filter-options",
            params={"machine_id": str(first_machine.id)},
        ).json()
        assert machine_facets["hpcUsernames"] == ["alpha", "beta"]
        # The selected dimension omits its own filter, so users can change it.
        assert {option["value"] for option in machine_facets["machines"]} == {
            str(first_machine.id),
            str(second_machine.id),
        }

        simulation_type_facets = client.get(
            f"{API_BASE}/cases/filter-options",
            params={"simulation_type": CaseSimulationType.PRODUCTION.value},
        ).json()
        assert simulation_type_facets["hpcUsernames"] == ["alpha"]
        assert simulation_type_facets["campaigns"] == ["campaign-a"]

        execution_facets = client.get(
            f"{API_BASE}/cases/filter-options",
            params={
                "machine_id": str(first_machine.id),
                "search": "cascade-first",
                "execution_id": "cascade-first-execution",
                "campaign": "campaign-a",
                "simulation_type": CaseSimulationType.PRODUCTION.value,
            },
        ).json()
        assert execution_facets["hpcUsernames"] == ["alpha"]
        assert execution_facets["statuses"] == [ExecutionStatus.CREATED.value]
        # Search and execution filters keep only the matching campaign.
        assert execution_facets["campaigns"] == ["campaign-a"]

    @pytest.mark.parametrize(
        ("now", "cutoff"),
        [
            (
                datetime(2026, 11, 4, 12, tzinfo=timezone.utc),
                datetime(2026, 5, 4, 12, tzinfo=timezone.utc),
            ),
            (
                datetime(2026, 8, 31, 12, tzinfo=timezone.utc),
                datetime(2026, 2, 28, 12, tzinfo=timezone.utc),
            ),
            (
                datetime(2024, 8, 31, 12, tzinfo=timezone.utc),
                datetime(2024, 2, 29, 12, tzinfo=timezone.utc),
            ),
        ],
    )
    def test_recent_execution_filters_before_pagination(
        self, client, db: Session, normal_user_sync, admin_user_sync, now, cutoff
    ):
        machine = db.query(Machine).first()
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        cases = {}
        executions = []
        scenarios = [
            ("boundary", ExecutionStatus.COMPLETED, cutoff, None),
            (
                "end-fallback",
                ExecutionStatus.COMPLETED,
                cutoff - timedelta(days=1),
                cutoff,
            ),
            (
                "old",
                ExecutionStatus.COMPLETED,
                cutoff - timedelta(microseconds=1),
                None,
            ),
            ("missing", ExecutionStatus.COMPLETED, None, None),
            ("newer", ExecutionStatus.COMPLETED, now, None),
            *[
                (status.value, status, now, now)
                for status in ExecutionStatus
                if status != ExecutionStatus.COMPLETED
            ],
        ]
        for name, execution_status, start, end in scenarios:
            case = _create_case(db, name)
            case.simulation_type = CaseSimulationType.PRODUCTION
            cases[name] = case
            execution = _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=admin_user_sync["id"],
                execution_id=name,
                execution_status=execution_status,
            )
            execution.run_start_date = start
            execution.run_end_date = end
            executions.append(execution)
        development = _create_case(db, "development")
        development.simulation_type = CaseSimulationType.DEVELOPMENT
        execution = _create_execution_record(
            db,
            case=development,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="development",
            execution_status=ExecutionStatus.COMPLETED,
        )
        execution.run_end_date = now
        # A newer undated run must not hide a dated completed run.
        _create_execution_record(
            db,
            case=cases["boundary"],
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="boundary-undated",
            execution_status=ExecutionStatus.COMPLETED,
        )
        # An older completed run must not move a recently active case into past.
        older_run = _create_execution_record(
            db,
            case=cases["newer"],
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="newer-older-run",
            execution_status=ExecutionStatus.COMPLETED,
        )
        older_run.run_end_date = cutoff - timedelta(days=30)
        db.commit()

        params = {
            "simulation_type": "production",
            "recent_execution": True,
            "sort_by": "latest_run_activity",
            "page_size": 1,
        }
        expected = [
            "newer",
            *sorted(["boundary", "end-fallback"], key=lambda name: cases[name].id),
        ]
        with patch("app.features.catalog.api.cases.datetime") as clock:
            clock.now.return_value = now
            pages = [
                client.get(f"{API_BASE}/cases", params={**params, "page": page}).json()
                for page in range(1, 5)
            ]
            assert [page["total"] for page in pages] == [3] * 4
            assert [
                item["name"] for page in pages for item in page["items"]
            ] == expected
            for case in cases.values():
                case.updated_at = now + timedelta(days=1)
            for execution in executions:
                execution.created_at = now + timedelta(days=1)
                execution.updated_at = now + timedelta(days=1)
            db.commit()
            refreshed = client.get(f"{API_BASE}/cases", params=params).json()
            assert refreshed["total"] == 3
            assert refreshed["items"][0]["id"] == pages[0]["items"][0]["id"]
            assert (
                refreshed["items"][0]["latestExecution"]
                == pages[0]["items"][0]["latestExecution"]
            )
            past = client.get(
                f"{API_BASE}/cases",
                params={"simulation_type": "production", "past_execution": True},
            ).json()
            assert past["total"] == 1
            assert [item["name"] for item in past["items"]] == ["old"]
            unfiltered = client.get(
                f"{API_BASE}/cases", params={"simulation_type": "production"}
            ).json()
            assert unfiltered["total"] == len(scenarios)
            assert "old" in {item["name"] for item in unfiltered["items"]}
            assert "missing" in {item["name"] for item in unfiltered["items"]}

    def test_overview_is_fixed_size_and_stable_without_dates(self, client, db: Session):
        cases = [_create_case(db, f"overview-{index}") for index in range(7)]
        for index, case in enumerate(cases):
            case.updated_at = datetime(2026, 1, index + 1, tzinfo=timezone.utc)
        db.commit()

        data = client.get(f"{API_BASE}/cases/overview").json()
        assert data["totalCases"] == 7
        assert data["totalExecutions"] == 0
        assert data["latestSubmission"] is None
        assert data["machineCounts"] == {str(cases[0].machine_id): 7}
        assert [item["name"] for item in data["recentCases"]] == [
            case.name for case in sorted(cases, key=lambda case: case.id)[:6]
        ]
        assert all(item["latestExecution"] is None for item in data["recentCases"])
        assert all(item["hasDiagnostics"] is False for item in data["recentCases"])

    def test_overview_orders_by_latest_execution_activity(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        active_case = _create_case(db, "old-case-with-new-run")
        inactive_case = _create_case(db, "newer-inactive-case")
        active_case.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        inactive_case.updated_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        execution = _create_execution_record(
            db,
            case=active_case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="new-activity",
            execution_status=ExecutionStatus.COMPLETED,
            created_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
        )
        execution.run_start_date = datetime(2025, 1, 1, tzinfo=timezone.utc)
        execution.run_end_date = datetime(2025, 1, 2, tzinfo=timezone.utc)
        db.commit()

        data = client.get(f"{API_BASE}/cases/overview").json()

        assert [item["name"] for item in data["recentCases"][:2]] == [
            "old-case-with-new-run",
            "newer-inactive-case",
        ]
        assert data["recentCases"][0]["updatedAt"] == "2026-01-01T00:00:00Z"
        assert (
            data["recentCases"][0]["latestExecution"]["runEndDate"]
            == "2025-01-02T00:00:00Z"
        )
        execution.created_at = datetime(2030, 1, 1, tzinfo=timezone.utc)
        execution.updated_at = datetime(2030, 1, 1, tzinfo=timezone.utc)
        inactive_case.updated_at = datetime(2030, 1, 1, tzinfo=timezone.utc)
        db.commit()
        refreshed = client.get(f"{API_BASE}/cases/overview").json()
        assert [item["id"] for item in refreshed["recentCases"]] == [
            item["id"] for item in data["recentCases"]
        ]
        assert (
            refreshed["recentCases"][0]["latestExecution"]
            == data["recentCases"][0]["latestExecution"]
        )

    def test_has_diagnostics_lists_only_cases_with_diagnostic_links(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        with_diagnostic = _create_case(db, "with_diagnostic")
        with_other_link = _create_case(db, "with_other_link")
        _create_case(db, "without_links")
        # Execution-owned diagnostic links do not count; only case-level ones do.
        execution = _create_execution_record(
            db,
            case=with_other_link,
            ingestion_id=_create_ingestion(
                db, with_other_link.machine_id, normal_user_sync["id"]
            ).id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
        )
        db.add_all(
            [
                ExternalLink(
                    execution_id=execution.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/execution-diagnostic",
                ),
                ExternalLink(
                    case_id=with_diagnostic.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/diagnostic-a",
                ),
                ExternalLink(
                    case_id=with_diagnostic.id,
                    kind=ExternalLinkKind.DIAGNOSTIC,
                    url="https://example.com/diagnostic-b",
                ),
                ExternalLink(
                    case_id=with_other_link.id,
                    kind=ExternalLinkKind.DOCS,
                    url="https://example.com/docs",
                ),
            ]
        )
        db.commit()

        everything = client.get(f"{API_BASE}/cases", params={"page_size": 100}).json()
        filtered = client.get(
            f"{API_BASE}/cases",
            params={"has_diagnostics": True, "page_size": 1, "sort_by": "name"},
        ).json()

        assert {"with_other_link", "without_links"} <= {
            item["name"] for item in everything["items"]
        }
        assert {
            item["name"]: item["hasDiagnostics"] for item in everything["items"]
        } == {
            "with_diagnostic": True,
            "with_other_link": False,
            "without_links": False,
        }
        assert filtered["total"] == 1
        assert [item["name"] for item in filtered["items"]] == ["with_diagnostic"]

    def test_execution_count_bounds_filter_before_pagination(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        counts = {"none": 0, "one": 1, "two": 2, "three": 3}
        for name, count in counts.items():
            case = _create_case(db, f"count-{name}")
            for index in range(count):
                _create_execution_record(
                    db,
                    case=case,
                    ingestion_id=ingestion.id,
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    execution_id=f"count-{name}-{index}",
                )
        db.commit()

        def names(**params) -> tuple[int, list[str]]:
            data = client.get(
                f"{API_BASE}/cases",
                params={"sort_by": "execution_count", "sort_order": "asc", **params},
            ).json()
            return data["total"], [item["name"] for item in data["items"]]

        assert names(min_executions=2) == (2, ["count-two", "count-three"])
        assert names(max_executions=1) == (2, ["count-none", "count-one"])
        assert names(min_executions=1, max_executions=2) == (
            2,
            ["count-one", "count-two"],
        )
        # Totals count every match, not just the requested page.
        assert names(min_executions=1, page_size=1) == (3, ["count-one"])
        assert names(min_executions=3, max_executions=1) == (0, [])
        assert names() == (4, ["count-none", "count-one", "count-two", "count-three"])

        rejected = client.get(f"{API_BASE}/cases", params={"min_executions": -1})
        assert rejected.status_code == 422

    def test_execution_count_bounds_narrow_filter_options(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        ingestion = _create_ingestion(db, machine.id, normal_user_sync["id"])
        for name, count, campaign in (("busy", 3, "kept"), ("once", 1, "dropped")):
            case = _create_case(db, f"facet-{name}")
            case.case_group = f"group-{name}"
            for index in range(count):
                _create_execution_record(
                    db,
                    case=case,
                    ingestion_id=ingestion.id,
                    created_by=normal_user_sync["id"],
                    last_updated_by=admin_user_sync["id"],
                    execution_id=f"facet-{name}-{index}",
                    campaign=campaign,
                )
        db.commit()

        facets = client.get(
            f"{API_BASE}/cases/filter-options", params={"min_executions": 2}
        ).json()
        # Options from cases the bounds exclude would lead to an empty list.
        assert facets["caseGroups"] == ["group-busy"]
        assert facets["campaigns"] == ["kept"]
        unbounded = client.get(f"{API_BASE}/cases/filter-options").json()
        assert set(unbounded["caseGroups"]) >= {"group-busy", "group-once"}


class TestListCaseNames:
    def test_endpoint_returns_empty_list(self, client):
        res = client.get(f"{API_BASE}/cases/names")
        assert res.status_code == 200
        assert res.json() == []

    def test_endpoint_returns_case_names_sorted_alphabetically(
        self, client, db: Session
    ):
        _create_case(db, "zeta_case")
        _create_case(db, "alpha_case")
        _create_case(db, "beta_case")
        db.commit()

        res = client.get(f"{API_BASE}/cases/names")
        assert res.status_code == 200
        assert res.json() == ["alpha_case", "beta_case", "zeta_case"]

    def test_endpoint_returns_distinct_case_names_when_name_repeats(
        self, client, db: Session
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        _create_case(db, "dup_case")
        second_machine = Machine(
            name="dup-case-machine",
            site_record=get_or_create_site(db),
            architecture="x86_64",
            scheduler="slurm",
            gpu=False,
        )
        db.add(second_machine)
        db.flush()
        db.add(
            Case(
                name="dup_case",
                machine_id=second_machine.id,
                hpc_username="other-user",
            )
        )
        db.commit()

        res = client.get(f"{API_BASE}/cases/names")
        assert res.status_code == 200
        assert res.json() == ["dup_case"]


class TestGetCase:
    def test_resolve_endpoint_returns_case_by_human_readable_identity(
        self, client, db: Session
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(
            db,
            "test_case_resolve",
            hpc_username="case-resolve-user",
        )
        db.commit()

        response = client.get(
            f"{API_BASE}/cases/resolve",
            params={
                "machine": machine.name,
                "hpc_username": case.hpc_username,
                "case_name": case.name,
            },
        )

        assert response.status_code == 200
        assert response.json()["id"] == str(case.id)

    def test_resolve_endpoint_accepts_machine_alias(self, client, db: Session):
        machine = db.query(Machine).filter(Machine.name == "perlmutter").one_or_none()
        if machine is None:
            pytest.skip("Test database does not include the perlmutter machine.")
        case = _create_case(
            db,
            "test_case_resolve_alias",
            machine_id=machine.id,
            hpc_username="case-resolve-user",
        )
        db.commit()

        response = client.get(
            f"{API_BASE}/cases/resolve",
            params={
                "machine": "pm",
                "hpc_username": case.hpc_username,
                "case_name": case.name,
            },
        )

        assert response.status_code == 200
        assert response.json()["id"] == str(case.id)

    def test_resolve_endpoint_raises_404_for_missing_case(self, client, db: Session):
        machine = db.query(Machine).first()
        assert machine is not None

        response = client.get(
            f"{API_BASE}/cases/resolve",
            params={
                "machine": machine.name,
                "hpc_username": "missing-user",
                "case_name": "missing-case",
            },
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Case not found"}

    def test_resolve_endpoint_raises_404_for_unknown_machine(self, client):
        response = client.get(
            f"{API_BASE}/cases/resolve",
            params={
                "machine": "unknown-machine",
                "hpc_username": "missing-user",
                "case_name": "missing-case",
            },
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Case not found"}

    def test_case_summary_conversion(self, db: Session):
        case = _create_case(db, "summary-conversion-case")
        db.commit()

        result = case_to_summary_out(case)

        assert result.id == case.id
        assert result.name == case.name
        assert result.executions == []

    def test_endpoint_returns_case_detail_with_metadata(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_detail")
        case.hpc_username = "case-user"
        case.description = "Shared case description"
        case.key_features = "Shared key features"
        case.known_issues = "Shared known issues"
        case.notes_markdown = "## Shared notes"
        db.flush()

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_case_detail",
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
            execution_id="case-detail-exec-1",
            case_hash="detail-hash-1",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            status="created",
            simulation_start_date=date(2023, 1, 1),
            compute_type="gpu",
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            ingestion_id=ingestion.id,
        )
        db.add(execution)
        db.flush()
        db.commit()

        res = client.get(f"{API_BASE}/cases/{case.id}")
        assert res.status_code == 200
        data = res.json()
        assert data["name"] == "test_case_detail"
        assert len(data["executions"]) == 1
        assert data["executions"] == data["executions"]
        assert data["machineNames"] == [machine.name]
        assert data["hpcUsernames"] == ["case-user"]
        assert data["description"] == "Shared case description"
        assert data["keyFeatures"] == "Shared key features"
        assert data["knownIssues"] == "Shared known issues"
        assert data["executions"][0]["computeType"] == "gpu"
        assert data["notesMarkdown"] == "## Shared notes"
        assert data["executions"][0]["executionId"] == "case-detail-exec-1"
        assert data["executions"][0]["caseHash"] == "detail-hash-1"
        assert data["executions"][0]["simulationStartDate"] == "2023-01-01"
        assert data["links"] == []
        assert data["artifacts"] == []

    def test_detail_and_list_agree_on_latest_execution_with_tied_dates(
        self, client, db: Session, normal_user_sync
    ):
        case = _create_case(db, "tied-latest-run")
        ingestion = _create_ingestion(db, case.machine_id, normal_user_sync["id"])
        for execution_id in ["run-a", "run-B", "run_a"]:
            execution = _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=normal_user_sync["id"],
                execution_id=execution_id,
                execution_status=ExecutionStatus.COMPLETED,
            )
            execution.run_end_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        db.commit()
        detail = client.get(f"{API_BASE}/cases/{case.id}").json()
        listing = client.get(f"{API_BASE}/cases", params={"name": case.name}).json()
        assert detail["latestExecution"]["executionId"] == "run_a"
        assert detail["latestExecution"] == listing["items"][0]["latestExecution"]

    def test_detail_aggregates_include_executions_beyond_one_page(
        self, client, db: Session, normal_user_sync
    ):
        case = _create_case(db, "all-executions-summary")
        ingestion = _create_ingestion(db, case.machine_id, normal_user_sync["id"])
        for index in range(105):
            execution = _create_execution_record(
                db,
                case=case,
                ingestion_id=ingestion.id,
                created_by=normal_user_sync["id"],
                last_updated_by=normal_user_sync["id"],
                execution_id=f"run-{index:03d}",
                execution_status=ExecutionStatus.COMPLETED,
            )
            execution.case_hash = "hash-one" if index < 104 else "hash-two"
            execution.grid_alias = "grid-one" if index < 104 else "grid-two"
            execution.simulation_start_date = f"{1850 + index:04d}-01-01"
            execution.simulation_end_date = f"{1851 + index:04d}-01-01"
            execution.run_end_date = datetime(
                2026, 1, 1, tzinfo=timezone.utc
            ) + timedelta(days=index)
        db.commit()

        page = client.get(
            f"{API_BASE}/executions", params={"case_id": str(case.id), "page_size": 25}
        )
        assert page.status_code == 200
        assert len(page.json()["items"]) == 25
        response = client.get(f"{API_BASE}/cases/{case.id}")
        assert response.status_code == 200
        detail = response.json()
        assert detail["simulationCoverage"]["years"] == 105
        assert detail["latestExecution"]["executionId"] == "run-104"
        assert detail["sharedConfiguration"]["grid_alias"]["varies"]
        assert len(detail["configurationGroups"]) == 2
        resolved = client.get(
            f"{API_BASE}/cases/resolve",
            params={
                "machine": case.machine.name,
                "hpc_username": case.hpc_username,
                "case_name": case.name,
            },
        )
        assert resolved.status_code == 200
        assert resolved.json()["configurationGroups"] == detail["configurationGroups"]

    def test_endpoint_includes_artifacts_from_multiple_executions(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None
        case = _create_case(db, "test_case_detail_artifacts")
        ingestion = _create_ingestion(
            db,
            machine.id,
            normal_user_sync["id"],
            source_reference="test_case_detail_artifacts",
        )
        first_execution = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="case-detail-artifacts-exec-1",
        )
        second_execution = _create_execution_record(
            db,
            case=case,
            ingestion_id=ingestion.id,
            created_by=normal_user_sync["id"],
            last_updated_by=admin_user_sync["id"],
            execution_id="case-detail-artifacts-exec-2",
        )
        db.add_all(
            [
                Artifact(
                    execution_id=first_execution.id,
                    kind=ArtifactKind.OUTPUT,
                    uri="https://example.com/first-output",
                    label="First output",
                ),
                Artifact(
                    execution_id=first_execution.id,
                    kind=ArtifactKind.ARCHIVE,
                    uri="/archive/first",
                ),
                Artifact(
                    execution_id=second_execution.id,
                    kind=ArtifactKind.OUTPUT,
                    uri="https://example.com/second-output",
                    label="Second output",
                ),
                Artifact(
                    execution_id=second_execution.id,
                    kind=ArtifactKind.RUN_SCRIPT,
                    uri="/scripts/second-run",
                ),
            ]
        )
        db.commit()

        response = client.get(f"{API_BASE}/cases/{case.id}")

        assert response.status_code == 200
        artifacts_by_uri = {
            artifact["uri"]: artifact for artifact in response.json()["artifacts"]
        }
        assert len(artifacts_by_uri) == 4
        first_output = artifacts_by_uri["https://example.com/first-output"]
        assert first_output["kind"] == "output"
        assert first_output["label"] == "First output"
        assert first_output["executionUuid"] == str(first_execution.id)
        assert first_output["executionId"] == "case-detail-artifacts-exec-1"
        second_output = artifacts_by_uri["https://example.com/second-output"]
        assert second_output["kind"] == "output"
        assert second_output["label"] == "Second output"
        assert second_output["executionUuid"] == str(second_execution.id)
        assert second_output["executionId"] == "case-detail-artifacts-exec-2"
        assert artifacts_by_uri["/archive/first"]["kind"] == "archive"
        assert artifacts_by_uri["/scripts/second-run"]["kind"] == "run_script"

    def test_endpoint_includes_case_level_diagnostic_links(
        self, client, db: Session, normal_user_sync, admin_user_sync
    ):
        machine = db.query(Machine).first()
        assert machine is not None

        case = _create_case(db, "test_case_detail_links")

        ingestion = Ingestion(
            source_type=IngestionSourceType.BROWSER_UPLOAD,
            source_reference="test_case_detail_links",
            machine_id=machine.id,
            triggered_by=normal_user_sync["id"],
            status=IngestionStatus.SUCCESS,
            created_count=1,
            duplicate_count=0,
            error_count=0,
        )
        db.add(ingestion)
        db.flush()

        db.add(
            Execution(
                case_id=case.id,
                execution_id="case-detail-links-exec-1",
                case_hash="detail-links-hash-1",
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
        db.flush()
        db.add(
            ExternalLink(
                case_id=case.id,
                kind=ExternalLinkKind.DIAGNOSTIC,
                url="https://example.com/case-diagnostic",
                label="Case diagnostic",
            )
        )
        db.commit()

        res = client.get(f"{API_BASE}/cases/{case.id}")
        assert res.status_code == 200
        data = res.json()
        assert data["links"] == [
            {
                "id": data["links"][0]["id"],
                "kind": "diagnostic",
                "url": "https://example.com/case-diagnostic",
                "label": "Case diagnostic",
                "ownerType": "case",
                "createdAt": data["links"][0]["createdAt"],
                "updatedAt": data["links"][0]["updatedAt"],
            }
        ]

    def test_endpoint_raises_404_if_case_not_found(self, client):
        res = client.get(f"{API_BASE}/cases/{uuid4()}")
        assert res.status_code == 404
        assert res.json() == {"detail": "Case not found"}


class TestUpdateCase:
    def test_case_group_edit_propagates_and_survives_ingestion(
        self, client, db: Session, normal_user_sync
    ):
        case = _create_case(db, "test_case_group_patch")
        case.case_group = "original-group"
        ingestion = _create_ingestion(
            db, case.machine_id, normal_user_sync["id"], source_reference="group-patch"
        )
        executions = []
        for execution_id in ["group-patch-1", "group-patch-2"]:
            execution = Execution(
                case_id=case.id,
                execution_id=execution_id,
                compset_long_name="AQUAPLANET",
                compset_alias="QPC4",
                grid_alias="f19_f19",
                grid_long_name="1.9x2.5",
                initialization_type="startup",
                status=ExecutionStatus.CREATED,
                simulation_start_date=date(2023, 1, 1),
                created_by=normal_user_sync["id"],
                last_updated_by=normal_user_sync["id"],
                ingestion_id=ingestion.id,
            )
            db.add(execution)
            executions.append(execution)
        db.commit()

        response = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={"caseGroup": "  corrected-group  ", "editReason": "Correct grouping"},
        )

        assert response.status_code == 200
        assert response.json()["caseGroup"] == "corrected-group"
        for execution in executions:
            detail = client.get(f"{API_BASE}/executions/{execution.id}")
            assert detail.status_code == 200
            assert detail.json()["caseGroup"] == "corrected-group"
            history = client.get(f"{API_BASE}/executions/{execution.id}/history")
            assert history.status_code == 200
            assert history.json()["total"] == 0

        for resource in ["cases", "executions"]:
            filtered = client.get(
                f"{API_BASE}/{resource}", params={"case_group": "corrected-group"}
            )
            assert filtered.status_code == 200
            assert len(filtered.json()["items"]) == (1 if resource == "cases" else 2)
            assert all(
                item["caseGroup"] == "corrected-group"
                for item in filtered.json()["items"]
            )
            old_group = client.get(
                f"{API_BASE}/{resource}", params={"case_group": "original-group"}
            )
            assert old_group.status_code == 200
            assert old_group.json()["items"] == []
            options = client.get(f"{API_BASE}/{resource}/filter-options")
            assert options.status_code == 200
            assert "corrected-group" in options.json()["caseGroups"]
            assert "original-group" not in options.json()["caseGroups"]

        history = client.get(f"{API_BASE}/cases/{case.id}/history")
        assert history.status_code == 200
        change = history.json()["items"][0]
        assert change["fieldName"] == "case_group"
        assert change["oldValue"] == "original-group"
        assert change["newValue"] == "corrected-group"
        assert change["editor"]["email"] == normal_user_sync["email"]
        assert change["reason"] == "Correct grouping"

        parsed_execution = ParsedExecution(
            execution_dir="/archive/group-patch-3",
            execution_id="group-patch-3",
            case_name=case.name,
            machine=case.machine.name,
            hpc_username=case.hpc_username,
            case_group="original-group",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            simulation_start_date="2023-01-01",
            campaign=None,
            experiment_type=None,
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
            result = ingest_archive(Path("/archive/case.zip"), Path("/archive/out"), db)

        assert result.created_count == 1
        assert result.errors == []
        assert result.executions[0].case_id == case.id
        db.expire_all()
        assert db.get(Case, case.id).case_group == "corrected-group"

    @pytest.mark.parametrize("value", [None, "   "])
    def test_cleared_case_group_can_be_repopulated_by_ingestion(
        self, client, db: Session, value
    ):
        case = _create_case(db, "test_case_group_clear")
        case.case_group = "original-group"
        db.commit()

        response = client.patch(
            f"{API_BASE}/cases/{case.id}", json={"caseGroup": value}
        )

        assert response.status_code == 200
        assert response.json()["caseGroup"] is None
        history = client.get(f"{API_BASE}/cases/{case.id}/history")
        assert history.status_code == 200
        change = history.json()["items"][0]
        assert change["fieldName"] == "case_group"
        assert change["oldValue"] == "original-group"
        assert change["newValue"] is None

        parsed_execution = ParsedExecution(
            execution_dir="/archive/group-clear-new",
            execution_id="group-clear-new",
            case_name=case.name,
            machine=case.machine.name,
            hpc_username=case.hpc_username,
            case_group="ingested-group",
            compset_long_name="AQUAPLANET",
            compset_alias="QPC4",
            grid_alias="f19_f19",
            grid_long_name="1.9x2.5",
            initialization_type="startup",
            simulation_start_date="2023-01-01",
            campaign=None,
            experiment_type=None,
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
            result = ingest_archive(Path("/archive/case.zip"), Path("/archive/out"), db)

        assert result.created_count == 1
        assert result.errors == []
        assert result.executions[0].case_id == case.id
        db.expire_all()
        assert db.get(Case, case.id).case_group == "ingested-group"

    def test_endpoint_updates_case_metadata(
        self, client, db: Session, normal_user_sync
    ):
        case = _create_case(db, "test_case_metadata_patch")
        case.description = "Original case description"
        case.key_features = "Original case features"
        case.known_issues = "Original case issues"
        case.notes_markdown = "Original case notes"
        case.case_group = "unchanged-group"
        original_updated_at = datetime.now(timezone.utc) - timedelta(days=2)
        case.updated_at = original_updated_at
        db.commit()

        payload = {
            "description": "Updated case description",
            "keyFeatures": "Updated case features",
            "notesMarkdown": "Updated case notes",
            "editReason": "Clarify shared case metadata",
        }

        res = client.patch(f"{API_BASE}/cases/{case.id}", json=payload)

        assert res.status_code == 200
        data = res.json()
        assert data["description"] == payload["description"]
        assert data["keyFeatures"] == payload["keyFeatures"]
        assert data["knownIssues"] == "Original case issues"
        assert data["notesMarkdown"] == payload["notesMarkdown"]
        assert data["caseGroup"] == "unchanged-group"
        assert data["updatedAt"] != original_updated_at.isoformat()

        db.expire_all()
        updated_case = db.query(Case).filter(Case.id == case.id).one()
        assert updated_case.description == payload["description"]
        assert updated_case.key_features == payload["keyFeatures"]
        assert updated_case.known_issues == "Original case issues"
        assert updated_case.notes_markdown == payload["notesMarkdown"]
        assert updated_case.updated_at > original_updated_at

        history = (
            db.query(MetadataChange)
            .filter(
                MetadataChange.entity_type == "case",
                MetadataChange.entity_id == case.id,
            )
            .all()
        )
        assert {entry.field_name for entry in history} == {
            "description",
            "key_features",
            "notes_markdown",
        }
        description_change = next(
            entry for entry in history if entry.field_name == "description"
        )
        assert description_change.old_value == "Original case description"
        assert description_change.new_value == "Updated case description"
        assert description_change.editor_id == normal_user_sync["id"]
        assert description_change.reason == "Clarify shared case metadata"

        history_res = client.get(f"{API_BASE}/cases/{case.id}/history")
        assert history_res.status_code == 200
        history_data = history_res.json()["items"]
        assert {entry["fieldName"] for entry in history_data} == {
            "description",
            "key_features",
            "notes_markdown",
        }
        assert {entry["editor"]["email"] for entry in history_data} == {
            normal_user_sync["email"]
        }

    def test_endpoint_sets_and_clears_case_simulation_type(self, client, db: Session):
        case = _create_case(db, "test_case_simulation_type")

        set_response = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={"simulationType": "development", "editReason": "Classified case"},
        )

        assert set_response.status_code == 200
        assert set_response.json()["simulationType"] == "development"
        db.expire_all()
        assert db.get(Case, case.id).simulation_type == "development"

        clear_response = client.patch(
            f"{API_BASE}/cases/{case.id}", json={"simulationType": None}
        )

        assert clear_response.status_code == 200
        assert clear_response.json()["simulationType"] is None
        changes = (
            db.query(MetadataChange)
            .filter(
                MetadataChange.entity_type == "case",
                MetadataChange.entity_id == case.id,
                MetadataChange.field_name == "simulation_type",
            )
            .order_by(MetadataChange.changed_at)
            .all()
        )
        assert [(change.old_value, change.new_value) for change in changes] == [
            (None, "development"),
            ("development", None),
        ]

    def test_endpoint_rejects_execution_only_case_simulation_type(
        self, client, db: Session
    ):
        case = _create_case(db, "test_case_invalid_simulation_type")

        response = client.patch(
            f"{API_BASE}/cases/{case.id}", json={"simulationType": "experimental"}
        )

        assert response.status_code == 422

    def test_endpoint_skips_history_for_unchanged_values(self, client, db: Session):
        case = _create_case(db, "test_case_metadata_noop")
        case.description = "Unchanged"
        case.case_group = "unchanged-group"
        original_updated_at = datetime.now(timezone.utc) - timedelta(days=2)
        case.updated_at = original_updated_at
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "description": "Unchanged",
                "caseGroup": "  unchanged-group  ",
                "editReason": "No effective change",
            },
        )

        assert res.status_code == 200
        db.expire_all()
        unchanged_case = db.get(Case, case.id)
        assert unchanged_case is not None
        assert unchanged_case.updated_at == original_updated_at
        assert (
            db.query(MetadataChange)
            .filter(
                MetadataChange.entity_type == "case",
                MetadataChange.entity_id == case.id,
            )
            .count()
            == 0
        )

    def test_history_returns_empty_page_when_case_has_no_changes(
        self, client, db: Session
    ):
        case = _create_case(db, "test_case_metadata_empty_history")

        history_res = client.get(
            f"{API_BASE}/cases/{case.id}/history",
            params={"page": 2, "page_size": 5},
        )

        assert history_res.status_code == 200
        assert history_res.json() == {
            "items": [],
            "total": 0,
            "page": 2,
            "pageSize": 5,
        }

    def test_history_is_reverse_chronological(self, client, db: Session):
        case = _create_case(db, "test_case_metadata_history_order")
        case.description = "First"
        db.commit()

        first_res = client.patch(
            f"{API_BASE}/cases/{case.id}", json={"description": "Second"}
        )
        second_res = client.patch(
            f"{API_BASE}/cases/{case.id}", json={"description": "Third"}
        )

        assert first_res.status_code == 200
        assert second_res.status_code == 200
        history_res = client.get(f"{API_BASE}/cases/{case.id}/history")
        assert history_res.status_code == 200
        assert [entry["newValue"] for entry in history_res.json()["items"]] == [
            "Third",
            "Second",
        ]

    def test_history_paginates_by_change_event(self, client, db: Session):
        case = _create_case(db, "test_case_metadata_history_pages")
        case.description = "Original description"
        case.key_features = "Original features"
        db.commit()

        first_res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "description": "First description",
                "keyFeatures": "First features",
            },
        )
        second_res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={"description": "Second description"},
        )

        assert first_res.status_code == 200
        assert second_res.status_code == 200
        first_page = client.get(
            f"{API_BASE}/cases/{case.id}/history",
            params={"page": 1, "page_size": 1},
        )
        second_page = client.get(
            f"{API_BASE}/cases/{case.id}/history",
            params={"page": 2, "page_size": 1},
        )

        assert first_page.status_code == 200
        assert first_page.json()["total"] == 2
        assert first_page.json()["page"] == 1
        assert first_page.json()["pageSize"] == 1
        assert len(first_page.json()["items"]) == 1
        assert first_page.json()["items"][0]["newValue"] == "Second description"
        assert second_page.status_code == 200
        assert second_page.json()["total"] == 2
        assert second_page.json()["page"] == 2
        assert second_page.json()["pageSize"] == 1
        assert {entry["fieldName"] for entry in second_page.json()["items"]} == {
            "description",
            "key_features",
        }

    def test_concurrent_updates_form_serial_history_chain(self):
        seed_session = TestingSessionLocal(bind=engine.connect())
        cleanup_session = None
        case_id = None
        editor_id = None

        try:
            editor = User(
                email=f"metadata-concurrent-{uuid4()}@example.com",
                is_active=True,
                is_verified=True,
                role=UserRole.ADMIN,
            )
            seed_session.add(editor)
            seed_session.flush()
            case = _create_case(
                seed_session,
                f"test_case_metadata_concurrent_{uuid4()}",
            )
            case.description = "Initial"
            seed_session.commit()
            case_id = case.id
            editor_id = editor.id
            barrier = Barrier(2)

            def apply_update(value: str) -> None:
                session = TestingSessionLocal(bind=engine.connect())
                try:
                    barrier.wait()
                    update_case(
                        case_id,
                        CaseUpdate(description=value),
                        session,
                        User(
                            id=editor_id,
                            email=editor.email,
                            is_active=True,
                            is_verified=True,
                            role=UserRole.ADMIN,
                        ),
                    )
                finally:
                    session.close()

            with ThreadPoolExecutor(max_workers=2) as executor:
                list(executor.map(apply_update, ["First", "Second"]))

            cleanup_session = TestingSessionLocal(bind=engine.connect())
            history = (
                cleanup_session.query(MetadataChange)
                .filter(
                    MetadataChange.entity_type == "case",
                    MetadataChange.entity_id == case_id,
                )
                .order_by(MetadataChange.changed_at, MetadataChange.id)
                .all()
            )
            current_case = cleanup_session.get(Case, case_id)

            assert current_case is not None
            assert len(history) == 2
            assert history[0].old_value == "Initial"
            assert history[1].old_value == history[0].new_value
            assert history[1].new_value == current_case.description
        finally:
            seed_session.close()
            if cleanup_session is None:
                cleanup_session = TestingSessionLocal(bind=engine.connect())
            if case_id is not None:
                cleanup_session.execute(
                    delete(MetadataChange).where(
                        MetadataChange.entity_type == "case",
                        MetadataChange.entity_id == case_id,
                    )
                )
                cleanup_session.execute(delete(Case).where(Case.id == case_id))
            if editor_id is not None:
                cleanup_session.execute(delete(User).where(User.id == editor_id))
            cleanup_session.commit()
            cleanup_session.close()

    def test_history_returns_404_for_missing_case(self, client):
        res = client.get(f"{API_BASE}/cases/{uuid4()}/history")

        assert res.status_code == 404
        assert res.json() == {"detail": "Case not found"}

    def test_endpoint_adds_case_links(self, client, db: Session):
        case = _create_case(db, "test_case_link_add")
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "links": [
                    {
                        "kind": "docs",
                        "url": "https://example.com/case-docs",
                        "label": "Case docs",
                    },
                    {
                        "kind": "performance",
                        "url": "https://example.com/case-performance",
                        "label": "Case performance",
                    },
                ]
            },
        )

        assert res.status_code == 200
        data = res.json()
        assert {(link["kind"], link["url"]) for link in data["links"]} == {
            ("docs", "https://example.com/case-docs"),
            ("performance", "https://example.com/case-performance"),
        }
        assert {link["ownerType"] for link in data["links"]} == {"case"}

        db.expire_all()
        case_links = (
            db.query(ExternalLink)
            .filter(ExternalLink.case_id == case.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert [(link.kind.value, link.url, link.label) for link in case_links] == [
            ("docs", "https://example.com/case-docs", "Case docs"),
            (
                "performance",
                "https://example.com/case-performance",
                "Case performance",
            ),
        ]

    def test_endpoint_replaces_case_links(self, client, db: Session):
        case = _create_case(db, "test_case_link_replace")
        db.add(
            ExternalLink(
                case_id=case.id,
                kind=ExternalLinkKind.DIAGNOSTIC,
                url="https://example.com/old-diagnostic",
                label="Old diagnostic",
            )
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "links": [
                    {
                        "kind": "other",
                        "url": "https://example.com/new-resource",
                        "label": "New resource",
                    }
                ]
            },
        )

        assert res.status_code == 200
        data = res.json()
        assert [(link["kind"], link["url"]) for link in data["links"]] == [
            ("other", "https://example.com/new-resource")
        ]

        db.expire_all()
        case_links = (
            db.query(ExternalLink)
            .filter(ExternalLink.case_id == case.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert [(link.kind.value, link.url) for link in case_links] == [
            ("other", "https://example.com/new-resource")
        ]

    def test_endpoint_updates_existing_case_link_in_place(self, client, db: Session):
        case = _create_case(db, "test_case_link_update_in_place")
        existing_link = ExternalLink(
            case_id=case.id,
            kind=ExternalLinkKind.DOCS,
            url="https://example.com/case-docs",
            label="Old docs label",
        )
        db.add(existing_link)
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "links": [
                    {
                        "kind": "docs",
                        "url": "https://example.com/case-docs",
                        "label": "Updated docs label",
                    },
                    {
                        "kind": "performance",
                        "url": "https://example.com/case-performance",
                        "label": "Case performance",
                    },
                ]
            },
        )

        assert res.status_code == 200
        data = res.json()
        assert {
            (link["kind"], link["url"], link["label"]) for link in data["links"]
        } == {
            ("docs", "https://example.com/case-docs", "Updated docs label"),
            (
                "performance",
                "https://example.com/case-performance",
                "Case performance",
            ),
        }

        db.expire_all()
        case_links = (
            db.query(ExternalLink)
            .filter(ExternalLink.case_id == case.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert len(case_links) == 2
        assert existing_link.id in {link.id for link in case_links}
        assert [(link.kind.value, link.url, link.label) for link in case_links] == [
            ("docs", "https://example.com/case-docs", "Updated docs label"),
            (
                "performance",
                "https://example.com/case-performance",
                "Case performance",
            ),
        ]

    def test_endpoint_clears_case_links_with_empty_list(self, client, db: Session):
        case = _create_case(db, "test_case_link_clear")
        db.add(
            ExternalLink(
                case_id=case.id,
                kind=ExternalLinkKind.DIAGNOSTIC,
                url="https://example.com/diagnostic",
                label="Diagnostic",
            )
        )
        db.commit()

        res = client.patch(f"{API_BASE}/cases/{case.id}", json={"links": []})

        assert res.status_code == 200
        assert res.json()["links"] == []

        db.expire_all()
        assert (
            db.query(ExternalLink).filter(ExternalLink.case_id == case.id).count() == 0
        )

    def test_endpoint_preserves_case_links_when_links_omitted(
        self, client, db: Session
    ):
        case = _create_case(db, "test_case_link_preserve")
        db.add(
            ExternalLink(
                case_id=case.id,
                kind=ExternalLinkKind.DIAGNOSTIC,
                url="https://example.com/diagnostic",
                label="Diagnostic",
            )
        )
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={"description": "Updated without touching links"},
        )

        assert res.status_code == 200
        assert [(link["kind"], link["url"]) for link in res.json()["links"]] == [
            ("diagnostic", "https://example.com/diagnostic")
        ]

        db.expire_all()
        case_links = (
            db.query(ExternalLink)
            .filter(ExternalLink.case_id == case.id)
            .order_by(ExternalLink.url.asc())
            .all()
        )
        assert [(link.kind.value, link.url) for link in case_links] == [
            ("diagnostic", "https://example.com/diagnostic")
        ]

    def test_endpoint_distinguishes_omitted_null_and_blank_values(
        self, client, db: Session
    ):
        case = _create_case(db, "test_case_metadata_normalization")
        case.description = "Original case description"
        case.key_features = "Original case features"
        case.known_issues = "Original case issues"
        case.notes_markdown = "Original case notes"
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "description": None,
                "knownIssues": "   ",
                "notesMarkdown": "Updated case notes",
            },
        )

        assert res.status_code == 200
        data = res.json()
        assert data["description"] is None
        assert data["keyFeatures"] == "Original case features"
        assert data["knownIssues"] is None
        assert data["notesMarkdown"] == "Updated case notes"

        db.expire_all()
        updated_case = db.query(Case).filter(Case.id == case.id).one()
        assert updated_case.description is None
        assert updated_case.key_features == "Original case features"
        assert updated_case.known_issues is None
        assert updated_case.notes_markdown == "Updated case notes"

    def test_endpoint_rejects_duplicate_case_links(self, client, db: Session):
        case = _create_case(db, "test_case_link_duplicate")
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "links": [
                    {
                        "kind": "docs",
                        "url": "https://example.com/case-docs",
                        "label": "Case docs",
                    },
                    {
                        "kind": "docs",
                        "url": "https://example.com/case-docs",
                        "label": "Duplicate case docs",
                    },
                ]
            },
        )

        assert res.status_code == 422
        assert "Duplicate docs url values are not allowed." in str(res.json()["detail"])

    def test_endpoint_rejects_invalid_case_link_url(self, client, db: Session):
        case = _create_case(db, "test_case_link_invalid_url")
        db.commit()

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={
                "links": [
                    {
                        "kind": "docs",
                        "url": "not-a-url",
                        "label": "Broken docs",
                    }
                ]
            },
        )

        assert res.status_code == 422
        assert "links" in str(res.json()["detail"])

    def test_endpoint_rejects_null_case_links(self, client, db: Session):
        case = _create_case(db, "test_case_link_null")
        db.commit()

        res = client.patch(f"{API_BASE}/cases/{case.id}", json={"links": None})

        assert res.status_code == 422
        assert "Field may be omitted for PATCH requests, but cannot be null." in str(
            res.json()["detail"]
        )

    def test_endpoint_returns_404_when_case_not_found(self, client):
        res = client.patch(
            f"{API_BASE}/cases/{uuid4()}",
            json={"description": "Should fail"},
        )

        assert res.status_code == 404
        assert res.json() == {"detail": "Case not found"}

    def test_endpoint_returns_401_without_authentication(self, client, db: Session):
        case = _create_case(db, "test_case_metadata_unauth")
        db.commit()

        app.dependency_overrides.pop(current_active_user, None)

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={"description": "Should fail"},
        )

        assert res.status_code == 401

    @pytest.mark.parametrize("field", ["description", "caseGroup"])
    def test_plain_user_gets_403_for_patch(
        self, client, db: Session, normal_user_sync, field
    ):
        case = _create_case(db, "test_case_metadata_forbidden")
        db.commit()

        _override_current_user(
            user_id=normal_user_sync["id"],
            email=normal_user_sync["email"],
            role=UserRole.USER,
            has_membership=False,
        )

        res = client.patch(
            f"{API_BASE}/cases/{case.id}",
            json={field: "Should fail"},
        )

        assert res.status_code == 403
        assert "verified E3SM GitHub organization membership" in res.json()["detail"]

    def test_update_case_raises_500_when_reload_fails(self) -> None:
        case_id = uuid4()
        user_id = uuid4()

        payload = CaseUpdate.model_validate({"description": "Updated"})

        user = User(
            id=user_id,
            email="reload-fail@example.com",
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
            has_verified_e3sm_membership=True,
        )

        case = MagicMock()
        case_query = MagicMock()
        filtered_query = case_query.options.return_value.filter.return_value
        filtered_query.with_for_update.return_value.one_or_none.return_value = case
        filtered_query.one_or_none.return_value = None

        db = MagicMock(spec=Session)
        db.query.return_value = case_query

        with patch(
            "app.features.catalog.api.cases.transaction",
            return_value=nullcontext(),
        ):
            with pytest.raises(HTTPException) as exc_info:
                update_case(
                    case_id=case_id,
                    payload=payload,
                    db=db,
                    user=user,
                )

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Failed to load updated case."

    def test_manual_create_returns_generic_execution_payload(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"
        case = _create_case(db, "test_case_first_manual_reference")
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
        }

        res = client.post(f"{API_BASE}/executions", json=payload)
        assert res.status_code == 201
        data = res.json()

        db.refresh(case)
        assert data["caseId"] == str(case.id)
        assert data["caseName"] == case.name
        assert "isReference" not in data
        assert "changeCount" not in data
        assert "runConfigDeltas" not in data

    def test_endpoint_rejects_removed_case_identity_fields(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"
        case = _create_case(db, "test_case_create_matching_hpc")
        db.commit()

        payload = {
            "caseId": str(case.id),
            "executionId": "1081156.251218-200924",
            "compsetLongName": "AQUAPLANET",
            "compsetAlias": "QPC4",
            "gridAlias": "f19_f19",
            "gridLongName": "1.9x2.5",
            "initializationType": "startup",
            "status": "created",
            "simulationStartDate": "2023-01-01T00:00:00Z",
            "machineId": str(machine.id),
            "hpcUsername": "test-user",
        }

        res = client.post(f"{API_BASE}/executions", json=payload)

        assert res.status_code == 422

    def test_same_execution_id_in_different_case_succeeds(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case_one = _create_case(db, "test_case_exec_scope_one")
        case_two = _create_case(db, "test_case_exec_scope_two")
        db.commit()

        payload = {
            "executionId": "1081156.251218-200923",
            "compsetLongName": "AQUAPLANET",
            "compsetAlias": "QPC4",
            "gridAlias": "f19_f19",
            "gridLongName": "1.9x2.5",
            "initializationType": "startup",
            "status": "created",
            "simulationStartDate": "2023-01-01T00:00:00Z",
        }

        first_response = client.post(
            f"{API_BASE}/executions",
            json={**payload, "caseId": str(case_one.id)},
        )
        second_response = client.post(
            f"{API_BASE}/executions",
            json={**payload, "caseId": str(case_two.id)},
        )

        assert first_response.status_code == 201
        assert second_response.status_code == 201
        assert second_response.json()["caseId"] == str(case_two.id)
        assert second_response.json()["executionId"] == payload["executionId"]

    def test_same_execution_id_in_same_case_returns_409(
        self, client, db: Session
    ) -> None:
        machine = db.query(Machine).first()
        assert machine is not None, "No machine found in the database"

        case = _create_case(db, "test_case_exec_scope_conflict")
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
        }

        first_response = client.post(f"{API_BASE}/executions", json=payload)
        second_response = client.post(f"{API_BASE}/executions", json=payload)

        assert first_response.status_code == 201
        assert second_response.status_code == 409
        assert second_response.json()["detail"] == (
            "Constraint violation while writing to the database."
        )

    def test_create_execution_raises_500_when_reload_fails(self) -> None:
        case_id = uuid4()
        machine_id = uuid4()
        user_id = uuid4()

        payload = ExecutionCreate.model_validate(
            {
                "caseId": str(case_id),
                "executionId": "reload-missing-exec-1",
                "compsetLongName": "AQUAPLANET",
                "compsetAlias": "QPC4",
                "gridAlias": "f19_f19",
                "gridLongName": "1.9x2.5",
                "initializationType": "startup",
                "status": "created",
                "simulationStartDate": "2023-01-01T00:00:00Z",
            }
        )

        user = User(
            id=user_id,
            email="reload-fail@example.com",
            is_active=True,
            is_verified=True,
            role=UserRole.USER,
        )

        case = Case(
            id=case_id,
            name="reload_fail_case",
            machine_id=machine_id,
            hpc_username="test-user",
        )

        db = MagicMock(spec=Session)
        case_query = MagicMock()
        case_query.filter.return_value.first.return_value = case

        sim_query = MagicMock()
        sim_query.options.return_value.filter.return_value.one_or_none.return_value = (
            None
        )

        db.query.side_effect = [case_query, sim_query]

        with patch(
            "app.features.catalog.api.cases.transaction", return_value=nullcontext()
        ):
            with pytest.raises(HTTPException) as exc_info:
                create_execution(payload=payload, db=db, user=user)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Failed to load newly created execution."
