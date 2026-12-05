import re
import xml.etree.ElementTree as ET
from pathlib import Path

from app.common.model_dates import add_model_date, normalize_model_date
from app.features.catalog.schemas.common import KNOWN_EXPERIMENT_TYPES
from app.features.ingestion.parsers.utils import _open_text


def parse_env_case(env_case_path: str | Path) -> dict[str, str | None]:
    """Parse env_case.xml (plain or gzipped).

    Parameters
    ----------
    env_case_path : str or Path
        Path to the env_case.xml file (plain or .gz)

    Returns
    -------
    dict
        Dictionary with case metadata (values are str or None), including:

        - ``case_name``: Case name (``CASE``)
        - ``case_hash``: Case hash (``CASE_HASH``)
        - ``case_group``: Case group (``CASE_GROUP``)
        - ``machine``: Machine name (``MACH``)
        - ``user``: Real user (``REALUSER``)
        - ``campaign``: Derived campaign identifier from the case name
        - ``experiment_type``: Derived experiment type, constrained to
          KNOWN_EXPERIMENT_TYPES when possible
        - ``compset_long_name``: Required component-set long name (``COMPSET``)
        - ``case_root``: Case root directory (``CASEROOT``)
        - ``source_code_path``: Model source root directory (``SRCROOT``)
    """
    env_case_path = Path(env_case_path)

    case_name = _extract_value_from_file(env_case_path, "CASE")
    case_hash = _extract_value_from_file(env_case_path, "CASE_HASH")
    case_group = _extract_value_from_file(env_case_path, "CASE_GROUP")
    machine = _extract_value_from_file(env_case_path, "MACH")
    user = _extract_value_from_file(env_case_path, "REALUSER")
    compset_long_name = _extract_value_from_file(env_case_path, "COMPSET")
    if compset_long_name is not None:
        compset_long_name = compset_long_name.strip() or None
    case_root = _extract_value_from_file(env_case_path, "CASEROOT")
    source_code_path = (
        _extract_value_from_file(env_case_path, "SRCROOT") or ""
    ).strip()

    # Extract metadata that requires special handling
    campaign, experiment_type = _extract_campaign_and_experiment_type(case_name)

    return {
        "case_name": case_name,
        "case_hash": case_hash,
        "case_group": case_group,
        "machine": machine,
        "user": user,
        "campaign": campaign,
        "experiment_type": experiment_type,
        "compset_long_name": compset_long_name,
        "case_root": case_root,
        "source_code_path": source_code_path or None,
    }


def parse_env_build(env_build_path: str | Path) -> dict[str, str | None]:
    """Parse env_build.xml (plain or gzipped).

    Parameters
    ----------
    env_build_path : str or Path
        Path to the env_build.xml file (plain or .gz)

    Returns
    -------
    dict
        Dictionary with keys 'grid_long_name', 'compiler', 'mpilib',
        and 'cime_output_root' (str or None)
    """
    env_build_path = Path(env_build_path)

    grid_long_name = _extract_value_from_file(env_build_path, "GRID")
    if grid_long_name is not None:
        grid_long_name = grid_long_name.strip() or None
    compiler = _extract_value_from_file(env_build_path, "COMPILER")
    mpilib = _extract_value_from_file(env_build_path, "MPILIB")
    cime_output_root = _extract_value_from_file(env_build_path, "CIME_OUTPUT_ROOT")

    return {
        "grid_long_name": grid_long_name,
        "compiler": compiler,
        "mpilib": mpilib,
        "cime_output_root": cime_output_root,
    }


def parse_env_run(env_run_path: str | Path) -> dict[str, str | None]:
    """Parse env_run.xml (plain or gzipped) to extract runtime settings.

    Parameters
    ----------
    env_run_path : str or Path
        Path to the env_run.xml file (plain or .gz)

    Returns
    -------
    dict
        Dictionary with runtime initialization, simulation date metadata,
        and path-based artifact metadata, including:

        - ``initialization_type``: ``restart`` when ``CONTINUE_RUN`` is TRUE;
          otherwise run type (``RUN_TYPE``)
        - ``simulation_start_date``: Initialization date for non-continuation runs
        - ``simulation_end_date``: Derived end date for non-continuation runs
        - ``output_path``: Run directory path (``RUNDIR``)
        - ``archive_path``: Short-term archive root (``DOUT_S_ROOT``)
        - ``postprocessing_script``: Post-run script command (``POSTRUN_SCRIPT``)
    """
    env_run_path = Path(env_run_path)
    run_type = _extract_value_from_file(env_run_path, "RUN_TYPE")
    run_start_date = _extract_value_from_file(env_run_path, "RUN_STARTDATE")
    run_ref_date = _extract_value_from_file(env_run_path, "RUN_REFDATE")
    continue_run = _extract_value_from_file(env_run_path, "CONTINUE_RUN")
    stop_option = _extract_value_from_file(env_run_path, "STOP_OPTION")
    stop_n = _extract_value_from_file(env_run_path, "STOP_N")
    stop_date = _extract_value_from_file(env_run_path, "STOP_DATE")
    output_path = _extract_value_from_file(env_run_path, "RUNDIR")
    archive_path = _extract_value_from_file(env_run_path, "DOUT_S_ROOT")
    postprocessing_script = _extract_value_from_file(env_run_path, "POSTRUN_SCRIPT")

    is_continuation = bool(continue_run) and continue_run.strip().upper() == "TRUE"

    simulation_start_date = run_ref_date if run_type == "branch" else run_start_date
    simulation_end_date = _calculate_simulation_end_date(
        simulation_start_date,
        stop_option,
        stop_n,
        stop_date,
    )
    # Continuations retain the original initialization date in XML. Their
    # execution interval must come from the coupler clock, not this fallback.
    if is_continuation:
        simulation_start_date = None
        simulation_end_date = None

    return {
        # RUN_TYPE describes only the first execution in a case.
        "initialization_type": "restart" if is_continuation else run_type,
        "simulation_start_date": simulation_start_date,
        "simulation_end_date": simulation_end_date,
        "output_path": output_path,
        "archive_path": archive_path,
        "postprocessing_script": postprocessing_script,
    }


