from app.features.assistant.orchestrator import is_summary_llm_available
from app.features.catalog.case_summary import summarize_case_executions
from app.features.catalog.enums import (
    ArtifactKind,
    CaseSimulationType,
)
from app.features.catalog.link_utils import merge_execution_and_case_links
from app.features.catalog.models import (
    Case,
    Execution,
    ExternalLink,
)
from app.features.catalog.schemas.case import (
    CaseDetailOut,
    CaseListItemOut,
    CaseSummaryOut,
)
from app.features.catalog.schemas.execution import (
    ExecutionOut,
    ExecutionSummaryCapabilitiesOut,
    ExecutionSummaryOut,
)
from app.features.catalog.schemas.resources import (
    CaseExecutionArtifactOut,
    ExecutionExternalLinkOut,
)
from app.features.catalog.source_directories import select_performance_source_directory


def case_list_item_from_row(row) -> CaseListItemOut:
    """Build a case row, nesting the optional run-derived execution summary."""
    values = row._asdict()
    execution_id = values.pop("latest_execution_id", None)
    status = values.pop("latest_execution_status", None)
    run_start_date = values.pop("latest_run_start_date", None)
    run_end_date = values.pop("latest_run_end_date", None)
    values.pop("latest_run_activity", None)

    if status is not None:
        values["latest_execution"] = {
            "execution_id": execution_id,
            "status": status,
            "run_start_date": run_start_date,
            "run_end_date": run_end_date,
        }

    return CaseListItemOut(**values)


def _build_case_summary(case: Case) -> dict:
    """Build shared summary data for case response schemas."""
    summaries = []
    machine_names = sorted(
        {case.machine.name}
        if case.machine is not None and case.machine.name
        else set(),
        key=lambda name: name.lower(),
    )
    hpc_usernames = sorted(
        {case.hpc_username} if case.hpc_username else set(),
        key=lambda username: username.lower(),
    )

    for execution in case.executions:
        summaries.append(
            ExecutionSummaryOut(
                id=execution.id,
                execution_id=execution.execution_id,
                case_hash=execution.case_hash,
                compute_type=execution.compute_type,
                status=execution.status,
                simulation_start_date=execution.simulation_start_date,
                simulation_end_date=execution.simulation_end_date,
            )
        )

    diagnostics_tiers = sorted(
        {
            CaseSimulationType(path_parts[0])
            for link in case.links
            if link.diagnostic_provenance_state is not None
            and (
                path_parts
                := link.diagnostic_provenance_state.archive_relative_case_path.split(
                    "/"
                )
            )
            and path_parts[0] in {tier.value for tier in CaseSimulationType}
        },
        key=lambda tier: tier.value,
    )

    return {
        "id": case.id,
        "name": case.name,
        "case_group": case.case_group,
        "simulation_type": case.simulation_type,
        "diagnostics_tiers": diagnostics_tiers,
        "executions": summaries,
        "machine_names": machine_names,
        "hpc_usernames": hpc_usernames,
        "links": [_external_link_to_out(link) for link in case.links],
        "created_at": case.created_at,
        "updated_at": case.updated_at,
    }


def case_to_summary_out(case: Case) -> CaseSummaryOut:
    """Convert a Case ORM instance to CaseSummaryOut with nested summaries.

    Parameters
    ----------
    case : Case
        The Case ORM instance to convert.

    Returns
    -------
    CaseSummaryOut
        The corresponding CaseSummaryOut schema instance with nested
        ExecutionSummaryOut
    """
    result = CaseSummaryOut(**_build_case_summary(case))

    return result


def case_to_detail_out(case: Case) -> CaseDetailOut:
    """Convert a Case ORM instance to CaseDetailOut."""
    result = CaseDetailOut(
        **_build_case_summary(case),
        **summarize_case_executions(case.executions),
        artifacts=_case_execution_artifacts(case),
        description=case.description,
        key_features=case.key_features,
        known_issues=case.known_issues,
        notes_markdown=case.notes_markdown,
        source_directories=sorted(
            case.source_directories, key=lambda item: (item.kind, item.path)
        ),
        performance_source_directory=select_performance_source_directory(
            case.source_directories
        ),
    )

    return result


def _case_execution_artifacts(case: Case) -> list[CaseExecutionArtifactOut]:
    """Serialize execution-owned artifacts while retaining their execution identity."""
    artifacts: list[CaseExecutionArtifactOut] = []

    for execution in sorted(
        case.executions,
        key=lambda execution: (execution.execution_id, str(execution.id)),
    ):
        for artifact in sorted(
            execution.artifacts,
            key=lambda artifact: (
                artifact.kind.value,
                artifact.created_at,
                str(artifact.id),
            ),
        ):
            artifacts.append(
                CaseExecutionArtifactOut(
                    id=artifact.id,
                    kind=ArtifactKind(artifact.kind),
                    uri=artifact.uri,
                    label=artifact.label,
                    created_at=artifact.created_at,
                    updated_at=artifact.updated_at,
                    execution_uuid=execution.id,
                    execution_id=execution.execution_id,
                )
            )

    return artifacts


def _external_link_to_out(link: ExternalLink) -> dict:
    owner_type = "execution" if link.execution_id is not None else "case"

    return {
        "id": link.id,
        "kind": link.kind,
        "url": link.url,
        "label": link.label,
        "owner_type": owner_type,
        "created_at": link.created_at,
        "updated_at": link.updated_at,
    }


def execution_to_out(execution: Execution) -> ExecutionOut:
    """Convert an Execution ORM instance to the canonical response schema."""
    case = execution.case
    llm_available = is_summary_llm_available()
    merged_links = merge_execution_and_case_links(execution.links, case.links)
    serialized_links = [
        ExecutionExternalLinkOut.model_validate(
            {
                **_external_link_to_out(link),
                "owner_type": (
                    "execution" if link.execution_id is not None else "case"
                ),
            }
        )
        for link in merged_links
    ]

    return ExecutionOut.model_validate(
        {
            **{
                key: value
                for key, value in execution.__dict__.items()
                if not key.startswith("_")
            },
            "case_name": case.name,
            "case_group": case.case_group,
            "machine_id": case.machine_id,
            "hpc_username": case.hpc_username,
            "machine": case.machine,
            "links": serialized_links,
            "source_directories": sorted(
                execution.source_directories, key=lambda item: (item.kind, item.path)
            ),
            "performance_source_directory": select_performance_source_directory(
                execution.source_directories
            ),
            "summary_capabilities": ExecutionSummaryCapabilitiesOut(
                llm_available=llm_available,
                auto_generate_deterministic_on_load=not llm_available,
            ),
        },
        from_attributes=True,
    )
