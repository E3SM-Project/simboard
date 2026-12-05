from app.features.catalog.models import (
    Artifact,
    Case,
    ExternalLink,
)
from app.features.catalog.schemas.resources import ArtifactCreate, ExternalLinkCreate


def build_artifact_models(artifacts: list[ArtifactCreate]) -> list[Artifact]:
    models: list[Artifact] = []

    for artifact in artifacts:
        artifact_data = artifact.model_dump(by_alias=False, exclude_unset=True)
        artifact_data["uri"] = str(artifact.uri)
        models.append(Artifact(**artifact_data))

    return models


def build_external_link_models(links: list[ExternalLinkCreate]) -> list[ExternalLink]:
    models: list[ExternalLink] = []

    for link in links:
        link_data = link.model_dump(by_alias=False, exclude_unset=True)
        link_data["url"] = str(link.url)
        models.append(ExternalLink(**link_data))

    return models


def replace_case_links(case: Case, links: list[ExternalLinkCreate]) -> None:
    existing_by_key = {(link.kind, link.url): link for link in case.links}
    next_links: list[ExternalLink] = []

    for link in links:
        link_data = link.model_dump(by_alias=False, exclude_unset=True)
        link_data["url"] = str(link.url)
        key = (link_data["kind"], link_data["url"])
        existing = existing_by_key.pop(key, None)

        if existing is not None:
            existing.label = link_data.get("label")
            next_links.append(existing)
            continue

        next_links.append(ExternalLink(**link_data))

    case.links = next_links
