# NERSC Spin Ingestion Operations Runbook

Audience: operators deploying SimBoard on NERSC Spin.

This runbook defines the NERSC Spin workload baseline and backend rollout flow using an initContainer for automatic Alembic migrations.
This runbook uses the Rancher UI as the primary deployment workflow.

## Rancher UI Configs

This document is the source of truth for Spin workload settings managed in Rancher UI.
If a setting is not listed, leave it at Rancher defaults unless it affects
security context, networking, storage, secrets, or image pull behavior.
`deploy/spin/` contains the Helm chart under validation for #412. Rancher remains the deployment workflow for the existing dev instance until cutover; do not apply the reference exports in `deploy/spin/dev/`.

## Helm rehearsal in `simboard-test`

Rehearse a fresh install for #304 in a separate `simboard-test` namespace in the **E3SM Spin development project**. A different release name in `simboard` is not enough: the chart uses fixed resource names. This rehearsal does not test adopting the existing dev workloads.

1. In Rancher, create `simboard-test` and provision a new Postgres PVC, test-only backend and database Secrets, a registry pull Secret, and DNS and TLS for two dedicated test hostnames. Use the names in the chart values or override `existingSecrets`. If using `deploy/spin/dev/storage/spin-secrets.template.yaml`, replace the dev URLs in a private copy. Before installing, verify privately that `DATABASE_URL` and `TEST_DATABASE_URL` in the test backend Secret use the namespace-local `db` Service and the intended test database names. The migration init container uses `DATABASE_URL` immediately. Don't print either URL or copy dev/prod credentials. Use only disposable data and keep ingestion suspended.
2. Build the frontend for the test API. Set `TEST_API_ORIGIN` to the test HTTPS API origin and `TEST_FRONTEND_TAG` to a unique rehearsal tag. Confirm the tag does not already exist in the registry before pushing; never reuse a shared dev or release tag. From the repo root:

   ```bash
   docker buildx build --platform linux/amd64 \
     --build-arg "VITE_API_BASE_URL=${TEST_API_ORIGIN:?}" \
     -t "registry.nersc.gov/e3sm/simboard/frontend:${TEST_FRONTEND_TAG:?}" \
     --push frontend
   ```

   Create a private override file outside the repo. Replace the example hostnames and image tags below, using the same API hostname and frontend tag as the build.

   ```yaml
   # simboard-test.values.yaml
   images:
     backend:
       tag: REPLACE_WITH_BACKEND_COMMIT_TAG
     frontend:
       tag: REPLACE_WITH_TEST_FRONTEND_TAG
   ingress:
     frontendHost: simboard-test.example.org
     backendHost: simboard-test-api.example.org
     aliasHost: ""
   existingDbClaim: db-simboard-test-pvc
   cronJobs:
     suspend: true
   ```

3. From the repo root, set `SPIN_DEV_CONTEXT` to the development kubeconfig context and confirm `rancher kubectl` is also targeting the E3SM development project. Confirm no SimBoard resources exist in `simboard-test`. Set `TEST_VALUES` to the override path, `NERSC_UID` to the authorized numeric UID, and `RANCHER_USERID` to the Rancher user ID. In Bash:

   ```bash
   chart=deploy/spin
   release=simboard-test
   namespace=simboard-test
   args=(
     --kube-context "${SPIN_DEV_CONTEXT:?}"
     -n "$namespace" -f "$chart/dev/values.yaml" -f "${TEST_VALUES:?}"
     --set "spin.runAsUser=${NERSC_UID:?}"
     --set-string "rancherUserId=${RANCHER_USERID:?}"
   )
   rendered=$(mktemp)
   helm lint "$chart" "${args[@]}"
   helm template "$release" "$chart" "${args[@]}" > "$rendered"
   ```

   Stop if either check fails. Inspect the render: every resource must be in `simboard-test`, the Ingress must use only the two test hosts, every CronJob must have `suspend: true`, and no Secret, PVC, or LoadBalancer should be created. Then run:

   ```bash
   rancher kubectl -n "$namespace" apply --dry-run=server -f "$rendered"
   ```

   If the dry run passes, install without taking ownership of existing resources:

   ```bash
   helm install "$release" "$chart" "${args[@]}" --wait
   ```

4. Check the backend `migrate` init container logs and both test HTTPS endpoints (`/health` on the frontend, `/api/v1/health` on the API). Confirm the browser connects only to the test API. Write a disposable marker to the test database, then change an image tag in the override and run `helm upgrade "$release" "$chart" "${args[@]}" --wait`. If changing the frontend, use another unique build pointed at the test API. Verify the new image rolled out, the same PVC and marker remain, and all CronJobs are still suspended with no Jobs started.
5. Uninstall only the rehearsal release with `helm uninstall simboard-test -n simboard-test --kube-context "${SPIN_DEV_CONTEXT:?}"`. After confirming the test data is disposable, clean up the test PVC, Secrets, DNS records, and namespace if dedicated to this rehearsal. Helm does not manage those resources. Remove the temporary rendered file and do not touch `simboard` or production.

## Prerequisites (Create First)

From the repository root, run a dry run and review the results before applying:

```bash
make ingest-dry-run machine=perlmutter env=dev scan_mode=archive env_file=/path/to/protected.env
make ingest-apply machine=perlmutter env=dev scan_mode=archive env_file=/path/to/protected.env
```

These targets load `sites/configs/perlmutter.config` and run `app.scripts.ingestion.nersc_archive_ingestor` directly. They require `scan_mode=archive` or `scan_mode=staging` and use NERSC filesystem paths:

- `/global/cfs/cdirs/e3sm/performance_archive`
- `/global/cfs/cdirs/e3sm/OLD_PERF`

For runs inside Spin, set:

