"""Choosing a case's quick-look plots from one E3SM Diags run."""

import threading
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.api.version import API_BASE
from app.features.catalog.enums import ExternalLinkKind
from app.features.catalog.models import Case, ExternalLink
from app.features.diagnostics import highlights
from app.features.diagnostics.archive import ABSENT, FAILED, FetchResult
from app.features.diagnostics.discovery import DiagnosticsRun, Discovery
from app.features.diagnostics.e3sm_diags import parse_set_page
from app.features.diagnostics.highlights import (
    Highlights,
    default_run,
    parse_summaries,
    pick_headlines,
    read_highlights,
)
from app.features.machine.models import Machine

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "diagnostics"
ROOT = (
    "https://web.lcrc.anl.gov/public/e3sm/diagnostic_output/diagnostics_archive"
    "/production/v3.LR/v3.LR.historical_0101"
)
RUN = f"{ROOT}/e3sm_diags/atm_monthly_180x360_aave/model_vs_obs_1985-2014"
VIEWER = f"{RUN}/viewer/"

LAT_LON = (FIXTURES / "e3sm_diags_lat_lon_index.html").read_text()
CMIP6 = """
<tr class="output-row"><td>RMSE, compare to CMIP6 historical</td><td>
<a href="summary-rmse/historical/output.html"
   data-preview="../../viewer/cmip6-comparison-data/cmip6_historical.png">output</a>
</td></tr>
<tr class="output-row"><td>RMSE, compare to CMIP6 amip</td><td>
<a href="summary-rmse/amip/output.html"
   data-preview="../../viewer/cmip6-comparison-data/cmip6_amip.png">output</a>
<a data-preview="../../../elsewhere/cmip6_amip.png">not a summary</a>
</td></tr>
"""


def previews(*paths: str) -> str:
    return "".join(f'<a data-preview="../../{path}">plot</a>' for path in paths)


def run(subsection: str, comparison: str, start: int, end: int) -> DiagnosticsRun:
    return DiagnosticsRun(
        tool="e3sm_diags",
        url=f"{ROOT}/e3sm_diags/{subsection}/{comparison}_{start}-{end}/viewer/",
        subsection=subsection,
        comparison=comparison,  # type: ignore[arg-type]
        start_year=start,
        end_year=end,
    )


def site(pages: dict[str, FetchResult | str]):
    calls: list[str] = []

    def fetch(url: str, _remaining: float = 30.0) -> FetchResult:
        calls.append(url)
        page = pages.get(url, ABSENT)
        return FetchResult(body=page) if isinstance(page, str) else page

    return fetch, calls


@pytest.fixture(autouse=True)
def _clear_cache():
    highlights._cache.clear()
    yield
    highlights._cache.clear()


class TestDefaultRun:
    def test_no_e3sm_diags_run_is_none(self):
        mpas = DiagnosticsRun(tool="mpas_analysis", url=f"{ROOT}/mpas_analysis/x/")
        assert default_run([]) is None
        assert default_run([mpas]) is None

    def test_prefers_observations_on_the_standard_grid(self):
        runs = [
            run("atm_monthly_180x360_aave_mvm", "model_vs_model", 1985, 2014),
            run("AMZ_180x360_aave", "model_vs_obs", 1985, 2014),
            run("ERA5_0.25x0.25_aave", "model_vs_obs", 1985, 2014),
            run("atm_monthly_180x360_aave", "model_vs_obs", 1985, 2014),
        ]
        assert default_run(runs) == runs[3]

    def test_prefers_the_evaluation_window_to_a_projection(self):
        runs = [
            run("atm_monthly_180x360_aave", "model_vs_obs", start, end)
            for start, end in [(2031, 2050), (1995, 2024), (1985, 2014), (2021, 2050)]
        ]
        assert default_run(runs) == runs[2]

    def test_outside_the_window_takes_the_longest_then_latest(self):
        runs = [
            run("atm_monthly_180x360_aave", "model_vs_obs", start, end)
            for start, end in [(1, 50), (401, 500), (101, 200), (451, 500)]
        ]
        assert default_run(runs) == runs[1]

    def test_falls_back_to_model_vs_model(self):
        only = run("atm_monthly_180x360_aave_mvm", "model_vs_model", 1985, 2014)
        assert default_run([only]) == only


