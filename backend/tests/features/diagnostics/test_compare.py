"""Lining up plots across runs, and the comparison endpoint."""

import threading
import time
from unittest.mock import patch

import pytest

from app.api.version import API_BASE
from app.features.diagnostics import catalog as catalog_module
from app.features.diagnostics.compare import (
    aligned,
    group_plots,
    panels,
    shared_sets,
)
from app.features.diagnostics.e3sm_diags import parse_set_page, plot_from_path
from app.features.diagnostics.plots import Catalog, Plot, PlotSet

LCRC = "https://web.lcrc.anl.gov/public/e3sm/diagnostic_output"
HIST = f"{LCRC}/x/v3.LR.historical/e3sm_diags/a/model_vs_obs_1985-2014/viewer/"
PICTL = f"{LCRC}/x/v3.LR.piControl/e3sm_diags/a/model_vs_obs_1985-2014/viewer/"
# urlsplit raises "Invalid IPv6 URL" for this address.
BAD_URL = "https://[/viewer/"


def e3sm(paths: list[str]) -> PlotSet:
    plots = [plot_from_path(p.split("/")[0], p) for p in paths]
    name = paths[0].split("/")[0]
    return PlotSet(name, name.title(), tuple(p for p in plots if p))


def run(url: str, *sets: PlotSet, error: str | None = None) -> Catalog:
    return Catalog(url, "e3sm_diags", url.removesuffix("viewer/"), sets, error=error)


LAT_LON = [
    "lat_lon/GPCP/GPCP-PRECT-DJF-global.png",
    "lat_lon/GPCP/GPCP-PRECT-ANN-global.png",
    "lat_lon/ERA5/ERA5-U-850-ANN-global.png",
]


class TestSharedSets:
    def test_keeps_only_plots_every_run_has(self):
        a = run(HIST, e3sm(LAT_LON), e3sm(["polar/X/X-PRECT-ANN-polar_N.png"]))
        b = run(PICTL, e3sm(LAT_LON[:2]))

        (shared,) = shared_sets([a, b])
        assert shared.name == "lat_lon"
        assert [p.key for p in shared.plots] == [
            "lat_lon/GPCP/PRECT-DJF-global",
            "lat_lon/GPCP/PRECT-ANN-global",
        ]
        assert shared.missing == 1

    def test_missing_counts_plots_any_run_lacks(self):
        a = run(HIST, e3sm(LAT_LON[:2]))
        b = run(PICTL, e3sm(LAT_LON[1:]))
        (shared,) = shared_sets([a, b])
        assert len(shared.plots) == 1 and shared.missing == 2

    def test_unreadable_runs_are_left_out(self):
        a = run(HIST, e3sm(LAT_LON))
        broken = run(PICTL, error="catalog_unavailable")
        assert len(shared_sets([a, broken])[0].plots) == 3

    def test_a_readable_run_with_no_plots_leaves_nothing_shared(self):
        assert shared_sets([run(HIST, e3sm(LAT_LON)), run(PICTL)]) == []

    def test_nothing_readable_is_nothing_shared(self):
        assert shared_sets([run(HIST, error="x")]) == []