```bash
export PERF_ARCHIVE_ROOT=/performance_archive
export OLD_PERF_ARCHIVE_ROOT=/OLD_PERF
export PERF_SOURCE_ROOT=/global/cfs/cdirs/e3sm/performance_archive
export OLD_PERF_SOURCE_ROOT=/global/cfs/cdirs/e3sm/OLD_PERF
```

Create these resources before configuring workloads in Rancher.
Create `nersc-staging-ingestor-env` and `nersc-archive-ingestor-env` later in **Workload 3 setup**, after generating the ingestion service-account token.

| Secret                 | Type                | Required | Example/Allowed Value       | Used By                                           |
| ---------------------- | ------------------- | -------- | --------------------------- | ------------------------------------------------- |
| `simboard-backend-env` | `Opaque`            | Yes      | Backend runtime env vars    | `backend` app container, `migrate` init container |
| `simboard-db`          | `Opaque`            | Yes      | PostgreSQL runtime env vars | `db` container                                    |
| `simboard-tls-cert`    | `kubernetes.io/tls` | Yes      | `tls.crt`, `tls.key` (PEM)  | `lb` ingress                                      |
| `registry-nersc`       | Image pull secret   | Yes      | NERSC registry credentials  | `backend`, `frontend`, CronJob workloads          |

Environment variable keys:

`simboard-backend-env`:

| Key                          | Required | Example/Allowed Value                  | Used By              |
| ---------------------------- | -------- | -------------------------------------- | -------------------- |
| `ENV`                        | Yes      | `development`, `staging`, `production` | `backend`, `migrate` |
| `ENVIRONMENT`                | Yes      | `local`, `dev`, `prod`                 | `backend`, `migrate` |
| `PORT`                       | Yes      | `8000`                                 | `backend`, `migrate` |
| `FRONTEND_ORIGIN`            | Yes      | frontend origin URL                    | `backend`, `migrate` |
| `FRONTEND_AUTH_REDIRECT_URL` | Yes      | frontend auth callback URL             | `backend`, `migrate` |
| `FRONTEND_ORIGINS`           | Yes      | comma-separated origins                | `backend`, `migrate` |
| `DATABASE_URL`               | Yes      | Postgres SQLAlchemy URL                | `backend`, `migrate` |
| `TEST_DATABASE_URL`          | Yes      | test Postgres URL                      | `backend`, `migrate` |
| `GITHUB_CLIENT_ID`           | Yes      | GitHub OAuth client id                 | `backend`, `migrate` |
| `GITHUB_CLIENT_SECRET`       | Yes      | GitHub OAuth client secret             | `backend`, `migrate` |
| `GITHUB_REDIRECT_URL`        | Yes      | backend OAuth callback URL             | `backend`, `migrate` |
| `GITHUB_STATE_SECRET_KEY`    | Yes      | random secret string                   | `backend`, `migrate` |
| `COOKIE_NAME`                | Yes      | cookie name                            | `backend`, `migrate` |
| `COOKIE_SECURE`              | Yes      | `true` or `false`                      | `backend`, `migrate` |
| `COOKIE_HTTPONLY`            | Yes      | `true` or `false`                      | `backend`, `migrate` |
| `COOKIE_SAMESITE`            | Yes      | `lax`, `strict`, `none`                | `backend`, `migrate` |
| `COOKIE_MAX_AGE`             | Yes      | login lifetime seconds, e.g. `604800`  | `backend`, `migrate` |

`simboard-db`:

| Key                 | Required | Example/Allowed Value             | Used By |
| ------------------- | -------- | --------------------------------- | ------- |
| `POSTGRES_USER`     | Yes      | DB username                       | `db`    |
| `POSTGRES_PASSWORD` | Yes      | DB password                       | `db`    |
| `POSTGRES_DB`       | Yes      | DB name                           | `db`    |
| `POSTGRES_PORT`     | Yes      | `5432`                            | `db`    |
| `POSTGRES_SERVER`   | Yes      | `db`                              | `db`    |
| `PGDATA`            | Yes      | `/var/lib/postgresql/data/pgdata` | `db`    |
| `PGTZ`              | Yes      | timezone string                   | `db`    |

## Workload Configurations

### Workload 1: Database Deployment (`db`)

Workloads -> Deployments -> Create (top-right)

#### 1. Top-level configuration

| Rancher field | Value      |
| ------------- | ---------- |
| Namespace     | `simboard` |
| Name          | `db`       |
| Replicas      | `1`        |

#### 2. Pod tab

`Storage`:

Create a PersistentVolumeClaim volume for Postgres data.

| Rancher field                | Value                                                |
| ---------------------------- | ---------------------------------------------------- |
| Volume type                  | `PersistentVolumeClaim`                              |
| Volume name                  | `db-data` (or your naming standard)                  |
| Persistent Volume Claim Name | `pvc-simboard-db` (or existing claim)                |
| Access mode                  | `Single-Node Read/Write`                             |
| Capacity                     | `1Gi` minimum (or larger per policy)                 |
| Storage class                | Namespace/default class (example: `nfs-client-vast`) |

#### 3. Container tab (`db`)

`General`:

| Rancher field         | Value                                 |
| --------------------- | ------------------------------------- |
| Container Name        | `db`                                  |
| Container image       | `postgres:17`                         |
| Pull policy           | `Always`                              |
| Environment Variables | Type: `Secret`, Secret: `simboard-db` |

`General -> Networking`:

| Rancher field          | Value       |
| ---------------------- | ----------- |
| Service type           | `ClusterIP` |
| Name                   | `db`        |
| Private Container Port | `5432`      |
| Protocol               | `TCP`       |

`Security Context`:

| Rancher field     | Value                                        |
| ----------------- | -------------------------------------------- |
| Run as User       | Required: set numeric NERSC UID (check Iris) |
| Add Capabilities  | `CHOWN,DAC_OVERRIDE,FOWNER,SETGID,SETUID`    |
| Drop Capabilities | `ALL`                                        |

