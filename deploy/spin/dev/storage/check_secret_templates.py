"""Keep filled Kubernetes Secrets out of the Spin template directory."""

import re
from pathlib import Path

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode

_PUBLIC_KEYS = frozenset(
    """
    ARCHIVE_YEAR_START COOKIE_HTTPONLY COOKIE_MAX_AGE COOKIE_NAME COOKIE_SAMESITE
    COOKIE_SECURE DOMAIN_URL DRY_RUN DRY_RUN_USE_REMOTE_STATE ENV ENVIRONMENT
    FRONTEND_AUTH_REDIRECT_URL FRONTEND_ORIGIN FRONTEND_ORIGINS GITHUB_REDIRECT_URL
    MACHINE_NAME OLD_PERF_ARCHIVE_ROOT OLD_PERF_SOURCE_ROOT PERF_ARCHIVE_ROOT
    PERF_SOURCE_ROOT PGDATA PGTZ PORT POSTGRES_DB POSTGRES_PORT POSTGRES_SERVER
    POSTGRES_USER SCAN_MODE SIMBOARD_API_BASE_URL SIMBOARD_INGESTION_LOG_LEVEL
    SIMBOARD_JOB_ID SIMBOARD_JOB_SCAN_MODE
    """.split()
)
_URL_USERINFO = re.compile(r"//[^/\s,?#]+@")


def main() -> int:
    """Check the templates without printing any YAML contents."""
    storage = Path(__file__).parent
    directory = storage / "secrets"
    if directory.is_symlink() or not directory.is_dir():
        print("Expected a local Spin Secret template directory")
        return 1

    failed = False
    for path in sorted(storage.iterdir()):
        if (
            path.suffix in {".yaml", ".yml"}
            and path.name != "db-simboard-pvc.export.yaml"
        ):
            print("Unexpected YAML in Spin storage; keep filled copies outside Git")
            failed = True
    for path in sorted(directory.iterdir()):
        try:
            _check_template(path)
        except (OSError, UnicodeError, yaml.YAMLError):
            print(f"{path.name}: could not read a single valid YAML document")
            failed = True
        except ValueError as exc:
            print(f"{path.name}: {exc}")
            failed = True

    return int(failed)


def _check_template(path: Path) -> None:
    suffix = ".template.yaml"
    if path.is_symlink() or not path.is_file() or not path.name.endswith(suffix):
        raise ValueError(
            "only .template.yaml files belong here; keep filled copies outside Git"
        )

    document = _mapping(
        yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    )
    if set(document) != {"apiVersion", "kind", "metadata", "type", "stringData"}:
        raise ValueError("expected an Opaque Secret template with stringData only")
    if (
        _text(document["apiVersion"]),
        _text(document["kind"]),
        _text(document["type"]),
    ) != (
        "v1",
        "Secret",
        "Opaque",
    ):
        raise ValueError("expected an Opaque v1 Secret template")
    metadata = _mapping(document["metadata"])
    if set(metadata) != {"name"} or _text(metadata["name"]) != path.name.removesuffix(
        suffix
    ):
        raise ValueError(
            "metadata must contain only the Secret name matching the filename"
        )
    for key, node in _mapping(document["stringData"]).items():
        value = _text(node)
        if value and key not in _PUBLIC_KEYS:
            raise ValueError(
                "credential or unapproved field is populated; keep it blank in Git"
            )
        if _URL_USERINFO.search(value):
            raise ValueError(
                "URL contains credentials; do not include them in the template"
            )


def _mapping(node: Node | None) -> dict[str, Node]:
    if not isinstance(node, MappingNode) or node.tag != "tag:yaml.org,2002:map":
        raise ValueError("expected a plain YAML mapping")
    result: dict[str, Node] = {}
    for key_node, value_node in node.value:
        key = _text(key_node)
        if key in result:
            raise ValueError("duplicate YAML key")
        result[key] = value_node

    return result


def _text(node: Node) -> str:
    if not isinstance(node, ScalarNode) or node.tag != "tag:yaml.org,2002:str":
        raise ValueError("expected a YAML string; quote template values")

    return node.value


if __name__ == "__main__":
    raise SystemExit(main())
