"""Read any supported run's catalog, choosing the reader from its URL."""

from __future__ import annotations

from urllib.parse import urlsplit

from app.core.config import settings
from app.features.diagnostics import e3sm_diags, mpas_analysis
from app.features.diagnostics.archive import (
    Fetcher,
    SingleFlight,
    TTLCache,
    with_http_fetcher,
)
from app.features.diagnostics.plots import Catalog


def read_catalog(url: str, fetch: Fetcher, label: str = "") -> Catalog:
    if not _is_parseable(url):
        return _unrecognized(url)
    if e3sm_diags.is_viewer_url(url):
        return e3sm_diags.read_catalog(url, fetch)
    if mpas_analysis.is_run_url(url):
        return mpas_analysis.read_catalog(url, fetch, label=label)
    return _unrecognized(url)


_cache: TTLCache[Catalog] = TTLCache()
_in_flight: SingleFlight[Catalog] = SingleFlight()


def read_catalog_cached(url: str, label: str = "") -> Catalog:
    """``read_catalog`` over HTTP, cached and read at most once at a time.

    Complete reads are kept for the full cache lifetime. Partial reads are
    kept briefly, so retries during an outage or a busy spell do not re-crawl
    the run; errors are never cached. A label can rename an MPAS case, so it is
    part of the cache key there.
    """
    if not _is_parseable(url):
        return _unrecognized(url)
    key = url.strip()
    if e3sm_diags.is_viewer_url(key):
        key = e3sm_diags.normalize_url(key)
    elif mpas_analysis.is_run_url(key):
        key = mpas_analysis.normalize_url(key)
        if label.strip().startswith("!"):
            key = f"{key} {label.strip()}"
    if cached := _cache.get(key):
        return cached
    return _in_flight.run(key, lambda: _read_and_cache(key, url, label))


def _read_and_cache(key: str, url: str, label: str) -> Catalog:
    # A caller that waited for another read may find it already cached.
    if cached := _cache.get(key):
        return cached
    catalog = with_http_fetcher(lambda fetch: read_catalog(url, fetch, label))
    if catalog.error is None:
        ttl = (
            settings.diagnostics_partial_cache_ttl_seconds if catalog.partial else None
        )
        _cache.put(key, catalog, ttl_seconds=ttl)
    return catalog


def _is_parseable(url: str) -> bool:
    # urlsplit raises on some malformed addresses, such as "https://[/viewer/".
    try:
        urlsplit(url.strip())
    except ValueError:
        return False
    return True


def _unrecognized(url: str) -> Catalog:
    return Catalog(url, None, url, error="unrecognized_url")