`Storage`:

| Rancher field | Value                      |
| ------------- | -------------------------- |
| Volume        | `db-data`                  |
| Mount path    | `/var/lib/postgresql/data` |
| Read only     | `false`                    |

Keep `PGDATA=/var/lib/postgresql/data/pgdata` in the `simboard-db` secret. Mount the claim at `/var/lib/postgresql/data`, not at `PGDATA`, so Postgres initializes inside the `pgdata` subdirectory instead of the volume root. This avoids `initdb` failures on storage backends that pre-create files such as `lost+found` at the claim root.

### Workload 2: Backend Deployment (`backend`)

Workloads -> Deployments -> Create (top-right)

#### Top-level configuration

| Rancher field     | Value                  |
| ----------------- | ---------------------- |
| Workload type     | `Deployment`           |
| Name              | `backend`              |
| Labels            | `app=simboard-backend` |
| Replicas          | `1`                    |
| Image pull secret | `registry-nersc`       |

#### 1. Pod tab

`Security Context`:

| Rancher field        | Value   |
| -------------------- | ------- |
| Pod Filesystem Group | `62756` |

Required for NERSC global file system (NGF/CFS) mounts to ensure correct permissions for the backend container user.

`Storage`:

| Rancher field                | Value                                        |
| ---------------------------- | -------------------------------------------- |
| Volume type                  | `Bind-Mount`                                 |
| Volume name                  | `staging`                                    |
| Path on node                 | `/global/cfs/cdirs/e3sm/performance_archive` |
| The Path on the Node must be | `An existing directory`                      |

`Storage`:

| Rancher field                | Value                             |
| ---------------------------- | --------------------------------- |
| Volume type                  | `Bind-Mount`                      |
| Volume name                  | `archive`                         |
| Path on node                 | `/global/cfs/cdirs/e3sm/OLD_PERF` |
| The Path on the Node must be | `An existing directory`           |

#### 2. Container tab (`backend`)

`General`:

| Rancher field         | Value                                                  |
| --------------------- | ------------------------------------------------------ |
| Container Name        | `backend`, Standard Container                          |
| Container Image       | `registry.nersc.gov/e3sm/simboard/backend:<tag>`       |
| Pull policy           | `Always` for `:dev`; `IfNotPresent` for versioned tags |
| Environment Variables | Type: Secret, Secret: `simboard-backend-env`           |

`General -> Networking`:

| Rancher field          | Value       |
| ---------------------- | ----------- |
| Service type           | `ClusterIP` |
| Name                   | `backend`   |
| Private Container Port | `8000`      |
| Protocol               | `TCP`       |

`Security Context`:

| Rancher field     | Value                                        |
| ----------------- | -------------------------------------------- |
| Run as User       | Required: set numeric NERSC UID (check Iris) |
| Add Capabilities  | leave empty                                  |
| Drop Capabilities | `ALL`                                        |

`Storage`:

| Rancher field | Value                  |
| ------------- | ---------------------- |
| Volume        | `staging`              |
| Mount path    | `/performance_archive` |
| Read only     | `true` (recommended)   |

| Rancher field | Value                |
| ------------- | -------------------- |
| Volume        | `archive`            |
| Mount path    | `/OLD_PERF`          |
| Read only     | `true` (recommended) |

#### 3. Container tab (`migrate`, init container)

`General`:

| Rancher field         | Value                                                                              |
| --------------------- | ---------------------------------------------------------------------------------- |
| Container type        | Init container                                                                     |
| Name                  | `migrate`                                                                          |
| Container image       | `registry.nersc.gov/e3sm/simboard/backend:<tag>`                                   |
| Command               | `/app/migrate.sh`                                                                  |
| Args                  | leave empty                                                                        |
| Environment Variables | Type: Secret, Secret: `simboard-backend-env`                                       |
| Script behavior       | `/app/migrate.sh` checks `DATABASE_URL`, waits for DB, runs `alembic upgrade head` |

`Security Context`:

| Rancher field            | Value                           |
| ------------------------ | ------------------------------- |
| Run as User              | Required: set numeric NERSC UID |
| allowPrivilegeEscalation | `false`                         |
| privileged               | `false`                         |
| capabilities             | add `DAC_OVERRIDE`, drop `ALL`  |

### Workload 3: NERSC Archive Collection CronJobs

Use two Rancher-managed `CronJob` workloads:

- `nersc-staging-ingestor` for incremental staging collection every 15 minutes
- `nersc-archive-ingestor` for archive collection daily at `0 12 * * *`

In this runbook, both CronJobs perform site-side collection and submit submission-qualified case directories to SimBoard, where backend ingestion occurs. The staging job scans `PERF_ARCHIVE_ROOT`. The archive job scans `OLD_PERF_ARCHIVE_ROOT`.

Prerequisites for this section:

- Backend service must be up and reachable from within the cluster (`http://backend:8000`).
- At least one admin account must exist (see setup step 1 below).
- Ingestion service account token must be provisioned (see setup step 2 below).

#### Setup Procedure (New Ingestion Script)

1. **Create admin account (if one does not already exist)**
   - This script must run in the deployed backend environment (so it has the correct DB connection and app settings).
   - In Rancher UI, open target namespace -> **Workloads** -> **Pods** -> backend pod -> **Execute Shell** (`backend` container).
   - Run:

     ```bash
     cd /app
     python -m app.scripts.users.create_admin_account
     ```

   - Enter admin email/password when prompted.
   - Use this admin account in step 2 for service-account provisioning.