class TestAligned:
    MACV2 = "lat_lon/AOD_550/MACv2-AODVIS-ANN-global.png"
    MERRA2 = "lat_lon/AOD_550/MERRA2_Aerosols-AODVIS-ANN-global.png"
    GPCP = "lat_lon/GPCP/GPCP-PRECT-ANN-global.png"

    def both(self, url: str) -> Catalog:
        html = "".join(
            f'<a data-preview="../../{path}">x</a>'
            for path in (self.MACV2, self.MERRA2, self.GPCP)
        )
        plots = tuple(parse_set_page(html, "lat_lon"))
        return run(url, PlotSet("lat_lon", "Lat_Lon", plots))

    @pytest.mark.parametrize("lone", [MACV2, MERRA2])
    @pytest.mark.parametrize("lone_first", [True, False])
    def test_a_lone_reference_lines_up_with_a_run_that_has_two(self, lone, lone_first):
        one = run(PICTL, e3sm([lone, self.GPCP]))
        catalogs = [one, self.both(HIST)] if lone_first else [self.both(HIST), one]

        (shared,) = shared_sets(aligned(catalogs))
        reference = lone.split("/")[-1].split("-AODVIS")[0]
        assert {p.key for p in shared.plots} == {
            f"lat_lon/AOD_550/{reference}-AODVIS-ANN-global",
            "lat_lon/GPCP/PRECT-ANN-global",
        }
        assert shared.missing == 1
        (aod,) = [g for g in group_plots(shared.plots) if g.title == "AODVIS"]
        assert aod.reference == reference

    def test_runs_with_one_reference_each_keep_the_directory_name(self):
        catalogs = [run(HIST, e3sm([self.MACV2])), run(PICTL, e3sm([self.MACV2]))]
        assert aligned(catalogs) == catalogs
        (shared,) = shared_sets(aligned(catalogs))
        assert [p.key for p in shared.plots] == ["lat_lon/AOD_550/AODVIS-ANN-global"]

    def test_unreadable_and_other_tools_are_left_alone(self):
        broken = run(PICTL, error="catalog_unavailable")
        mpas = Catalog(PICTL, "mpas_analysis", PICTL, (e3sm([self.MACV2]),))
        catalogs = [self.both(HIST), broken, mpas]
        assert aligned(catalogs) == catalogs


def test_groups_order_seasons_and_keep_regions_in_page_order():
    (shared,) = shared_sets([run(HIST, e3sm(LAT_LON))])
    groups = group_plots(shared.plots)

    assert [(g.title, g.reference) for g in groups] == [
        ("PRECT", "GPCP"),
        ("U-850", "ERA5"),
    ]
    assert [p.season for p in groups[0].plots] == ["ANN", "DJF"]


def test_mpas_runs_have_no_panels():
    assert panels("mpas_analysis", "lat_lon") == {}
    assert set(panels("e3sm_diags", "lat_lon")) == {"test", "ref", "diff"}
    assert set(panels("e3sm_diags", "zonal_mean_xy")) == {"test", "diff"}