def _extract_value_from_file(path: Path, entry_id: str) -> str | None:
    """Extract the value of a specific entry from an XML file.

    Parameters
    ----------
    path : Path
        Path to the XML file (plain or .gz)
    entry_id : str
        The ID of the entry to extract

    Returns
    -------
    str | None
        The value of the entry, or None if not found
    """
    try:
        text = _open_text(path)
    except (OSError, UnicodeDecodeError):
        return None

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    return _find_entry_value(root, entry_id)


def _find_entry_value(root, entry_id: str) -> str | None:
    """
    Search for <entry id="..." value="..." /> or <entry id="...">text</entry>.

    Parameters
    ----------
    root : Element
        The root element of the XML tree
    entry_id : str
        The ID of the entry to find

    Returns
    -------
    str | None
        The value of the entry, or None if not found
    """
    for entry in root.iter("entry"):
        if entry.attrib.get("id") == entry_id:
            # Prefer value attribute if present
            if "value" in entry.attrib:
                return entry.attrib["value"]

            # Otherwise, use text content if present and non-empty
            if entry.text and entry.text.strip():
                return entry.text.strip()

    return None


def _extract_campaign_and_experiment_type(
    case_name: str | None,
) -> tuple[str | None, str | None]:
    """Extract campaign and experiment type from case name.

    Parameters
    ----------
    case_name : str or None
        The case name to parse.

    Returns
    -------
    tuple of (str or None, str or None)
        campaign and experiment_type values.
    """
    campaign = None
    experiment_type = None

    # Example: v3.LR.historical
    if case_name:
        # Remove trailing instance suffix like _0121
        base = re.sub(r"_\d+$", "", case_name)

        # Only infer campaign for dot-delimited case names.
        # Timing files sometimes use short case names (e.g., e3sm_v1_ne30)
        # that do not encode campaign/experiment type.
        if "." not in base:
            return None, None

        # Campaign is the base case name without the trailing instance suffix
        campaign = base

        # Candidate experiment type = last dot token
        candidate = campaign.split(".")[-1]

        if candidate in KNOWN_EXPERIMENT_TYPES:
            experiment_type = candidate

    return campaign, experiment_type


def _substitute_path_variables(
    path: str | None,
    variables: dict[str, str | None],
) -> str | None:
    """Substitute supported shell-style path variables when values are known."""
    if path is None:
        return None

    pattern = re.compile(
        r"\$(?:{(?P<braced>CIME_OUTPUT_ROOT|CASE)}|(?P<plain>CIME_OUTPUT_ROOT|CASE)\b)"
    )

    def replace(match: re.Match[str]) -> str:
        variable_name = match.group("braced") or match.group("plain")
        value = variables.get(variable_name)
        return value if value is not None else match.group(0)

    return pattern.sub(replace, path)


def _calculate_simulation_end_date(
    simulation_start_date: str | None,
    stop_option: str | None,
    stop_n: str | None,
    stop_date: str | None,
) -> str | None:
    if not stop_option:
        return None

    if stop_option == "date":
        return _parse_stop_date(stop_date)

    if not simulation_start_date:
        return None

    if stop_n is None:
        return None

    try:
        stop_n_int = int(stop_n)
        if stop_option == "ndays":
            return add_model_date(simulation_start_date, days=stop_n_int)
        if stop_option == "nmonths":
            return add_model_date(simulation_start_date, months=stop_n_int)
        if stop_option == "nyears":
            return add_model_date(simulation_start_date, months=stop_n_int * 12)
    except ValueError:
        return None

    return None


def _parse_stop_date(stop_date: str | None) -> str | None:
    if not stop_date:
        return None

    try:
        if not re.fullmatch(r"[0-9]{8}", stop_date):
            return None

        return normalize_model_date(f"{stop_date[:4]}-{stop_date[4:6]}-{stop_date[6:]}")
    except ValueError:
        return None