2. **Provision ingestion service-account token**
   - Service accounts are required when non-interactive systems (for example, these CronJobs) authenticate to the SimBoard API.
   - Run this in the same backend pod shell opened in step 1 (no `kubectl` required).
   - Execute:

     ```bash
     cd /app
     python -m app.scripts.users.provision_service_account \
       --service-name nersc-archive-ingestor \
       --base-url http://backend:8000 \
       --admin-email <admin-email-from-step-1> \
       --expires-in-days 365
     ```

   - Enter admin password when prompted.
   - Copy the generated token immediately; it is shown once.
   - Store and rotate the token per your org policy.
   - Use this token as `SIMBOARD_API_TOKEN` in both ingestion secrets from step 3.

   Optional: quick token validation call

   ```bash
   export SIMBOARD_API_TOKEN=<TOKEN>
   curl -X POST http://backend:8000/api/v1/ingestions/from-path \
     -H "Authorization: Bearer $SIMBOARD_API_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{
           "archive_path": "/performance_archive/<path-to-case>",
           "machine_name": "perlmutter",
           "hpc_username": "<your_hpc_username>"
         }'
   ```

3. **Create/update secrets `nersc-staging-ingestor-env` and `nersc-archive-ingestor-env`**
   - In Rancher, open target namespace -> **Storage** -> **Secrets** -> **Create**.
   - Create one secret named `nersc-staging-ingestor-env`.
   - Create a second secret named `nersc-archive-ingestor-env`.
   - Secret type: `Opaque`
   - Populate them as follows.

Key table for `nersc-staging-ingestor-env`:

| Key                     | Required | Example/Allowed Value                                                                                   | Used By                  |
| ----------------------- | -------- | ------------------------------------------------------------------------------------------------------- | ------------------------ |
| `SIMBOARD_API_TOKEN`    | Yes      | service-account bearer token (from Setup Procedure step 2)                                              | `nersc-staging-ingestor` |
| `SIMBOARD_API_BASE_URL` | Yes      | `http://backend:8000`                                                                                   | `nersc-staging-ingestor` |
| `SCAN_MODE`             | Yes      | `staging`                                                                                               | `nersc-staging-ingestor` |
| `PERF_ARCHIVE_ROOT`     | Yes      | `/performance_archive`                                                                                  | `nersc-staging-ingestor` |
| `PERF_SOURCE_ROOT`      | Yes      | `/global/cfs/cdirs/e3sm/performance_archive`; absolute host prefix for recorded source directories only | `nersc-staging-ingestor` |
| `MACHINE_NAME`          | Yes      | `perlmutter`                                                                                            | `nersc-staging-ingestor` |
| `DRY_RUN`               | No       | `true` or `false`                                                                                       | `nersc-staging-ingestor` |
| `SIMBOARD_JOB_ID`       | No       | `spin-perlmutter-staging`; enables job health reporting                                                 | `nersc-staging-ingestor` |

Key table for `nersc-archive-ingestor-env`:

| Key                     | Required                  | Example/Allowed Value                                                                                                              | Used By                  |
| ----------------------- | ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | ------------------------ |
| `SIMBOARD_API_TOKEN`    | Yes                       | service-account bearer token (from Setup Procedure step 2)                                                                         | `nersc-archive-ingestor` |
| `SIMBOARD_API_BASE_URL` | Yes                       | `http://backend:8000`                                                                                                              | `nersc-archive-ingestor` |
| `SCAN_MODE`             | Yes                       | `archive`                                                                                                                          | `nersc-archive-ingestor` |
| `OLD_PERF_ARCHIVE_ROOT` | Yes                       | `/OLD_PERF`                                                                                                                        | `nersc-archive-ingestor` |
| `OLD_PERF_SOURCE_ROOT`  | Yes                       | `/global/cfs/cdirs/e3sm/OLD_PERF`; canonical absolute host prefix for recorded source directories only (`projectdirs` is an alias) | `nersc-archive-ingestor` |
| `MACHINE_NAME`          | Yes                       | `perlmutter`                                                                                                                       | `nersc-archive-ingestor` |
| `DRY_RUN`               | No                        | `true` or `false`                                                                                                                  | `nersc-archive-ingestor` |
| `SIMBOARD_JOB_ID`       | No                        | `spin-perlmutter-archive`; enables job health reporting                                                                            | `nersc-archive-ingestor` |
| `ARCHIVE_YEAR_START`    | No, defaults to `2025-01` | `2025-01`; explicit earlier bounds for backfills                                                                                   | `nersc-archive-ingestor` |
| `ARCHIVE_YEAR_END`      | No, scoped backfills only | `2025` or `2025-03`                                                                                                                | `nersc-archive-ingestor` |

`OLD_PERF_ARCHIVE_ROOT` must point at archive root whose immediate children are
`YYYY-MM` buckets containing immutable `performance_archive_<timestamp>` or
`performance_archive_<machine>_<project-tag>_<timestamp>` snapshots, where
`<timestamp>` is `YYYY_MM_DD_HH_MM_SS`. NERSC uses the timestamp-only format;
the shared scanner also accepts machine/project-prefixed names produced by the
PACE shell script on sites such as Chrysalis and Compy. Prefix values may contain
underscores and do not determine machine identity. Both formats receive the same
snapshot checkpoint handling. The runner stores completed snapshot checkpoints in SimBoard's
database, so no separate checkpoint file or persistent checkpoint volume is
needed. `ARCHIVE_YEAR_START` is the earliest month considered; newly arriving
snapshots in any eligible month are discovered automatically.

Routine archive ingestion defaults an unset or blank `ARCHIVE_YEAR_START` to
`2025-01`, consistently with other sites. `ARCHIVE_YEAR_END` remains unset by
default. Explicit date bounds override this policy for scoped historical
backfills; the targeted Chrysalis v3 runner separately starts at `2024-01`.
Review existing secret values during rollout, since explicit bounds continue to
take precedence.

