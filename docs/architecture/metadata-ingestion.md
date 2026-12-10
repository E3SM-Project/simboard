# Metadata Ingestion Architecture

Site jobs collect E3SM performance metadata. SimBoard validates it and stores
cases and executions in PostgreSQL.

```text
Scan → Check state → Submit case ─┐
Manual upload ───────────────────┴→ SimBoard API → PostgreSQL
```

The next automated scan uses the outcome of successful submissions to skip
executions already ingested.

## Collection and Submission Modes

| Mode | When to use it | What reaches the API |
| --- | --- | --- |
| Mounted path | NERSC Spin can read the archive. Runner: `nersc_archive_ingestor.py`. | Case path and selected execution IDs to `/api/v1/ingestions/from-path`. |
| Remote upload | The archive is readable only at the HPC site. Runner: `hpc_upload_archive_ingestor.py`. | One archive per case, its stable `case_path`, and processed execution IDs to `/api/v1/ingestions/from-hpc-upload`. |
| Manual upload | A person submits an archive for ad hoc ingestion. | Archive to `/api/v1/ingestions/from-upload`. This is outside automated submission-state reconstruction. |

See the [site runner configurations](https://github.com/E3SM-Project/simboard/tree/main/backend/app/scripts/ingestion/sites)
for deployed site settings, and
[Set Up Ingestion Operations](../operations/setup-ingestion-operations.md#reference-configuration-files-and-variables)
for configuration and scheduler instructions.

## Terminology

- **Case → Execution:** A CIME case contains executions. Each execution has a
  case-scoped ID derived from its CIME LID. A scheduler or CIME job is not
  necessarily one execution. *Run* describes an action or time interval;
  *simulation* describes the model configuration or simulated time, not a
  catalog entity.
- **Collection** scans and validates metadata at the site. **Ingestion**
  validates it again and writes it through the SimBoard API.
- **Complete metadata** means the required files and fields are present, not
  that `case.run` succeeded. Required files are `env_case.xml..*.gz`,
  `env_build.xml..*.gz`, `env_run.xml..*`, `README.case..*.gz`,
  `CaseStatus..*.gz`, and `e3sm_timing..*`. The timing file must identify a
  non-empty LID. Git metadata files are optional.
- Published diagnostics links follow the separate
  [Diagnostics Linkage](diagnostics-linkage.md) flow.

## Performance Directories

| Source | Layout below the configured scan root |
| --- | --- |
| Staging (`PERF_ARCHIVE_DIR`, mounted as `PERF_ARCHIVE_ROOT`) | `<user>/<case>/<execution_id>` |
| Archive (`OLD_PERF_ARCHIVE_DIR`, mounted as `OLD_PERF_ARCHIVE_ROOT`) | `YYYY-MM/<snapshot>/[status bucket]/<user>/<case>/<execution_id>` |

- **Staging can change.** PACE moves eligible execution directories, not whole
  cases. Both staging runners skip top-level `performance_archive_*`,
  `pace-exps-*`, and nested `OLD_PERF` trees. They do not search other layouts
  below a case.
- **Archive snapshots are treated as immutable.** Runners scan immediate
  snapshots in the configured month range. They accept
  `performance_archive_<timestamp>` and
  `performance_archive_<machine>_<project-tag>_<timestamp>`, with timestamps in
  `YYYY_MM_DD_HH_MM_SS`. The optional prefix does not determine machine
  identity. Status buckets such as `COMPLETED` are optional.
- **Archived does not mean successful.** PACE can move failed executions.
  The NERSC Python workflow checks Slurm accounting; the Perl workflow checks
  compression and can fall back to scheduler checks. Neither guarantees the
  staged metadata was refreshed after the run. See the
  [PACE Collection and Upload Reference](https://e3sm.atlassian.net/wiki/spaces/EPG/pages/5477335106/PACE+Collection+and+Upload+Reference)
  for site-specific behavior.

## Automated Submission-State Flow

1. **Read prior state.** `/api/v1/ingestions/state` supplies processed IDs and
   discovery results. Archive mode skips completed snapshots before traversal,
   but still finds newly arrived snapshots in earlier months within the scan
   range. Staging matches by case path and execution ID; archive scans also
   deduplicate by logical case identity and execution ID across snapshots.
2. **Check readiness and validate.** Skip processed IDs; updating their files
   does not make them eligible again. Revalidate every unprocessed execution,
   including ones previously accepted or rejected. Only staging defers a
   latest `CaseStatus` attempt parsed as `running`. The gate does not query
   Slurm, and a stale `running` record can stay deferred until the status
   changes or archive collection runs. Read errors are transient, not `unknown`.
   A missing or ambiguous required `CaseStatus` fails validation; parsed
   `unknown`, `completed`, and `failed` statuses do not trigger this gate.
3. **Record discovery.** Write structured results in bounded batches to
   `/api/v1/ingestions/discovery-results` before submitting: `accepted`,
   `rejected_incomplete` for missing required metadata, or `rejected_invalid`
   for invalid archives or fields. Transient filesystem or request failures
   are not stored as rejections. Writes are idempotent, serialize per identity,
   and can refresh earlier results in either direction. Within one scan,
   fresh acceptance takes precedence over a rejection for the same identity.
4. **Select and submit.** A case qualifies when it has a newly discovered,
   complete, unprocessed execution. Apply any `MAX_CASES_PER_RUN` cap.
   Mounted-path submissions send `selected_execution_ids` to restrict parsing
   and determine the processed IDs, even if `processed_execution_ids` differs.
   Requests without a selection still parse the whole path. Deploy backend
   support before using a collector that sends selected IDs. Remote uploads
   package only selected executions under the case root, reuse the same payload
   for retries, and clean up afterward.
5. **Record successful ingestion.** Discovery `accepted` means validation
   passed, not that ingestion succeeded. Only successful ingestion audit rows
   establish processed IDs. Failed and capped work is revalidated when revisited.
   For `/from-path`, `201` means executions were created (possibly with
   per-execution errors), `400` means validation errors prevented any creation,
   and `200` covers duplicate-only or empty error-free requests.
6. **Checkpoint settled snapshots.** After complete traversal, record a
   checkpoint when each execution is processed or has a rejection from the
   current scan. Empty snapshots qualify. Deferred, failed, or transient work
   blocks checkpointing; a cached rejection does not settle a fresh transient
   failure.

### Dry runs and targeted scans

- `DRY_RUN=true` reports candidates without writing discovery, processed IDs,
  or checkpoints. It reads remote state by default; `DRY_RUN_USE_REMOTE_STATE=false`
  uses empty state without API calls. A live run with `MAX_CASES_PER_RUN` set
  still writes data; the cap only limits how many cases it submits. See the
  [operations guide](../operations/setup-ingestion-operations.md#reference-configuration-files-and-variables).
- [Single-execution recovery](../operations/setup-ingestion-operations.md#manual-machine-based-ingestion)
  revalidates the chosen execution without reopening or completing a snapshot.
  Processed IDs remain protected; routine rejection-row deletion is unnecessary.
  For a full rescan, use the
  [runbook's checkpoint reset procedure](../operations/nersc-spin-runbook.md#setup-procedure-new-ingestion-script).
- The [targeted Chrysalis v3 backfill](../operations/setup-ingestion-operations.md#e3sm-v3-metadata-backfill-operation)
  uses remote upload and exact-matches case names from the v3 manifest. It
  reconciles the expected cases, reads processed and discovery state, but
  neither reads nor writes snapshot checkpoints. A case-filtered scan cannot
  settle a whole snapshot.

## Stored Results

- PostgreSQL stores normalized cases, executions, machines, artifacts, links,
  and audit records. Every execution needs a nonblank `CASE_HASH` from
  `env_case.xml` to join a group within its case. Ingestion rejects runs missing
  the value, and manual API creation requires `caseHash`. Artifact paths are
  references, not copies; sites may clean up the original directories.
- New cases default to `development`. A trusted Chrysalis v3 upload can assign
  `production` to a matching case, including a matching record with a null
  classification on a duplicate-only upload. Ordinary ingestion preserves
  existing classifications (including nulls); there is no bulk update.

### Source directory mappings

- Store observed case and execution paths as staging or archive mappings,
  including paths from multiple snapshots. `PERF_SOURCE_ROOT` and
  `OLD_PERF_SOURCE_ROOT` change the stored prefix only; scans, uploads, state
  keys, and checkpoints keep their original paths.
- Record paths even for visited executions whose upload is skipped. Resolve
  owners by case name, metadata machine, HPC username, and execution ID when
  applicable. Never guess an owner or create a placeholder. Required mappings
  are persisted before checkpointing. `MACHINE_NAME` scopes NERSC scanner state;
  the execution's `MACH` still determines catalog ownership. Missing or unknown
  machines are errors, not replaced by the scanner's machine.
- `POST /api/v1/ingestions/source-directories` accepts metadata-only submissions.
  Path and HPC upload requests also accept optional `source_directories`.
- `sourceDirectories` preserves every observation. The case view displays all
  archive paths, or all staging paths if none are archived. The execution view
  displays one `performanceSourceDirectory`: archive first, then alphabetical
  order to break ties. This is not a newest-snapshot rule. Case and execution
  paths are chosen independently and do not guarantee availability.
- These paths are distinct from `CASEROOT`, `RUNDIR`, and `DOUT_S_ROOT`. Use
  [metadata backfill](../operations/metadata-backfill.md) to bootstrap mappings
  from both sources and to repair metadata using the stored paths.

## Ingested Simulation Dates

- **Source:** `Curr Time` and `Stop Time` from the initial driver clock in
  `cpl.log.<execution_id>` (plain or gzipped). Termination timestamps do not
  override the configured stop time.
- **Fallback:** XML dates apply only to non-continuation runs. A missing coupler
  log alone does not fail file validation. An unknown start date prevents
  execution creation; the end date may be null.
- **Storage:** API and database use Gregorian-validated `YYYY-MM-DD` strings,
  including year `0000`. Actual CaseStatus timestamps remain timezone-aware.
  Year-zero values block downgrade to PostgreSQL `DATE`.
- **Corrections:** Use [metadata backfill](../operations/metadata-backfill.md);
  normal ingestion skips duplicates.

## Logging reference

[Ingestion Logging](ingestion-logging.md) defines events, counters, and outcome
terms. The interactive progress bar tracks each selected case through retries
and advances on success or failure. Non-interactive runs use structured logs.
