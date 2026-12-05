from typing import Any, Literal

from app.common.schemas.base import CamelOutBaseModel
from app.features.catalog.enums import (
    ExperimentType,
)

KNOWN_EXPERIMENT_TYPES = {e.value for e in ExperimentType}

ComputeType = Literal["cpu", "gpu"]


def _normalize_optional_label(value: str | None) -> str | None:
    if value is None:
        return None

    stripped = value.strip()
    return stripped or None


def _normalize_optional_text(value: Any) -> Any:
    if value is None:
        return None

    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None

    return value


def _normalize_required_resource_value(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        msg = f"{field_name} must be a non-empty string."
        raise ValueError(msg)

    stripped = value.strip()

    if not stripped:
        msg = f"{field_name} must be a non-empty string."
        raise ValueError(msg)

    return stripped


def _validate_unique_resources(items: list[Any], *, value_attr: str) -> list[Any]:
    seen: set[tuple[str, str]] = set()

    for item in items:
        value = getattr(item, value_attr)
        normalized_key = (item.kind.value, str(value))

        if normalized_key in seen:
            msg = f"Duplicate {item.kind.value} {value_attr} values are not allowed."
            raise ValueError(msg)

        seen.add(normalized_key)

    return items


class FilterOptionOut(CamelOutBaseModel):
    """Stable identifier and display label for a catalog filter option."""

    value: str
    label: str