The shared ingestor does not supply filesystem paths or machine identity.
Configure `MACHINE_NAME` and the active root explicitly in each Spin secret:
`PERF_ARCHIVE_ROOT` for staging, `OLD_PERF_ARCHIVE_ROOT` for archive. The inactive
root is not required. Unset or blank required values fail before scanning. Use
the container mount paths shown above, not NERSC host-side site configuration.
Spin deployments must configure the source roots in the tables to record host
filesystem paths. These settings affect only recorded case and execution
paths; scanning, uploads, state keys, and checkpoints still use container paths.
Host roots must be absolute but need not exist inside the container and are not
resolved there. Only the active scan mode's source root is needed. The shared
ingestor keeps these settings optional for native HPC runs, which already use
absolute host paths through `PERF_ARCHIVE_ROOT` and `OLD_PERF_ARCHIVE_ROOT`.
Without a source-root override, it records observed paths unchanged. Existing records are not rewritten,
completed archive snapshots remain skipped, and dry runs do not write source paths.

4. **Create/update CronJob `nersc-staging-ingestor`**
   - Use the **Staging CronJob** section below.
   - Configure secret-backed environment variables from `nersc-staging-ingestor-env`.
   - Run the ingestor through the job health wrapper: `python -m app.scripts.ingestion.job_health run app.scripts.ingestion.nersc_archive_ingestor`. Do not switch this workload to `app/scripts/ingestion/sites/site_ingestion_launcher.sh`; that launcher is for host-side NERSC cron usage and loads host filesystem paths and API configuration that do not match this Spin workload.

5. **Create/update CronJob `nersc-archive-ingestor`**
   - Use the **Archive CronJob** section below.
   - Configure secret-backed environment variables from `nersc-archive-ingestor-env`.
   - Run the ingestor through the job health wrapper: `python -m app.scripts.ingestion.job_health run app.scripts.ingestion.nersc_archive_ingestor`. Do not switch this workload to `app/scripts/ingestion/sites/site_ingestion_launcher.sh`; that launcher is for host-side NERSC cron usage and loads host filesystem paths and API configuration that do not match this Spin workload.

6. **Validate both jobs once with dry run**
   - Set `DRY_RUN=true` in both ingestion secrets.
   - Trigger a one-off job from each CronJob.
   - Confirm logs include `scan_completed` and submission-qualified case discovery during collection.
   - Set `DRY_RUN=false` in each secret after validation; an unset `DRY_RUN` runs a dry run.