class TestCompareEndpoint:
    def _post(self, client, catalogs: dict[str, Catalog], body: dict):
        def fake(url, label=""):
            return catalogs[url]

        with patch("app.features.diagnostics.api.read_catalog_cached", fake):
            return client.post(f"{API_BASE}/diagnostics/compare", json=body)

    def test_returns_shared_sets_and_the_first_in_detail(self, client):
        mvm_a = "lat_lon/model_vs_model/v3.LR.piControl-PRECT-ANN-global.png"
        mvm_b = "lat_lon/model_vs_model/v3.LR.amip-PRECT-ANN-global.png"
        catalogs = {HIST: run(HIST, e3sm([mvm_a])), PICTL: run(PICTL, e3sm([mvm_b]))}
        res = self._post(
            client,
            catalogs,
            {"runs": [{"url": HIST, "label": "Historical"}, {"url": PICTL}]},
        )

        assert res.status_code == 200
        body = res.json()
        assert [r["label"] for r in body["runs"]] == ["Historical", ""]
        assert body["runs"][0]["imageBaseUrl"] == HIST.removesuffix("viewer/")
        assert body["sets"] == [
            {"name": "lat_lon", "title": "Lat_Lon", "plotCount": 1, "missing": 0}
        ]
        detail = body["set"]
        assert detail["imageWidth"] == 1275
        assert detail["panels"]["test"] == {
            "width": 1050,
            "height": 505,
            "top": 60,
            "left": 165,
        }
        (group,) = detail["groups"]
        (plot,) = group["plots"]
        assert plot["paths"] == [mvm_a, mvm_b]
        assert plot["references"] == ["v3.LR.piControl", "v3.LR.amip"]

    def test_a_lone_reference_is_compared_with_a_run_that_has_two(self, client):
        macv2 = "lat_lon/AOD_550/MACv2-AODVIS-ANN-global.png"
        merra2 = "lat_lon/AOD_550/MERRA2_Aerosols-AODVIS-ANN-global.png"
        html = f'<a data-preview="{macv2}">a</a><a data-preview="{merra2}">b</a>'
        both = PlotSet("lat_lon", "Lat_Lon", tuple(parse_set_page(html, "lat_lon")))
        catalogs = {HIST: run(HIST, e3sm([macv2])), PICTL: run(PICTL, both)}
        body = self._post(
            client, catalogs, {"runs": [{"url": HIST}, {"url": PICTL}]}
        ).json()

        assert body["sets"][0]["plotCount"] == 1 and body["sets"][0]["missing"] == 1
        (group,) = body["set"]["groups"]
        assert group["reference"] == "MACv2"
        assert group["plots"][0]["paths"] == [macv2, macv2]

    def test_details_the_requested_set(self, client):
        polar = e3sm(["polar/X/X-PRECT-ANN-polar_N.png"])
        catalogs = {HIST: run(HIST, e3sm(LAT_LON), polar)}
        body = self._post(
            client, catalogs, {"runs": [{"url": HIST}], "set": "polar"}
        ).json()
        assert body["set"]["name"] == "polar"
        assert len(body["sets"]) == 2

    def test_all_sets_details_every_shared_set_in_one_response(self, client):
        polar = e3sm(["polar/X/X-PRECT-ANN-polar_N.png"])
        catalogs = {HIST: run(HIST, e3sm(LAT_LON), polar)}
        body = self._post(
            client, catalogs, {"runs": [{"url": HIST}], "allSets": True}
        ).json()
        assert [d["name"] for d in body["details"]] == ["lat_lon", "polar"]
        assert [s["name"] for s in body["sets"]] == ["lat_lon", "polar"]
        assert body["details"][0] == body["set"]
        assert body["details"][1]["groups"][0]["plots"][0]["paths"] == [
            "polar/X/X-PRECT-ANN-polar_N.png"
        ]
        # Without the flag the response is unchanged.
        plain = self._post(client, catalogs, {"runs": [{"url": HIST}]}).json()
        assert plain["details"] is None

    def test_an_unreadable_run_is_reported_and_left_out(self, client):
        catalogs = {
            HIST: run(HIST, e3sm(LAT_LON)),
            PICTL: run(PICTL, error="url_not_allowed"),
        }
        body = self._post(
            client, catalogs, {"runs": [{"url": HIST}, {"url": PICTL}]}
        ).json()
        assert body["runs"][1]["error"] == "url_not_allowed"
        assert body["set"]["groups"][0]["plots"][0]["paths"][1] is None

    @pytest.mark.parametrize(
        "body", [{"runs": []}, {"runs": [{"url": HIST}] * 13}, {"runs": [{"url": ""}]}]
    )
    def test_rejects_bad_requests(self, client, body):
        assert (
            client.post(f"{API_BASE}/diagnostics/compare", json=body).status_code == 422
        )