class TestPickHeadlines:
    def test_one_annual_map_per_variable_in_display_order(self):
        page = previews(
            "lat_lon/ERA5/ERA5-PSL-ANN-global.png",
            "lat_lon/CERES-EBAF-TOA-v4.1/ceres_ebaf_toa_v4.1-LWCF-ANN-global.png",
            "lat_lon/CERES-EBAF-TOA-v4.1/ceres_ebaf_toa_v4.1-SWCF-ANN-global.png",
            "lat_lon/ERA5/ERA5-U-850-ANN-global.png",
            "lat_lon/GPCP_v3.2/GPCP_v3.2-PRECT-JJA-global.png",
            "lat_lon/GPCP_v3.2/GPCP_v3.2-PRECT-ANN-global.png",
            "lat_lon/GPCP_v2.3/GPCP_v2.3-PRECT-ANN-global.png",
        )
        picked = pick_headlines(parse_set_page(page, "lat_lon"))

        assert [(p.variable, p.title) for p in picked] == [
            ("PRECT", "Precipitation"),
            ("SWCF", "Shortwave cloud forcing"),
            ("LWCF", "Longwave cloud forcing"),
            ("PSL", "Sea level pressure"),
        ]
        prect = picked[0]
        assert prect.path == "lat_lon/GPCP_v3.2/GPCP_v3.2-PRECT-ANN-global.png"
        assert (prect.reference, prect.season, prect.region) == (
            "GPCP_v3.2",
            "ANN",
            "global",
        )
        assert prect.composite

    def test_a_global_map_beats_an_earlier_regional_one(self):
        page = previews(
            "lat_lon/CRU_IPCC/CRU-TREFHT-ANN-land_60S90N.png",
            "lat_lon/ERA5/ERA5-TREFHT-ANN-global.png",
        )
        (picked,) = pick_headlines(parse_set_page(page, "lat_lon"))
        assert picked.reference == "ERA5"

    def test_a_regional_map_is_used_when_it_is_all_there_is(self):
        picked = pick_headlines(parse_set_page(LAT_LON, "lat_lon"))
        assert [(p.variable, p.region) for p in picked] == [
            ("PRECT", "global"),
            ("TREFHT", "land_60S90N"),
        ]


class TestParseSummaries:
    def test_reads_each_experiment_once(self):
        found = parse_summaries(CMIP6 + CMIP6)
        assert [(p.key, p.title, p.path) for p in found] == [
            (
                "cmip6/historical",
                "CMIP6 historical comparison",
                "viewer/cmip6-comparison-data/cmip6_historical.png",
            ),
            (
                "cmip6/amip",
                "CMIP6 AMIP comparison",
                "viewer/cmip6-comparison-data/cmip6_amip.png",
            ),
        ]
        assert not any(p.composite for p in found)

    def test_the_experiment_the_case_names_comes_first(self):
        found = parse_summaries(CMIP6, "v3.NARRM.amip_0101")
        assert [p.key for p in found] == ["cmip6/amip", "cmip6/historical"]

    def test_tolerates_anything(self):
        assert parse_summaries("<a data-preview=") == []


