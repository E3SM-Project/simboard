# NERSC Spin Ingestion Operations Runbook

Audience: operators deploying SimBoard on NERSC Spin.

Use the [Helm workflow](#helm-deployment) for a new Spin installation, starting with production in [#304](https://github.com/E3SM-Project/simboard/issues/304). The existing `simboard` dev namespace remains [Rancher-managed](#rancher-ui-configs). To test a fresh dev install without touching it, use the [Spin Helm rehearsal](spin-helm-rehearsal.md). Do not apply the `*.export.yaml` reference files in `deploy/spin/dev/`.

## Helm deployment

Run these steps in order for a **fresh production release**. Use Bash from the repo root unless noted. Stop on a failed check. Do not use this procedure to adopt the Rancher-managed dev release.

### 1. Pin the release and provision production

1. In a separate checkout, run `git fetch --tags upstream` and `git switch --detach "$SPIN_CHART_REV"`, where `SPIN_CHART_REV` is the reviewed tag or full commit containing `deploy/spin/prod/values.yaml`. Record the output of `git rev-parse HEAD`.
2. In Rancher, select the approved production cluster and project. Create the approved namespace and a **fresh** PVC named `db-simboard-prod-pvc` using the approved Spin storage class and capacity. Do not attach a dev or existing SimBoard database volume. Provision the [required Secrets](#prerequisites-create-first), including registry pull access and a TLS certificate for the production hosts. Prepare the DNS records for the two hosts in the production values. Do not publish public DNS until backup verification passes.
3. Download the production kubeconfig to `$HOME/.kube/production.yaml`. Set `SPIN_PROD_NAMESPACE` to the approved namespace. Create `$HOME/spin-operator.values.yaml` with mode `600` and set `spin.runAsUser` to the authorized numeric NERSC UID and `rancherUserId` to the Rancher user ID, not an API token. If the production values do not yet pin images, set `images.backend.tag` and `images.frontend.tag` in that file to the verified version tags from the [production build workflows](deployment-and-release.md#release-builds-component-scoped-tags). Confirm both images exist in the NERSC registry and the frontend build used `VITE_API_BASE_URL=https://simboard-api.e3sm.org`. Do not use `dev`, `latest`, `manual`, or the CI placeholder. Remove the private tag overrides once tags are pinned in Git so future pins take effect. Keep credentials and filled Secret files outside Git and out of all Helm values.

### 2. Verify the cluster and preview the install

```bash
chart=deploy/spin
release=simboard
namespace="${SPIN_PROD_NAMESPACE:?Set the approved production namespace}"
kubeconfig="$HOME/.kube/production.yaml"
chmod 600 "$kubeconfig" "$HOME/spin-operator.values.yaml"
kubectl --kubeconfig "$kubeconfig" config current-context
kubectl --kubeconfig "$kubeconfig" config view --minify -o jsonpath='{.clusters[0].cluster.server}{"\n"}'
target=(--kubeconfig "$kubeconfig" -n "$namespace")
values=(-f "$chart/prod/values.yaml" -f "$HOME/spin-operator.values.yaml"
        --set-string "ingress.aliasHost=lb.$namespace.production.svc.spin.nersc.org")
suspended=("${values[@]}" --set cronJobs.suspend=true)
helm list "${target[@]}" --all
kubectl "${target[@]}" get deployment,service,cronjob,job,ingress
kubectl "${target[@]}" get pvc db-simboard-prod-pvc
kubectl "${target[@]}" get secret registry-nersc simboard-backend-env simboard-db simboard-tls-cert
```

Verify the context and server in Rancher. For a fresh install, stop if the release or any chart workload, Service, or Ingress already exists. For an authorized upgrade, verify that the existing resources belong to the intended Helm release, then use [Upgrade an existing release](#upgrade-an-existing-release). The chart uses fixed names, so changing the release name does not avoid a collision. Check that both backend database URLs are for the approved production environment and that `DATABASE_URL` matches `POSTGRES_DB`. Migration starts automatically on backend startup.

```bash
rendered=$(mktemp)
helm lint "$chart" -n "$namespace" "${suspended[@]}" &&
  helm template "$release" "$chart" -n "$namespace" "${suspended[@]}" >| "$rendered"
```

Review the render for the namespace, hosts, verified image tags, existing Secret and PVC references, and `suspend: true` on all three CronJobs. It must not create a Secret or PVC. Then run:

```bash
kubectl "${target[@]}" apply --dry-run=server -f "$rendered"
```

### 3. Install and verify

```bash
helm install "$release" "$chart" "${target[@]}" "${suspended[@]}" --wait
kubectl "${target[@]}" rollout status deployment/db --timeout=5m
kubectl "${target[@]}" rollout status deployment/backend --timeout=5m
kubectl "${target[@]}" logs deployment/backend -c migrate
kubectl "${target[@]}" rollout status deployment/frontend --timeout=5m
kubectl "${target[@]}" get pvc db-simboard-prod-pvc
kubectl "${target[@]}" get cronjobs -o 'custom-columns=NAME:.metadata.name,SUSPENDED:.spec.suspend'
rm -f "$rendered"
```

Confirm migrations succeeded, the claim is `Bound`, and all CronJobs are suspended. For a fresh install, test both production hostnames before public DNS is active by adding `--resolve "<hostname>:443:<approved-ingress-ip>"` to each request. Do not bypass certificate validation.

```bash
curl -fsS https://simboard.e3sm.org/health
curl -fsS https://simboard-api.e3sm.org/api/v1/health
```

In the browser, confirm the frontend sends API requests to `https://simboard-api.e3sm.org`.

### 4. Schedule Postgres backups and verify a restore

Before opening the service to users or enabling ingestion, configure a recurring job on an approved backup host with noninteractive production access. Set `backup_dir` to protected off-cluster storage, agree on the schedule and retention with the operator, and configure alerts for failed or overdue backups. Set the approved `SPIN_PROD_NAMESPACE` and the backup account's `SPIN_BACKUP_KUBECONFIG` in the scheduled job's private environment. Use this Bash script as the job:

```bash
set -e
umask 077
target=(--kubeconfig "${SPIN_BACKUP_KUBECONFIG:?}" -n "${SPIN_PROD_NAMESPACE:?}")
dump="${backup_dir:?}/simboard-$(date -u +%Y%m%dT%H%M%SZ).dump"
partial=$(mktemp "$dump.XXXXXX")
trap 'rm -f "$partial"' EXIT
kubectl "${target[@]}" exec deployment/db -- sh -ec \
  'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  > "$partial"
mv "$partial" "$dump"
```

Confirm a scheduled run produced a complete dump. From a host with compatible PostgreSQL client tools, configure a libpq service named `simboard-restore` pointing to a **separate, empty** restore database. Verify that target before running the restore. Do not use the application's production database or connection settings. On that host, set `dump` to the path of the completed dump in protected storage.

```bash
pg_restore --exit-on-error --no-owner --no-privileges --dbname=service=simboard-restore "$dump"
psql 'service=simboard-restore' -X -v ON_ERROR_STOP=1 -c 'SELECT version_num FROM alembic_version;' -c '\dt'
```

Compare the Alembic revision, tables, and representative data (or expected empty tables on a fresh install) with production. Record the result and repeat the restore drill periodically. After the first successful restore, publish DNS and repeat both HTTPS checks from step 3 without `--resolve`.

### 5. Enable and verify ingestion

1. Provision production credentials using steps 1–3 of [ingestion setup](#setup-procedure-new-ingestion-script) and the [diagnostics Secret setup](#setup-procedure). Skip the optional POST and Rancher workload creation. Set `DRY_RUN=true` in all three job Secrets. While the CronJobs are suspended, run the following for each of `nersc-staging-ingestor`, `nersc-archive-ingestor`, and `nersc-diagnostics-scanner`, one at a time. Use a new Job name for each retry.

   ```bash
   job=nersc-staging-ingestor
   trial="$job-dry-$(date -u +%Y%m%d%H%M%S)"
   kubectl "${target[@]}" create job "$trial" --from="cronjob/$job"
   kubectl "${target[@]}" get job "$trial" -w
   ```

   Stop watching when the Job reaches `Complete` or `Failed`. Confirm `Complete` and review the output of `kubectl "${target[@]}" logs "job/$trial"` before proceeding.

2. After reviewing all dry-run results and passing the backup gate, set `DRY_RUN=false` and configure `SIMBOARD_JOB_ID` in each job Secret, plus `SIMBOARD_JOB_SCAN_MODE=diagnostics` for the scanner. Unsuspending can trigger missed runs immediately. Let the scheduled staging, archive, and diagnostics jobs complete their production workloads; don't start overlapping manual Jobs.

   ```bash
   enabled=("${values[@]}" --set cronJobs.suspend=false)
   rendered=$(mktemp)
   helm template "$release" "$chart" -n "$namespace" "${enabled[@]}" >| "$rendered" &&
     kubectl "${target[@]}" apply --dry-run=server -f "$rendered"
   ```

   Run `kubectl "${target[@]}" diff -f "$rendered"` and review the differences (exit `1` means differences were found). Apply only if the changes are limited to the intended CronJob settings:

   ```bash
   helm upgrade "$release" "$chart" "${target[@]}" "${enabled[@]}" --wait
   kubectl "${target[@]}" get cronjobs,jobs
   rm -f "$rendered"
   ```

   Set `job_name` to each scheduled Job name. Check completion with `kubectl "${target[@]}" get job "$job_name"`, review `kubectl "${target[@]}" logs "job/$job_name"`, and confirm [job health reporting](setup-ingestion-operations.md#report-scheduled-job-health). Keep the explicit suspension setting on subsequent upgrades. If runs target the wrong data or repeatedly fail, reapply `helm upgrade "$release" "$chart" "${target[@]}" "${suspended[@]}" --wait` and review active Jobs separately; suspension does not stop them.

3. On Chrysalis, follow [remote-site setup](setup-ingestion-operations.md#remote-site-operations) and use the protected production API environment. Run staging and archive without a case cap, reviewing each dry run before the corresponding live run. Coordinate with the site scheduler so manual and scheduled runs do not overlap.

   ```bash
   export SIMBOARD_ROOT=/lcrc/group/e3sm/simboard
   make ingest-dry-run machine=chrysalis env=prod scan_mode=staging
   make ingest-dry-run machine=chrysalis env=prod scan_mode=archive
   make diags-dry-run site=chrysalis env=prod
   ```

   Review the discovered cases, paths, and production API target before running:

   ```bash
   make ingest-apply machine=chrysalis env=prod scan_mode=staging
   make ingest-apply machine=chrysalis env=prod scan_mode=archive
   make diags-apply site=chrysalis env=prod
   ```

4. Follow the [v3 configuration steps](setup-ingestion-operations.md#e3sm-v3-metadata-backfill-operation), then run `make v3-ingest-dry-run env=prod` and `make v3-ingest-apply env=prod` on Chrysalis. Once the cases exist, run the HPSS linker from the production backend using the Spin shell from step 2:

   ```bash
   kubectl "${target[@]}" exec deployment/backend -c backend -- \
     python -m app.scripts.ingestion.v3_data.lcrc_v3_hpss_linker
   ```

   Review the proposed case mappings and resolve unexpected missing or ambiguous matches. Repeat the command with `--apply`. On Chrysalis, run `make v3-diags-dry-run env=prod`, review matches, then run `make v3-diags-apply env=prod`. In SimBoard, verify representative HPSS and diagnostic links point to the intended cases, and record the job results in #304.

### Upgrade an existing release

Do not rerun provisioning or the fresh install. Use the new pinned revision and set up the `target` and `values` arrays from steps 1–2. Verify a restorable backup before a schema-changing upgrade. Check the current CronJob state with `kubectl "${target[@]}" get cronjobs -o 'custom-columns=NAME:.metadata.name,SUSPENDED:.spec.suspend'`. Keep ingestion enabled if already live; otherwise leave it suspended.

```bash
suspend=false # Set to true if ingestion is still suspended.
upgrade_values=("${values[@]}" --set "cronJobs.suspend=$suspend")
rendered=$(mktemp)
helm lint "$chart" -n "$namespace" "${upgrade_values[@]}" &&
  helm template "$release" "$chart" -n "$namespace" "${upgrade_values[@]}" >| "$rendered" &&
  kubectl "${target[@]}" apply --dry-run=server -f "$rendered"
```

Review the rendered changes with `kubectl "${target[@]}" diff -f "$rendered"`. Then run:

```bash
helm upgrade "$release" "$chart" "${target[@]}" "${upgrade_values[@]}" --wait
rm -f "$rendered"
```

Repeat the rollout, migration, PVC, CronJob, and HTTPS checks from step 3. Confirm existing data is readable.

### Recover a failed rollout

Inspect `migrate` and backend logs first. Fix configuration or connectivity and retry without deleting the PVC or Secrets. If a first install failed and the release already exists, retry with `helm upgrade`; there is no prior revision to roll back to.

For a failed upgrade, use `helm history "$release" "${target[@]}"` to select a known-good revision. Its backend image must include the database's current Alembic revision; a compatible schema alone is not enough because the init container runs Alembic on startup. If it does not, resolve the database state with a reviewed recovery plan before rolling back. Helm rollback does not undo migrations.

Confirm the previous CronJob settings are safe to restore. Set `revision` to the selected number, run `helm rollback "$release" "$revision" "${target[@]}" --wait`, and repeat verification.

## Prerequisites (Create First)

Provision these Secrets in the target namespace before deploying the workloads that use them. Create the ingestion Secrets after provisioning their service-account credentials.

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
| `ENV`                        | Yes      | `production` (read container environment, not a local `.env` file) | `backend`, `migrate` |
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

## Rancher UI Configs

The manual workload settings and [Deploy Order](#deploy-order) below apply to the existing Rancher-managed dev release only. Operators of Helm releases can use these sections to look up ingestion settings, but should not create or edit chart-managed workloads in Rancher.

For host-side archive ingestion on Perlmutter, use `make ingest-dry-run machine=perlmutter env=dev scan_mode=archive env_file=/path/to/protected.env`. Review the results before running `make ingest-apply` with the same arguments. These commands use the Perlmutter site config and host filesystem paths; they are not Helm installation steps.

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

For the existing Rancher-managed dev release only:

1. Open the [Rancher UI](https://rancher2.spin.nersc.gov/dashboard/home) and select the existing dev namespace.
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

Use [Helm recovery](#recover-a-failed-rollout) for Helm-managed releases. Redeploy through Rancher only for the existing Rancher-managed dev release.

- If backend init container `migrate` fails, the backend pod will not become Ready.
- Fix database connectivity or migration issues, then redeploy backend.
- Backend image rollback does not revert schema automatically; handle schema rollback explicitly via Alembic when required.
- Browser login tokens are stateless; a copied token stays valid until `COOKIE_MAX_AGE` expires, even after logout. To revoke access:
  - One user: in the `db` pod shell, run `psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "UPDATE users SET is_active = false WHERE email = '<email>';"`. Blocks browser logins and API tokens on the next request.
  - All browser sessions: rotate `GITHUB_STATE_SECRET_KEY` and redeploy backend. Everyone must log in again; logins in progress during rollout must retry.

## Concurrency Note

Migrations run once per new backend pod via initContainer. During a rollout, more than one backend pod can exist at the same time (for example, with multiple replicas or a RollingUpdate strategy and `maxSurge > 0`), and multiple pods can attempt migrations concurrently. If your migration safety model depends on a single migrator, configure the backend deployment to use either a **Recreate** rollout strategy or a **RollingUpdate** strategy with `maxSurge=0` (and typically `maxUnavailable=1`), or ensure your migration tooling enforces a DB-level migration lock.