class TestReadCatalogCached:
    MPAS = f"{LCRC}/ac.x/case/yrs1-10/"

    def setup_method(self):
        catalog_module._cache.clear()

    def teardown_method(self):
        catalog_module._cache.clear()

    def test_dispatches_by_url(self):
        assert catalog_module.read_catalog(
            "https://h.test/x", lambda *_: None
        ).error == ("unrecognized_url")

    def test_partial_reads_are_cached_briefly(self):
        calls = []

        def fake(url, fetch, label=""):
            calls.append(url)
            return Catalog(url, "e3sm_diags", url, partial=True)

        clock = "app.features.diagnostics.archive.time.monotonic"
        ttl = catalog_module.settings.diagnostics_partial_cache_ttl_seconds
        with (
            patch.object(catalog_module, "read_catalog", fake),
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
            patch(clock) as now,
        ):
            now.return_value = 0.0
            catalog_module.read_catalog_cached(HIST)
            now.return_value = ttl - 1
            catalog_module.read_catalog_cached(HIST)
            assert len(calls) == 1
            # Past the short TTL the run is read again, well before a complete
            # read would expire.
            now.return_value = ttl + 1
            catalog_module.read_catalog_cached(HIST)
        assert len(calls) == 2
        assert ttl < catalog_module.settings.diagnostics_cache_ttl_seconds

    def test_errors_are_never_cached(self):
        calls = []

        def fake(url, fetch, label=""):
            calls.append(url)
            return Catalog(url, "e3sm_diags", url, error="catalog_unavailable")

        with (
            patch.object(catalog_module, "read_catalog", fake),
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
        ):
            catalog_module.read_catalog_cached(HIST)
            catalog_module.read_catalog_cached(HIST)
        assert len(calls) == 2

    def test_equivalent_viewer_urls_share_a_cache_entry(self):
        with (
            patch.object(
                catalog_module, "read_catalog", return_value=run(HIST, e3sm(LAT_LON))
            ) as read,
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
        ):
            for url in (HIST, HIST.rstrip("/"), HIST + "index.html"):
                assert catalog_module.read_catalog_cached(url).url == HIST
        read.assert_called_once()

    def test_concurrent_misses_read_the_archive_once(self):
        calls = []
        started = threading.Event()

        def fake(url, fetch, label=""):
            calls.append(url)
            started.set()
            time.sleep(0.2)  # long enough for every caller to arrive
            return run(url, e3sm(LAT_LON))

        with (
            patch.object(catalog_module, "read_catalog", fake),
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
        ):
            first = threading.Thread(
                target=catalog_module.read_catalog_cached, args=(HIST,)
            )
            first.start()
            started.wait(5)
            results = []
            waiters = [
                threading.Thread(
                    target=lambda: results.append(
                        catalog_module.read_catalog_cached(HIST + "index.html")
                    )
                )
                for _ in range(4)
            ]
            for thread in waiters:
                thread.start()
            for thread in [first, *waiters]:
                thread.join(5)
        assert calls == [HIST]
        assert len(results) == 4 and all(r.error is None for r in results)

    def test_mpas_labels_are_part_of_the_key(self):
        calls = []

        def fake(url, fetch, label=""):
            calls.append(label)
            return Catalog(url, "mpas_analysis", url)

        with (
            patch.object(catalog_module, "read_catalog", fake),
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
        ):
            for url, label in (
                (self.MPAS, "!a"),
                (self.MPAS + "index.html", " !a "),
                (self.MPAS.rstrip("/"), "!b"),
                (self.MPAS, "plain"),
                (self.MPAS, "other"),
            ):
                catalog_module.read_catalog_cached(url, label)
        # "!a" read once; the two plain labels share the unlabelled entry.
        assert calls == ["!a", "!b", "plain"]

    def test_malformed_urls_are_unrecognized_without_fetching(self):
        def no_fetch(_read):
            raise AssertionError("fetched a malformed URL")

        with patch.object(catalog_module, "with_http_fetcher", no_fetch):
            assert catalog_module.read_catalog_cached(BAD_URL).error == (
                "unrecognized_url"
            )
        assert (
            catalog_module.read_catalog(BAD_URL, lambda *_: None).error
            == "unrecognized_url"
        )

    def test_a_malformed_url_fails_only_its_run(self, client):
        def fake(url, fetch, label=""):
            return run(url, e3sm(LAT_LON))

        with (
            patch.object(catalog_module, "read_catalog", fake),
            patch.object(catalog_module, "with_http_fetcher", lambda read: read(None)),
        ):
            res = client.post(
                f"{API_BASE}/diagnostics/compare",
                json={"runs": [{"url": HIST}, {"url": BAD_URL}]},
            )
        assert res.status_code == 200
        assert [r["error"] for r in res.json()["runs"]] == [None, "unrecognized_url"]


def test_plot_defaults():
    assert Plot("k", "p", "g", "t", "r").single_panel is False