class TestReadHighlights:
    def test_reads_two_pages_and_orders_maps_before_summaries(self):
        fetch, calls = site(
            {f"{VIEWER}lat_lon/index.html": LAT_LON, f"{VIEWER}cmip6/index.html": CMIP6}
        )
        found = read_highlights(VIEWER + "index.html", fetch)

        assert sorted(calls) == [
            f"{VIEWER}cmip6/index.html",
            f"{VIEWER}lat_lon/index.html",
        ]
        assert found.url == VIEWER and found.image_base_url == f"{RUN}/"
        assert [p.key for p in found.plots] == [
            "lat_lon/GPCP_v3.2/PRECT-ANN-global",
            "lat_lon/CRU_IPCC/TREFHT-ANN-land_60S90N",
            "cmip6/historical",
            "cmip6/amip",
        ]
        assert not found.partial and found.error is None

    def test_reads_both_pages_at_the_same_time(self):
        both_started = threading.Barrier(2, timeout=5)

        def fetch(url: str, _remaining: float = 30.0) -> FetchResult:
            # Sequential reads would leave the first one waiting here alone.
            both_started.wait()
            return ABSENT

        assert read_highlights(VIEWER, fetch).error is None
        assert not both_started.broken

    def test_a_run_without_these_pages_is_empty_not_an_error(self):
        fetch, _ = site({})
        found = read_highlights(VIEWER, fetch)
        assert found.plots == () and found.error is None and not found.partial

    def test_one_failed_page_keeps_the_other(self):
        fetch, _ = site(
            {
                f"{VIEWER}lat_lon/index.html": LAT_LON,
                f"{VIEWER}cmip6/index.html": FAILED,
            }
        )
        found = read_highlights(VIEWER, fetch)
        assert len(found.plots) == 2 and found.partial and found.error is None

    def test_an_outage_is_an_error(self):
        fetch, _ = site(
            {f"{VIEWER}lat_lon/index.html": FAILED, f"{VIEWER}cmip6/index.html": FAILED}
        )
        assert read_highlights(VIEWER, fetch).error == "highlights_unavailable"

    def test_refuses_other_hosts_without_fetching(self):
        fetch, calls = site({})
        found = read_highlights("https://evil.example/viewer/", fetch)
        assert found.error == "url_not_allowed" and calls == []

    def test_cache_keeps_partial_reads_briefly_and_skips_errors(self):
        results = {
            "ok": Highlights(VIEWER, RUN),
            "partial": Highlights(VIEWER, RUN, partial=True),
            "bad": Highlights(VIEWER, RUN, error="highlights_unavailable"),
        }
        calls: list[str] = []

        def fake(url, fetch, case_name=""):
            calls.append(url)
            return results[url.split("/")[-3]]

        with (
            patch.object(highlights, "read_highlights", fake),
            patch.object(highlights, "with_http_fetcher", lambda read: read(None)),
            patch.object(highlights._cache, "put", wraps=highlights._cache.put) as put,
        ):
            for name in ("ok", "ok", "partial", "bad", "bad"):
                highlights.read_highlights_cached(f"{ROOT}/{name}/viewer/")

        assert len(calls) == 4
        assert [call.kwargs["ttl_seconds"] for call in put.call_args_list] == [
            None,
            highlights.settings.diagnostics_partial_cache_ttl_seconds,
        ]


def _case(db: Session, links: list[tuple[ExternalLinkKind, str]]) -> Case:
    machine = db.query(Machine).first()
    assert machine is not None
    case = Case(name="v3.LR.historical_0101", machine_id=machine.id, hpc_username="u")
    db.add(case)
    db.flush()
    for kind, url in links:
        db.add(ExternalLink(case_id=case.id, kind=kind, url=url, label="zppy"))
    db.commit()
    return case