7. **Enable job health reporting**
   - Add `SIMBOARD_JOB_ID` to each secret, and `SIMBOARD_JOB_SCAN_MODE=diagnostics` to the diagnostics secret (the ingestion secrets already set `SCAN_MODE`). The wrapper reports only live runs (`DRY_RUN=false`) with a job ID; it always exits with the module's exit code, and report failures appear only as `job_report_failed` log events.
   - Each job registers itself on its first report with default thresholds; no admin step is needed. See [Report scheduled job health](setup-ingestion-operations.md#report-scheduled-job-health) to change thresholds.
   - Trigger a one-off job and confirm `job_report_sent` events and the job in `GET /api/v1/ingestions/jobs`.

8. **Verify steady-state behavior**
   - Confirm `nersc-staging-ingestor` runs every 15 minutes.
   - Confirm `nersc-archive-ingestor` runs daily at `0 12 * * *`.
   - Confirm unchanged cases are not re-ingested.
   - Confirm failures appear as failed CronJob runs and `case_ingestion_failed` log events for both jobs.

To force a full archive rescan, suspend `nersc-archive-ingestor` so it cannot
recreate checkpoints during the reset. In Rancher, open a shell in the `db`
container and run the following command after replacing the placeholders. Use
the canonical machine name stored in SimBoard and the basename of
`OLD_PERF_ARCHIVE_ROOT` as the archive name (for example, `OLD_PERF`):

```bash
psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM archive_scan_checkpoints AS checkpoint
USING machines AS machine
WHERE checkpoint.machine_id = machine.id
   AND machine.name = '<machine-name>'
   AND checkpoint.archive_name = '<archive-name>';
SQL
```

Confirm the deleted row count, then resume or trigger the archive CronJob. The
next run scans all snapshots in the configured year range; ingestion state
still prevents already processed executions from being submitted again.

#### Staging CronJob (`nersc-staging-ingestor`)

`Top-level configuration`:

| Rancher field | Value                    |
| ------------- | ------------------------ |
| Namespace     | `simboard`               |
| Name          | `nersc-staging-ingestor` |
| Schedule      | `*/15 * * * *`           |

##### 1. CronJob tab

`Scaling and Upgrade Policy`:

| Rancher field                 | Value                                          |
| ----------------------------- | ---------------------------------------------- |
| Concurrency policy            | `Skip next run if current run hasn't finished` |
| Successful jobs history limit | `3`                                            |
| Failed jobs history limit     | `3`                                            |

In Rancher, use **⋮ → Edit YAML** to remove
`spec.jobTemplate.spec.ttlSecondsAfterFinished`, then save and verify it is absent.
TTL overrides history retention: `3600` expires Jobs after one hour; `0` permits
immediate cleanup. Removing it affects future Jobs only.

##### 2. Pod tab

`Security Context`:

| Rancher field        | Value   |
| -------------------- | ------- |
| Pod Filesystem Group | `62756` |

`Pod`:

| Rancher field  | Value       |
| -------------- | ----------- |
| Restart policy | `OnFailure` |

`Storage`:

| Rancher field                | Value                                        |
| ---------------------------- | -------------------------------------------- |
| Volume type                  | `Bind-Mount`                                 |
| Volume name                  | `staging`                                    |
| Path on node                 | `/global/cfs/cdirs/e3sm/performance_archive` |
| The Path on the Node must be | `An existing directory`                      |

##### 3. Container tab

`General`:

| Rancher field         | Value                                                                                  |
| --------------------- | -------------------------------------------------------------------------------------- |
| Container Name        | `nersc-staging-ingestor`                                                               |
| Container image       | `registry.nersc.gov/e3sm/simboard/backend:<tag>`                                       |
| Pull policy           | `Always` for `:dev`; `IfNotPresent` for versioned tags                                 |
| Image pull secret     | `registry-nersc`                                                                       |
| Command               | `python`                                                                               |
| Arguments             | `-m app.scripts.ingestion.job_health run app.scripts.ingestion.nersc_archive_ingestor` |
| Environment Variables | Type: Secret, Secret: `nersc-staging-ingestor-env`                                     |

`Security Context`:

| Rancher field            | Value                                                  |
| ------------------------ | ------------------------------------------------------ |
| Run as User              | Required: set to a numeric NERSC UID for this workload |
| allowPrivilegeEscalation | `false`                                                |
| privileged               | `false`                                                |
| capabilities             | drop `ALL`                                             |

`Storage`:

| Rancher field      | Value                  |
| ------------------ | ---------------------- |
| Archive volume     | `staging`              |
| Archive mount path | `/performance_archive` |
| Archive read only  | `true` (recommended)   |

#### Archive CronJob (`nersc-archive-ingestor`)

`Top-level configuration`:

| Rancher field | Value                    |
| ------------- | ------------------------ |
| Namespace     | `simboard`               |
| Name          | `nersc-archive-ingestor` |
| Schedule      | `0 12 * * *`             |

##### 1. CronJob tab

`Scaling and Upgrade Policy`:

| Rancher field                 | Value                                          |
| ----------------------------- | ---------------------------------------------- |
| Concurrency policy            | `Skip next run if current run hasn't finished` |
| Successful jobs history limit | `7`                                            |
| Failed jobs history limit     | `3`                                            |

In Rancher, use **⋮ → Edit YAML** to remove
`spec.jobTemplate.spec.ttlSecondsAfterFinished`, then save and verify it is absent.
TTL overrides history retention: `3600` expires Jobs after one hour; `0` permits
immediate cleanup. Removing it affects future Jobs only.

##### 2. Pod tab

`Security Context`:

| Rancher field        | Value   |
| -------------------- | ------- |
| Pod Filesystem Group | `62756` |

`Pod`:

| Rancher field  | Value       |
| -------------- | ----------- |
| Restart policy | `OnFailure` |

`Storage`:

| Rancher field                | Value                             |
| ---------------------------- | --------------------------------- |
| Volume type                  | `Bind-Mount`                      |
| Volume name                  | `archive`                         |
| Path on node                 | `/global/cfs/cdirs/e3sm/OLD_PERF` |
| The Path on the Node must be | `An existing directory`           |

##### 3. Container tab

`General`:

| Rancher field         | Value                                                                                  |
| --------------------- | -------------------------------------------------------------------------------------- |
| Container Name        | `nersc-archive-ingestor`                                                               |
| Container image       | `registry.nersc.gov/e3sm/simboard/backend:<tag>`                                       |
| Pull policy           | `Always` for `:dev`; `IfNotPresent` for versioned tags                                 |
| Image pull secret     | `registry-nersc`                                                                       |
| Command               | `python`                                                                               |
| Arguments             | `-m app.scripts.ingestion.job_health run app.scripts.ingestion.nersc_archive_ingestor` |
| Environment Variables | Type: Secret, Secret: `nersc-archive-ingestor-env`                                     |

`Security Context`:

| Rancher field            | Value                                                  |
| ------------------------ | ------------------------------------------------------ |
| Run as User              | Required: set to a numeric NERSC UID for this workload |
| allowPrivilegeEscalation | `false`                                                |
| privileged               | `false`                                                |
| capabilities             | drop `ALL`                                             |

`Storage`:

| Rancher field      | Value                |
| ------------------ | -------------------- |
| Archive volume     | `archive`            |
| Archive mount path | `/OLD_PERF`          |
| Archive read only  | `true` (recommended) |

Notes:

- Manage ingestion configuration via two Opaque secrets (`nersc-staging-ingestor-env` and `nersc-archive-ingestor-env`) and expose them as secret-backed environment variables.
- Use backend service DNS (`http://backend:8000`) for in-cluster API calls.
- Non-zero CronJob exits indicate at least one case ingestion failure in that run.

### Mounting NERSC E3SM Performance Archive

Canonical values for all workloads that mount the E3SM performance archive:
These values should already be set in the instructions above, but are repeated here for
clarity and to highlight security context requirements.

| Field                   | Staging value                                | Archive value                     |
| ----------------------- | -------------------------------------------- | --------------------------------- |
| Path on node            | `/global/cfs/cdirs/e3sm/performance_archive` | `/global/cfs/cdirs/e3sm/OLD_PERF` |
| Volume name             | `staging`                                    | `archive`                         |
| In-container mount path | `/performance_archive`                       | `/OLD_PERF`                       |
| Read only               | `true` (recommended)                         | `true` (recommended)              |

Security context requirements for NERSC global file system (NGF/CFS) mounts:

- Set numeric `Run as User` at pod/container level.
- If `Run as Group ID` is set, also set `Run as User`.
- Set `Run as Group ID` to the appropriate numeric group ID (`62756` for E3SM)
- Keep Linux capabilities minimal (`drop: ALL`; only add what is required).

Source: [NERSC Spin Storage - NERSC Global File Systems](https://docs.nersc.gov/services/spin/storage/#nersc-global-file-systems).

### Workload 4: NERSC Diagnostics Scanner CronJob

Create this CronJob in Rancher for each target API namespace. It links published
diagnostics to existing cases independently of the ingestion CronJobs. Run the
Python scanner through the job health wrapper, not the host-side launcher.

#### Setup procedure

zppy normally creates `diagnostics_archive/production/` and
`diagnostics_archive/development/` when publishing. If deploying the scanner first,
run this optional bootstrap from the repository root on Perlmutter as the
authorized NERSC archive owner:

```bash
make diags-init-archive machine=perlmutter
```

The command creates only the missing configured archive root, with your UID,
group `e3sm` (GID `62756`), and mode `2775` (group access/inheritance); existing directories stay
unchanged. The publishing parent must already exist. Have its owners ensure
parent `o+x` traversal permissions required by Spin. Confirm Spin sees the root;
keep **An existing directory**, not `DirectoryOrCreate`. zppy creates the contents.

Under **Storage -> Secrets**, create the **Opaque** secret
`nersc-diagnostics-scanner-env`:

| Key                      | Value                                                                                                                             |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| `MACHINE_NAME`           | `perlmutter`                                                                                                                      |
| `DRY_RUN`                | `false`                                                                                                                           |
| `SIMBOARD_API_BASE_URL`  | `http://backend:8000`                                                                                                             |
| `SIMBOARD_API_TOKEN`     | Ingestion service-account token authorized for diagnostics                                                                        |
| `SIMBOARD_JOB_ID`        | `spin-perlmutter-diagnostics`; enables [job health reporting](#workload-3-nersc-archive-collection-cronjobs) (Workload 3, step 7) |
| `SIMBOARD_JOB_SCAN_MODE` | `diagnostics`; required with `SIMBOARD_JOB_ID`                                                                                    |

Use the same namespace's backend image and API credentials. Keep `DRY_RUN=false`
for linking; `true` is an optional offline scan. Omitting it defaults to dry run.

Open **Workloads -> CronJobs -> Create**:

| Rancher field | Value                       |
| ------------- | --------------------------- |
| Name          | `nersc-diagnostics-scanner` |
| Schedule      | `0 2,8,14,20 * * *`         |
| Time zone     | `Etc/UTC`                   |

#### 1. CronJob tab

`Scaling and Upgrade Policy`:

| Rancher field                 | Value                                                     |
| ----------------------------- | --------------------------------------------------------- |
| Concurrency policy            | `Skip next run if current run hasn't finished` (`Forbid`) |
| Successful jobs history limit | `4`                                                       |
| Failed jobs history limit     | `3`                                                       |
| Job backoff limit             | `0` (retry at the next schedule)                          |

In Rancher, use **⋮ → Edit YAML** to remove
`spec.jobTemplate.spec.ttlSecondsAfterFinished`, then save and verify it is absent.
TTL overrides history retention: `3600` expires Jobs after one hour; `0` permits
immediate cleanup. Removing it affects future Jobs only.

Scans run every six hours at 02:00, 08:00, 14:00, and 20:00 UTC, retaining the
14:00 run after 12:00 archive ingestion. If the time-zone field is unavailable,
verify the controller uses UTC. Avoid overlapping manual jobs;
`Forbid` only controls scheduled jobs.

#### 2. Pod tab

`Security Context` and `Pod`:

| Rancher field        | Value                                                   |
| -------------------- | ------------------------------------------------------- |
| Pod Filesystem Group | `62756` (`e3sm`); match the container's Run as Group ID |
| Restart policy       | `Never`                                                 |

`Storage`:

| Rancher field                | Value                                            |
| ---------------------------- | ------------------------------------------------ |
| Volume type                  | `Bind-Mount`                                     |
| Volume name                  | `diagnostics`                                    |
| Path on node                 | `/global/cfs/cdirs/e3sm/www/diagnostics_archive` |
| The Path on the Node must be | `An existing directory`                          |

#### 3. Container tab

`General`:

| Rancher field         | Value                                                                                    |
| --------------------- | ---------------------------------------------------------------------------------------- |
| Container Name        | `nersc-diagnostics-scanner`                                                              |
| Container image       | `registry.nersc.gov/e3sm/simboard/backend:<tag>`                                         |
| Pull policy           | `Always` for `:dev`; `IfNotPresent` for versioned tags                                   |
| Image pull secret     | `registry-nersc`                                                                         |
| Working directory     | `/app`                                                                                   |
| Command               | `python`                                                                                 |
| Arguments             | `-m app.scripts.ingestion.job_health run app.scripts.ingestion.diagnostics_link_scanner` |
| Environment Variables | Type: Secret, Secret: `nersc-diagnostics-scanner-env`                                    |

`Security Context`:

| Rancher field            | Value                                                  |
| ------------------------ | ------------------------------------------------------ |
| Run as User              | Numeric NERSC UID authorized to read the archive       |
| Run as Group ID          | `62756` (`e3sm`); also use it for Pod Filesystem Group |
| allowPrivilegeEscalation | `false`                                                |
| privileged               | `false`                                                |
| capabilities             | drop `ALL`                                             |

`Storage`:

| Rancher field      | Value                                            |
| ------------------ | ------------------------------------------------ |
| Archive volume     | `diagnostics`                                    |
| Archive mount path | `/global/cfs/cdirs/e3sm/www/diagnostics_archive` |
| Archive read only  | `true`                                           |

Mount the archive at the exact path registered in `diagnostics_archives.py` and
confirm the configured UID/group can read it. No root/URL environment override
is needed.

#### Verify live linking

1. Trigger a one-off job and confirm startup logs show `perlmutter`, the correct
   archive root and `dry_run=false`.
2. Check the [scanner results](setup-ingestion-operations.md#check-scanner-results)
   and verify links in SimBoard. Deferred state lookups or failed link submissions
   cause a nonzero scanner exit and a failed job.
3. Confirm the next scheduled run and monitor duration: every scan walks the full
   archive. Return to daily scans if the six-hour schedule causes excessive load
   or scans routinely exceed the interval.

### Workload 5: Frontend Deployment (`frontend`)

Workloads -> Deployments -> Create (top-right)

#### 1. Top-level configuration

| Rancher field     | Value                   |
| ----------------- | ----------------------- |
| Workload type     | `Deployment`            |
| Name              | `frontend`              |
| Labels            | `app=simboard-frontend` |
| Replicas          | `1`                     |
| Image pull secret | `registry-nersc`        |

#### 2. Container tab (`frontend`)

`General`:

| Rancher field   | Value                                                  |
| --------------- | ------------------------------------------------------ |
| Container image | `registry.nersc.gov/e3sm/simboard/frontend:<tag>`      |
| Pull policy     | `Always` for `:dev`; `IfNotPresent` for versioned tags |
| Port            | `80/TCP`                                               |

`General -> Networking`:

| Rancher field          | Value       |
| ---------------------- | ----------- |
| Service type           | `ClusterIP` |
| Name                   | `frontend`  |
| Private Container Port | `80`        |
| Protocol               | `TCP`       |

`Security Context`:

| Rancher field     | Value                                  |
| ----------------- | -------------------------------------- |
| Add Capabilities  | `CHOWN,SETGID,SETUID,NET_BIND_SERVICE` |
| Drop Capabilities | `ALL`                                  |

## Additional Configurations

### TLS Secret (`simboard-tls-cert`)

#### General tab

| Rancher field | Value               |
| ------------- | ------------------- |
| Resource type | `Secret`            |
| Name          | `simboard-tls-cert` |
| Secret type   | `kubernetes.io/tls` |

#### Data tab

| Rancher field | Value                       |
| ------------- | --------------------------- |
| Data key      | `tls.crt` (certificate PEM) |
| Data key      | `tls.key` (private key PEM) |

### Ingress (`lb`)

Service Discovery -> Ingresses -> Create

#### General tab

| Rancher field | Value     |
| ------------- | --------- |
| Resource type | `Ingress` |
| Name          | `lb`      |
| Ingress class | `nginx`   |

#### Labels & Annotations

Add the following annotation to allow remote archive-ingestion uploads to reach
the backend. Without it, the NGINX Ingress default request-body limit can reject
uploads before the API processes them.

| Annotation key                                | Value  |
| --------------------------------------------- | ------ |
| `nginx.ingress.kubernetes.io/proxy-body-size` | `325m` |

Keep this value slightly above the backend upload limit in
`backend/app/features/ingestion/api/archive.py` to allow multipart overhead. Update the
Ingress annotation if that backend limit changes.

#### TLS tab

| Rancher field | Value                                                                                              |
| ------------- | -------------------------------------------------------------------------------------------------- |
| TLS secret    | `simboard-tls-cert`                                                                                |
| TLS hosts     | `simboard-dev.e3sm.org`, `simboard-dev-api.e3sm.org`, `lb.simboard.development.svc.spin.nersc.org` |

#### Rules tab

| Rancher field       | Value                                                              |
| ------------------- | ------------------------------------------------------------------ |
| Rule                | Host `simboard-dev.e3sm.org`, path `/`, service `frontend:80`      |
| Rule                | Host `simboard-dev-api.e3sm.org`, path `/`, service `backend:8000` |
| Optional host alias | `lb.simboard.development.svc.spin.nersc.org`                       |

## Deploy Order

1. Open the [Rancher UI](https://rancher2.spin.nersc.gov/dashboard/home) and select the target namespace.
2. Ensure DB service/deployment (`db`) are healthy in **Service Discovery → Services** and **Workloads → Deployments**.
3. Update/redeploy backend deployment with the target backend image tag.
4. Watch backend pod init container logs (`migrate`) in Rancher to confirm migration success.
5. Verify backend deployment health and pod status under **Workloads → Pods**.
6. Update/redeploy frontend deployment with the target frontend image tag, then verify frontend pod status.
7. Create/confirm an admin account (Rancher pod shell), then provision ingestion service-account token and create/update secrets `nersc-staging-ingestor-env` and `nersc-archive-ingestor-env`.
8. Create/update CronJobs `nersc-staging-ingestor` and `nersc-archive-ingestor`, run one-off dry runs (`DRY_RUN=true`) for both, then set `DRY_RUN=false`.
   Separately create `nersc-diagnostics-scanner-env` and `nersc-diagnostics-scanner`
   using Workload 4 with `DRY_RUN=false`, verify its archive mount and live linking.
   Keep existing ingestion workloads unchanged. Then enable job health reporting
   for all three CronJobs (Workload 3, step 7).
9. Verify ingress routing under **Service Discovery → Ingresses** for `lb` and confirm both frontend and backend hosts resolve via HTTPS.

## Failure Handling

- If backend init container `migrate` fails, the backend pod will not become Ready.
- Fix database connectivity or migration issues, then redeploy backend.
- Backend image rollback does not revert schema automatically; handle schema rollback explicitly via Alembic when required.
- Browser login tokens are stateless; a copied token stays valid until `COOKIE_MAX_AGE` expires, even after logout. To revoke access:
  - One user: in the `db` pod shell, run `psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "UPDATE users SET is_active = false WHERE email = '<email>';"`. Blocks browser logins and API tokens on the next request.
  - All browser sessions: rotate `GITHUB_STATE_SECRET_KEY` and redeploy backend. Everyone must log in again; logins in progress during rollout must retry.

## Concurrency Note

Migrations run once per new backend pod via initContainer. During a rollout, more than one backend pod can exist at the same time (for example, with multiple replicas or a RollingUpdate strategy and `maxSurge > 0`), and multiple pods can attempt migrations concurrently. If your migration safety model depends on a single migrator, configure the backend deployment to use either a **Recreate** rollout strategy or a **RollingUpdate** strategy with `maxSurge=0` (and typically `maxUnavailable=1`), or ensure your migration tooling enforces a DB-level migration lock.
