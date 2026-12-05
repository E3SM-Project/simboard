from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.features.ingestion.enums import IngestionSourceType, IngestionStatus
from app.features.ingestion.schemas.archive_state import (
    ArchiveCheckpointEntry,
    ArchiveCheckpointsRequest,
)
from app.features.ingestion.schemas.ingest import (
    IngestFromHpcUploadRequest,
    IngestFromPathRequest,
    IngestionRead,
    IngestionResponse,
)


class TestIngestionSchemas:
    @pytest.mark.parametrize(
        "prefix",
        ["", "chrysalis_e3sm_", "compy_e3sm_", "machine_name_project_tag_"],
    )
    def test_archive_checkpoint_accepts_pace_snapshot_formats(
        self, prefix: str
    ) -> None:
        name = f"performance_archive_{prefix}2026_07_15_12_00_00"
        snapshot = ArchiveCheckpointEntry(archive_month="2026-07", snapshot_name=name)

        assert snapshot.snapshot_name == name

    @pytest.mark.parametrize(
        "name",
        [
            "performance_archive_chrysalis_2026_07_15_12_00_00",
            "performance_archive_chrysalis__2026_07_15_12_00_00",
            "performance_archive_chrysalis_e3sm_2026_07_15_12_00",
            "performance_archive_chrysalis_e3sm_2026_07_15_12_00_00_extra",
            "performance_archive_chrysalis/e3sm_2026_07_15_12_00_00",
            "performance_archive_chrysalis\\e3sm_2026_07_15_12_00_00",
            "performance_archive_chrysalis e3sm_2026_07_15_12_00_00",
            "other_performance_archive_chrysalis_e3sm_2026_07_15_12_00_00",
        ],
    )
    def test_archive_checkpoint_rejects_malformed_snapshot_names(
        self, name: str
    ) -> None:
        with pytest.raises(ValidationError):
            ArchiveCheckpointEntry(archive_month="2026-07", snapshot_name=name)

    def test_archive_checkpoints_request_strips_identity(self) -> None:
        snapshot = ArchiveCheckpointEntry(
            archive_month="2026-07",
            snapshot_name="performance_archive_2026_07_15_12_00_00",
        )

        payload = ArchiveCheckpointsRequest(
            machine_name=" perlmutter ",
            archive_name=" OLD_PERF ",
            snapshots=[snapshot],
        )

        assert payload.machine_name == "perlmutter"
        assert payload.archive_name == "OLD_PERF"
        assert payload.snapshots == [snapshot]

    @pytest.mark.parametrize("field", ["machine_name", "archive_name"])
    def test_archive_checkpoints_request_rejects_blank_identity(
        self, field: str
    ) -> None:
        payload = {
            "machine_name": "perlmutter",
            "archive_name": "OLD_PERF",
            "snapshots": [
                {
                    "archive_month": "2026-07",
                    "snapshot_name": "performance_archive_2026_07_15_12_00_00",
                }
            ],
        }
        payload[field] = "   "

        with pytest.raises(
            ValidationError, match="Checkpoint identity must not be blank"
        ):
            ArchiveCheckpointsRequest.model_validate(payload)

    def test_ingest_archive_request_valid(self) -> None:
        payload = IngestFromPathRequest(
            archive_path="/tmp/archive.zip",
            machine_name="chrysalis",
            processed_execution_ids=["101.1-1"],
        )

        assert payload.archive_path == "/tmp/archive.zip"
        assert payload.machine_name == "chrysalis"
        assert payload.processed_execution_ids == ["101.1-1"]
        assert payload.selected_execution_ids is None

    @pytest.mark.parametrize("selected_ids", [None, ["101.1-1"]])
    def test_path_request_accepts_optional_execution_selection(self, selected_ids):
        payload = IngestFromPathRequest(
            archive_path="/tmp/case",
            machine_name="perlmutter",
            selected_execution_ids=selected_ids,
        )

        assert payload.selected_execution_ids == selected_ids

    def test_path_request_rejects_empty_execution_selection(self):
        with pytest.raises(ValidationError):
            IngestFromPathRequest(
                archive_path="/tmp/case",
                machine_name="perlmutter",
                selected_execution_ids=[],
            )

    def test_ingest_archive_request_missing_fields(self) -> None:
        with pytest.raises(ValidationError):
            IngestFromPathRequest()  # type: ignore[call-arg]

    def test_ingest_hpc_upload_request_valid(self) -> None:
        payload = IngestFromHpcUploadRequest(
            machine_name="chrysalis",
            case_path="/lcrc/group/e3sm/case_a",
            processed_execution_ids=["101.1-1"],
        )

        assert payload.machine_name == "chrysalis"
        assert payload.case_path == "/lcrc/group/e3sm/case_a"
        assert payload.processed_execution_ids == ["101.1-1"]

    def test_ingest_hpc_upload_request_requires_case_path_and_execution_ids(
        self,
    ) -> None:
        with pytest.raises(ValidationError):
            IngestFromHpcUploadRequest(
                machine_name="chrysalis",
                case_path="",
                processed_execution_ids=[],
            )

    def test_ingest_archive_response_valid(self) -> None:
        payload = IngestionResponse(
            created_count=1, duplicate_count=0, executions=[], errors=[]
        )

        assert payload.created_count == 1
        assert payload.duplicate_count == 0
        assert payload.executions == []
        assert payload.errors == []


