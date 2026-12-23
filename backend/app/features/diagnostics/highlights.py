"""Pick the few published plots that summarize a case at a glance.

A case can publish thousands of diagnostics images. Its page shows a short
default set from one E3SM Diags run: annual-mean maps of a few headline
variables, and the run's CMIP6 comparison summaries where it published them.

Only two viewer pages are read (``lat_lon`` and ``cmip6``), at the same time,
so a first view does not wait for the whole catalog.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin

from app.core.config import settings
from app.features.diagnostics import e3sm_diags
from app.features.diagnostics.archive import (
    Budget,
    Fetcher,
    SingleFlight,
    TTLCache,
    is_allowed_url,
    with_http_fetcher,
)
from app.features.diagnostics.discovery import DiagnosticsRun
from app.features.diagnostics.plots import Plot

# The default set, in display order: (E3SM Diags variable, title).
HEADLINE_VARIABLES: tuple[tuple[str, str], ...] = (
    ("PRECT", "Precipitation"),
    ("TREFHT", "Surface air temperature"),
    ("SWCF", "Shortwave cloud forcing"),
    ("LWCF", "Longwave cloud forcing"),
    ("PSL", "Sea level pressure"),
)
HEADLINE_SET = "lat_lon"
HEADLINE_SEASON = "ANN"
HEADLINE_REGION = "global"

SUMMARY_SET = "cmip6"
_SUMMARY_PATH_RE = re.compile(
    r"^viewer/cmip6-comparison-data/cmip6_(?P<experiment>[A-Za-z0-9]+)\.png$"
)
_EXPERIMENT_TITLES = {"amip": "AMIP"}
_PAGES = (HEADLINE_SET, SUMMARY_SET)

# Observations cover this window, and E3SM Diags compares against the CMIP6
# average over it, so a climatology inside it is the one to lead with.
EVALUATION_YEARS = (1985, 2014)
_STANDARD_SUBSECTION = "atm_monthly_180x360_aave"


@dataclass(frozen=True)
class Highlight:
    key: str
    title: str
    path: str
    variable: str | None = None
    reference: str | None = None
    season: str | None = None
    region: str | None = None
    # A test/reference/difference stack; False for a single summary figure.
    composite: bool = True


@dataclass(frozen=True)
class Highlights:
    url: str
    image_base_url: str
    plots: tuple[Highlight, ...] = ()
    partial: bool = False
    error: str | None = None


def default_run(runs: Iterable[DiagnosticsRun]) -> DiagnosticsRun | None:
    """The E3SM Diags run a case's quick look is taken from.

    Observations are preferred to another model, the standard global atmosphere
    grid to regional or other subsections, then the climatology that covers
    most of the evaluation window, the longest one, and the latest.
    """
    candidates = [run for run in runs if run.tool == "e3sm_diags"]
    return min(candidates, key=_rank, default=None)


def _rank(run: DiagnosticsRun) -> tuple[int, int, int, int, int]:
    start, end = run.start_year or 0, run.end_year or 0
    subsection = run.subsection or ""
    if subsection == _STANDARD_SUBSECTION:
        grid = 0
    elif subsection.startswith("atm_"):
        grid = 1
    else:
        grid = 2
    overlap = max(
        0, min(end, EVALUATION_YEARS[1]) - max(start, EVALUATION_YEARS[0]) + 1
    )
    return (
        0 if run.comparison == "model_vs_obs" else 1,
        grid,
        -overlap,
        -(end - start),
        -end,
    )


def pick_headlines(plots: Iterable[Plot]) -> list[Highlight]:
    """One annual-mean map per headline variable, from a ``lat_lon`` page.

    The first one the run published is used, so the run's own reference order
    decides between observation sets; a global map is preferred to a regional.
    """
    annual = [plot for plot in plots if plot.season == HEADLINE_SEASON]
    picked = []
    for variable, title in HEADLINE_VARIABLES:
        matches = [plot for plot in annual if plot.title == variable]
        plot = next(
            (plot for plot in matches if plot.region == HEADLINE_REGION),
            matches[0] if matches else None,
        )
        if plot:
            picked.append(
                Highlight(
                    key=plot.key,
                    title=title,
                    path=plot.path,
                    variable=variable,
                    reference=plot.reference,
                    season=plot.season,
                    region=plot.region,
                )
            )
    return picked


class _PreviewParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.previews: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        preview = dict(attrs).get("data-preview")
        if tag == "a" and preview:
            self.previews.append(preview)


def parse_summaries(html: str, case_name: str = "") -> list[Highlight]:
    """The CMIP6 comparison figures linked from a ``cmip6`` page.

    A run publishes one per CMIP6 experiment; the one named in the case
    (``amip``, ``historical``) is listed first.
    """
    parser = _PreviewParser()
    parser.feed(html)
    found: dict[str, Highlight] = {}
    for preview in parser.previews:
        path = unquote(preview).lstrip("./")
        match = _SUMMARY_PATH_RE.match(path)
        if not match:
            continue
        experiment = match["experiment"]
        found.setdefault(
            path,
            Highlight(
                key=f"{SUMMARY_SET}/{experiment}",
                title=f"CMIP6 {_EXPERIMENT_TITLES.get(experiment, experiment)} comparison",
                path=path,
                reference=f"CMIP6 {experiment}",
                composite=False,
            ),
        )
    name = case_name.lower()
    # Stable: experiments the case does not name keep the page's order.
    return sorted(
        found.values(), key=lambda plot: plot.key.split("/")[1].lower() not in name
    )


def read_highlights(url: str, fetch: Fetcher, case_name: str = "") -> Highlights:
    """Read the quick-look plots of the E3SM Diags run at ``url``."""
    viewer = e3sm_diags.normalize_url(url)
    image_base = urljoin(viewer, "../")
    if not is_allowed_url(viewer):
        return Highlights(viewer, image_base, error="url_not_allowed")

    budget = Budget(len(_PAGES), settings.diagnostics_discovery_deadline_seconds)
    pages = [urljoin(viewer, f"{name}/index.html") for name in _PAGES]
    with ThreadPoolExecutor(max_workers=len(pages)) as pool:
        maps, summaries = pool.map(lambda page: budget.fetch(fetch, page), pages)

    plots: list[Highlight] = []
    if maps and maps.body:
        plots += pick_headlines(e3sm_diags.parse_set_page(maps.body, HEADLINE_SET))
    if summaries and summaries.body:
        plots += parse_summaries(summaries.body, case_name)

    if not plots and budget.failed:
        return Highlights(viewer, image_base, error="highlights_unavailable")
    return Highlights(viewer, image_base, tuple(plots), budget.partial)


_cache: TTLCache[Highlights] = TTLCache()
_in_flight: SingleFlight[Highlights] = SingleFlight()


def read_highlights_cached(url: str, case_name: str = "") -> Highlights:
    """``read_highlights`` over HTTP, cached like a catalog.

    Complete reads are kept for the full cache lifetime and partial ones
    briefly; errors are never cached.
    """
    key = f"{e3sm_diags.normalize_url(url)} {case_name}"
    if cached := _cache.get(key):
        return cached
    return _in_flight.run(key, lambda: _read_and_cache(key, url, case_name))


def _read_and_cache(key: str, url: str, case_name: str) -> Highlights:
    if cached := _cache.get(key):
        return cached
    found = with_http_fetcher(lambda fetch: read_highlights(url, fetch, case_name))
    if found.error is None:
        ttl = settings.diagnostics_partial_cache_ttl_seconds if found.partial else None
        _cache.put(key, found, ttl_seconds=ttl)
    return found