class TestCaseDiagnosticsHighlightsEndpoint:
    URL = API_BASE + "/cases/{}/diagnostics/highlights"

    def test_unknown_case_is_404(self, client):
        assert client.get(self.URL.format(uuid4())).status_code == 404

    def test_a_case_without_diagnostics_has_no_run(self, client, db: Session):
        case = _case(db, [(ExternalLinkKind.PERFORMANCE, "https://pace.ornl.gov/1")])
        body = client.get(self.URL.format(case.id)).json()
        assert body == {
            "caseId": str(case.id),
            "run": None,
            "imageBaseUrl": None,
            "imageWidth": None,
            "panels": {},
            "plots": [],
            "partial": False,
            "error": None,
        }

    def test_returns_the_default_runs_plots(self, client, db: Session):
        case = _case(db, [(ExternalLinkKind.DIAGNOSTIC, ROOT)])
        runs = (
            run("atm_monthly_180x360_aave", "model_vs_obs", 1995, 2024),
            run("atm_monthly_180x360_aave", "model_vs_obs", 1985, 2014),
            DiagnosticsRun(tool="mpas_analysis", url=f"{ROOT}/mpas_analysis/x/"),
        )
        fetch, _ = site(
            {f"{VIEWER}lat_lon/index.html": LAT_LON, f"{VIEWER}cmip6/index.html": CMIP6}
        )
        with (
            patch(
                "app.features.diagnostics.api.discover_runs_cached",
                lambda root: Discovery(root, runs),
            ),
            patch(
                "app.features.diagnostics.api.read_highlights_cached",
                lambda url, case_name: read_highlights(url, fetch, case_name),
            ),
        ):
            body = client.get(self.URL.format(case.id)).json()

        assert body["run"]["url"] == VIEWER and body["run"]["startYear"] == 1985
        assert body["imageBaseUrl"] == f"{RUN}/"
        assert body["imageWidth"] == 1275
        assert set(body["panels"]) == {"test", "ref", "diff"}
        assert body["panels"]["test"] == {
            "width": 1050,
            "height": 505,
            "top": 60,
            "left": 165,
        }
        # The case is named "historical", so that comparison leads the summaries.
        assert [plot["key"] for plot in body["plots"]] == [
            "lat_lon/GPCP_v3.2/PRECT-ANN-global",
            "lat_lon/CRU_IPCC/TREFHT-ANN-land_60S90N",
            "cmip6/historical",
            "cmip6/amip",
        ]
        assert body["plots"][0] == {
            "key": "lat_lon/GPCP_v3.2/PRECT-ANN-global",
            "title": "Precipitation",
            "path": "lat_lon/GPCP_v3.2/GPCP_v3.2-PRECT-ANN-global.png",
            "variable": "PRECT",
            "reference": "GPCP_v3.2",
            "season": "ANN",
            "region": "global",
            "composite": True,
        }
        assert body["plots"][2]["composite"] is False
        assert body["partial"] is False

    def test_a_partly_read_archive_marks_the_quick_look_partial(
        self, client, db: Session
    ):
        case = _case(db, [(ExternalLinkKind.DIAGNOSTIC, ROOT)])
        runs = (run("atm_monthly_180x360_aave", "model_vs_obs", 1985, 2014),)
        fetch, _ = site(
            {f"{VIEWER}lat_lon/index.html": LAT_LON, f"{VIEWER}cmip6/index.html": CMIP6}
        )
        with (
            patch(
                "app.features.diagnostics.api.discover_runs_cached",
                lambda root: Discovery(root, runs, partial=True),
            ),
            patch(
                "app.features.diagnostics.api.read_highlights_cached",
                lambda url, case_name: read_highlights(url, fetch, case_name),
            ),
        ):
            body = client.get(self.URL.format(case.id)).json()

        assert body["run"]["url"] == VIEWER and body["plots"]
        assert body["partial"] is True and body["error"] is None

    def test_an_unreadable_archive_is_an_error_not_an_empty_case(
        self, client, db: Session
    ):
        case = _case(db, [(ExternalLinkKind.DIAGNOSTIC, ROOT)])
        with patch(
            "app.features.diagnostics.api.discover_runs_cached",
            lambda root: Discovery(root, (), error="archive_unavailable"),
        ):
            body = client.get(self.URL.format(case.id)).json()
        assert body["run"] is None and body["error"] == "archive_unavailable"
