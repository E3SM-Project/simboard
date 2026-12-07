# Diagnostics Linkage Architecture

The diagnostics scanner attaches a published zppy output URL to an existing
SimBoard case. It does not collect performance metadata or index individual
plots. See [Diagnostics Comparison](diagnostics-comparison.md) for how SimBoard
reads the runs and plots behind that URL.

## Scanner State Flow

1. **Find published output.** `MACHINE_NAME` selects a readable diagnostics
   archive with a configured public HTTP(S) base URL. The scanner only checks
   the `production` and `development` layouts described in the
   [zppy publishing guide](../user/diagnostics.md#before-you-publish).
2. **Validate provenance.** Pick the newest timestamped `provenance.*.cfg`
   for each output directory. Require a valid paired, non-symlink `.settings`
   file, published output, a URL under the configured archive base, and
   machine and layout values that match the archive. Skip invalid or unreadable
   candidates; do not fall back to an older configuration if the selected
   pair fails validation. The fingerprint is the SHA-256 of the settings file
   bytes, not a checksum of the plots.
3. **Check scanner state.** `GET /api/v1/diagnostics/scanner-state` looks up
   the configured machine and full archive-relative case path. The full path
   keeps outputs from different development publishers distinct.
4. **Save the link.** `POST /api/v1/diagnostics/scanner/link` identifies an
   existing case by provenance case name, canonical machine, and HPC username.
   The development username in the path only namespaces published output; it
   is not used as the case owner. The API saves the link and scanner state in
   one transaction. State records the settings filename, provenance timestamp,
   fingerprint, linked URL and link ID, and submission time.

| Scanner state | Action |
| --- | --- |
| Same settings filename and fingerprint | Skip. This means the link state is unchanged, not that the output files are unchanged. |
| No state, or a changed filename or fingerprint | Submit the link and provenance metadata. |
| Lookup fails | Defer until a later scan. A failed link submission likewise leaves no new successful state and can be retried. |

Only administrators and service accounts can use the scanner API. A state
lookup for an unknown machine fails rather than returning an empty state.
Submission requires exactly one diagnostic, rejects unsafe archive-relative
paths, and returns `204` on success. If the case cannot be resolved, no link
or scanner state is written.

**Dry run:** Resolve the archive and discover proposed links, but do not read
scanner state or submit links. A dry run cannot classify candidates as
unchanged or deferred based on server state.

## E3SM v3 One-Time Backfill

After v3 case ingestion, the backfill can copy historical output for the
mapped Chrysalis and Perlmutter cases into the production archive:

- Match the case by name, machine, and the publisher mapped from the source
  path. Require a single publisher-owned record; log other name matches rather
  than choosing one arbitrarily.
- Use the case's group and HPC username for the destination layout and paired
  settings. Keep the newest source configuration when available or create one
  for historical output. Ensure the copy is publicly readable; the normal
  scanner links reconciled targets.
- For an existing copy, check the source, verify the destination, and repair
  missing files without overwriting conflicts. An exact case-name filter
  limits reconciliation and scanning to that case on the selected machine;
  it does not bypass these checks.
- Default to dry run and review the reconciliation before applying. A filtered
  run reports outcomes for one target; other-machine counts remain
  manifest-wide. Apply requires an API token.

Use the [v3 backfill runbook](../operations/setup-ingestion-operations.md#e3sm-v3-metadata-backfill-operation)
for commands, including a single-case retry.
