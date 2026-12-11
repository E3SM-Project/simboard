# Diagnostics Comparison Architecture

SimBoard compares published E3SM Diags and MPAS-Analysis plots. The backend
reads archive HTML; the browser loads plot images directly from the archive.
SimBoard does not read raw model output or proxy images.

[Diagnostics Linkage](diagnostics-linkage.md) saves the case's published
output URL. Comparison discovers the runs and plots behind that URL, or reads
plots from a pasted run URL directly. See the
[user guide](../user/compare-diagnostics.md) for the comparison workflow.

```text
Case link → Discover runs ─┐
Pasted run URL ────────────┴→ Read catalogs → Match plots
```

## Archive reads

- `GET /cases/{case_id}/diagnostics/runs` discovers supported runs from the
  case's published zppy directory listings. The catalog readers extract image
  paths and metadata from E3SM Diags viewer pages or MPAS-Analysis galleries.
- `archive.py` checks URL prefixes against an allowlist on every redirect.
  Request timeouts, per-read deadlines and request budgets, a response-size
  limit, and a process-wide concurrency cap bound archive traffic. See
  `backend/app/core/config.py` for settings and defaults.
- The in-memory caches have size and expiry limits. A missing page (`ABSENT`)
  can represent no published output. A failed read (`FAILED`) cannot: an
  archive outage is not cached as an empty result.
- Concurrent requests for one run share a single archive read. Complete
  catalogs are cached for the full lifetime; partial catalogs are cached
  briefly so a busy archive is not re-read on every request.

## Plot matching

- `POST /diagnostics/compare` finds the sets and plots shared by every
  readable run. An unreadable run is reported separately; a readable run
  with no comparable plots leaves nothing shared.
- `Plot.key` matches plots even when filenames differ by run name, year, or
  model-vs-model reference prefix.
- When one E3SM Diags reference directory holds a variable against two
  references, the key and group also carry the reference, so both are shown.
  A run that published only one of them is renamed to match for the
  comparison (`compare.aligned`), so that reference still lines up.
- `Plot.group` keeps a variable's seasons and regions together.
- The response includes published image paths for the selected set. For
  supported E3SM Diags composites, it also includes crop coordinates for the
  test, reference, and difference panels.
- With `allSets`, the response details every shared set, so the page can group
  incompatible selections with one request per run instead of one per set.

## Case quick look

- `GET /cases/{case_id}/diagnostics/highlights` returns a few headline plots
  from one of the case's E3SM Diags runs, shown under Case Metadata on the
  case page
  ([#24](https://github.com/E3SM-Project/simboard/issues/24)).
- `highlights.py` picks the run (`default_run`) and the plots
  (`HEADLINE_VARIABLES`, then the CMIP6 summary figures). The set is the same
  for every case and is not yet configurable per case or group.
- The run is a model-vs-observations one when the case has any, otherwise a
  model-vs-model one. `partial` is set when the archive listing or the run's
  pages were read only in part, since a better run may not have been found.
- A quick look reads two viewer pages of one run at the same time, not the
  run's whole catalog, and is cached and shared between concurrent requests
  like a catalog.
- The case page asks for the run list and the quick look together. Both need
  the archive's directory listing, so discovery is also shared between
  concurrent requests and the archive is walked once.
- A case with no E3SM Diags run, or a run without any headline plot, returns
  no plots and the card says so. A case without a diagnostics link has no
  card.

[Store diagnostics run and plot catalogs at ingestion (#514)](https://github.com/E3SM-Project/simboard/issues/514)
tracks moving archive reads out of the page-loading path for ingested runs.