class TestIngestionStatus:
    def test_status_enum_values(self) -> None:
        assert IngestionStatus.SUCCESS.value == "success"
        assert IngestionStatus.PARTIAL.value == "partial"
        assert IngestionStatus.FAILED.value == "failed"

    def test_status_enum_membership(self) -> None:
        assert "success" in [s.value for s in IngestionStatus]
        assert "partial" in [s.value for s in IngestionStatus]
        assert "failed" in [s.value for s in IngestionStatus]


class TestIngestionRead:
    def test_ingestion_read_valid(self) -> None:
        ingestion_id = uuid4()
        user_id = uuid4()
        machine_id = uuid4()
        now = datetime.now(timezone.utc)

        payload = IngestionRead(
            id=ingestion_id,
            sourceType=IngestionSourceType.HPC_UPLOAD.value,
            sourceReference="test.tar.gz",
            machine_id=machine_id,
            triggeredBy=user_id,
            createdAt=now,
            status=IngestionStatus.SUCCESS.value,
            createdCount=5,
            duplicateCount=2,
            errorCount=0,
            archiveSha256="abc123def456",
        )

        assert payload.id == ingestion_id
        assert payload.sourceType == "hpc_upload"
        assert payload.sourceReference == "test.tar.gz"
        assert payload.machine_id == machine_id
        assert payload.triggeredBy == user_id
        assert payload.createdAt == now
        assert payload.status == "success"
        assert payload.createdCount == 5
        assert payload.duplicateCount == 2
        assert payload.errorCount == 0
        assert payload.archiveSha256 == "abc123def456"

    def test_ingestion_read_optional_sha256(self) -> None:
        ingestion_id = uuid4()
        user_id = uuid4()
        machine_id = uuid4()
        now = datetime.now(timezone.utc)

        payload = IngestionRead(
            id=ingestion_id,
            sourceType=IngestionSourceType.HPC_PATH.value,
            sourceReference="/tmp/archive.zip",
            machine_id=machine_id,
            triggeredBy=user_id,
            createdAt=now,
            status=IngestionStatus.PARTIAL.value,
            createdCount=3,
            duplicateCount=1,
            errorCount=2,
            archiveSha256=None,
        )

        assert payload.archiveSha256 is None

    def test_ingestion_read_missing_required_fields(self) -> None:
        with pytest.raises(ValidationError):
            IngestionRead(  # type: ignore[call-arg]
                sourceType=IngestionSourceType.HPC_UPLOAD.value,
                sourceReference="test.tar.gz",
            )
