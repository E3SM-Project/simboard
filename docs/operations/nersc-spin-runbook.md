# NERSC Spin Ingestion Operations Runbook

Audience: operators deploying SimBoard on NERSC Spin.

Use the [Helm workflow](#helm-deployment) for a new Spin installation, starting with production in [#304](https://github.com/E3SM-Project/simboard/issues/304). The existing `simboard` dev namespace remains [Rancher-managed](#rancher-ui-configs). To test a fresh dev install without touching it, use the [Spin Helm rehearsal](spin-helm-rehearsal.md). Do not apply the `*.export.yaml` reference files in `deploy/spin/dev/`.

## Helm deployment

The examples target production. For a new dev namespace, use the same workflow with its own kubeconfig, values, storage, Secrets, and hostnames. Do not use it to adopt the existing Rancher dev workloads.

### Prepare the target

1. In Rancher, choose the target cluster and project. Create the namespace and a Postgres PVC, or verify the approved claim already exists. If the claim contains data, verify a restorable backup before the first Helm install. Create the [required Secrets](#prerequisites-create-first) in that namespace; keep credentials out of Git and Helm values. Provision DNS and TLS for public production access. Helm creates workloads, Services, and Ingress, not the namespace, PVC, or Secrets.
2. Check out a pinned Git revision containing the chart. The production commands require `deploy/spin/prod/values.yaml`, to be added in #304. Pin the release image tags, use a frontend built for the production API, and set the hosts, Spin Ingress alias (`lb.<namespace>.production.svc.spin.nersc.org`), PVC, and Secret references. Keep `cronJobs.suspend: true` for the first install.
3. Download the production cluster kubeconfig from Rancher to `$HOME/.kube/production.yaml`. Store `spin.runAsUser` (your authorized numeric NERSC UID) and `rancherUserId` (not an API token) in a private `$HOME/spin-operator.values.yaml`. Set `SPIN_PROD_NAMESPACE` to the approved production namespace. From the repo root in a Perlmutter Bash shell:

   ```bash
   module load spin/2.0
   chart=deploy/spin
   release=simboard
   namespace="${SPIN_PROD_NAMESPACE:?Set the production namespace}"
   kubeconfig="$HOME/.kube/production.yaml"
   chmod 600 "$kubeconfig"
   kubectl --kubeconfig "$kubeconfig" config current-context
   kubectl --kubeconfig "$kubeconfig" config view --minify -o jsonpath='{.clusters[0].cluster.server}{"\n"}'
   target=(--kubeconfig "$kubeconfig" -n "$namespace")
   values=(-f "$chart/prod/values.yaml" -f "$HOME/spin-operator.values.yaml")
   helm list "${target[@]}" --all
   kubectl "${target[@]}" get deployment,service,cronjob,ingress
   ```

   Verify the context and server against the production cluster in Rancher. Stop if the connection fails or a fresh install would replace existing SimBoard resources. Confirm both backend database URLs point to the intended databases, not dev. The migrate init container runs as soon as the backend starts.

### Install or upgrade

Run the preview before either operation. Verify the target namespace, image tags, hostnames, Secret references, and PVC. The render must not create a PVC or Secret. For the first install, all ingestion CronJobs must be suspended.

```bash
rendered=$(mktemp)
helm lint "$chart" "${values[@]}" &&
  helm template "$release" "$chart" "${target[@]}" "${values[@]}" >| "$rendered" &&
  kubectl "${target[@]}" apply --dry-run=server -f "$rendered"
```

If the preview passes, choose one:

- **Fresh install:** `helm install "$release" "$chart" "${target[@]}" "${values[@]}" --wait`
- **Existing Helm release:** Update the values, verify a restorable backup before a schema-changing upgrade, and run `helm upgrade "$release" "$chart" "${target[@]}" "${values[@]}" --wait`. Plan for possible downtime during backend or PostgreSQL rollouts.

### Verify the release

Helm reporting `deployed` is not enough. Check that the backend completes its rollout and that the `migrate` init container succeeds:

```bash
kubectl "${target[@]}" rollout status deployment/backend --timeout=5m
kubectl "${target[@]}" logs deployment/backend -c migrate
kubectl "${target[@]}" rollout status deployment/frontend --timeout=5m
kubectl "${target[@]}" get pvc,cronjob
```

After each production rollout, verify `https://simboard.e3sm.org/health` and `https://simboard-api.e3sm.org/api/v1/health`. Confirm the frontend calls the production API, the correct PVC is bound, and existing data is readable after upgrades.

Before opening production to users or enabling writes from ingestion, configure periodic Postgres backups and verify a restore to a separate database.

Provision job credentials using steps 1–3 of [ingestion setup](#setup-procedure-new-ingestion-script) and the [diagnostics Secret setup](#setup-procedure). Skip the optional ingestion POST and the Rancher job creation steps. Set `DRY_RUN=true` in all three job Secrets and keep the CronJobs suspended. Run and review one dry-run Job at a time, changing `job` for each CronJob:

```bash
job=nersc-staging-ingestor
kubectl "${target[@]}" create job "${job}-dry-run" --from="cronjob/$job"
kubectl "${target[@]}" logs -f "job/${job}-dry-run"
```

After the dry runs pass, set `DRY_RUN=false` and configure `SIMBOARD_JOB_ID` in each Secret, plus `SIMBOARD_JOB_SCAN_MODE=diagnostics` for the scanner. Set `cronJobs.suspend: false`, run a Helm upgrade, and verify scheduled Jobs, health reports, and diagnostic links under #304.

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

## Dev PostgreSQL backups and recovery

Run on Perlmutter from the repository root with Bash and `jq`. Select **development → E3SM** in Rancher. Stop on failed checks. Production is tracked in [#530](https://github.com/E3SM-Project/simboard/issues/530).

Use `/global/cfs/cdirs/e3sm/simboard/operations/db-backups/dev` as the [CFS backup root](https://docs.nersc.gov/services/spin/storage/#nersc-global-file-systems) once approved by the E3SM project. Keep it outside `www` and the DB PVC. Before using Rancher commands in a new Perlmutter shell, run:

```bash
module load spin/2.0
k() { rancher kubectl -n simboard "$@"; }
k get deployment/db service/db
backup_root=/global/cfs/cdirs/e3sm/simboard/operations/db-backups/dev
```

### Configure and enable the backup

1. Create the directories as the authorized backup UID. Use that UID for the checker and restores: archives are mode `0600`. Mount only `daily/` in Spin. CFS is not off-site storage.

   ```bash
   id
   (umask 022; mkdir -p -m 0711 -- "$backup_root") &&
     mkdir -m 0711 -- "$backup_root/daily" &&
     mkdir -m 0700 -- "$backup_root/verified"
   ```

2. Open `psql` as the migration owner. Confirm the server major matches the backup manifest image.

   ```bash
   k exec -it deployment/db -c db -- sh -ec \
     'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

   ```sql
   SHOW server_version;
   CREATE ROLE simboard_dev_backup LOGIN;
   \password simboard_dev_backup
   SELECT format('GRANT CONNECT ON DATABASE %I TO simboard_dev_backup', current_database())
   \gexec
   GRANT USAGE ON SCHEMA public TO simboard_dev_backup;
   GRANT SELECT ON ALL TABLES IN SCHEMA public TO simboard_dev_backup;
   GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO simboard_dev_backup;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO simboard_dev_backup;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON SEQUENCES TO simboard_dev_backup;
   \q
   ```

   Repeat the schema grants for any additional application schemas and the default grants as each object creator. In Rancher, create Opaque Secret `simboard-dev-backup-db` in `simboard`: `PGDATABASE` is the dev DB, `PGUSER` is `simboard_dev_backup`, and `PGPASSWORD` is the password entered above. Keep credentials out of Git and shell history.

3. Enter the authorized numeric backup UID (`id -u` when signed in as that account). The manifest already mounts `daily/`, sets both group fields to the E3SM GID, and starts suspended.

   ```bash
   manifest="$HOME/simboard-dev-postgres-backup.yaml"
   read -r -p 'Authorized NERSC backup UID: ' backup_uid
   if [[ "$backup_uid" =~ ^[1-9][0-9]*$ ]]; then
     (umask 077; k patch --local -f deploy/spin/operations/postgres-backup.yaml --type=json \
       -p "[{\"op\":\"add\",\"path\":\"/spec/jobTemplate/spec/template/spec/securityContext/runAsUser\",\"value\":$backup_uid}]" \
       -o yaml > "$manifest") &&
       k apply --dry-run=server -f "$manifest" && k apply -f "$manifest"
   else
     echo 'Enter a nonzero numeric UID before applying the manifest.' >&2
   fi
   ```

4. In a rehearsal copy, set `metadata.namespace` to the test namespace, `metadata.name` to `postgres-backup-test`, the Secret reference to test credentials, and `hostPath.path` to a separate test directory. Confirm `PGHOST` targets the test DB and the login can dump a new migration-owned table. Never run a manual Job against dev `daily/`.

   ```bash
   read -r -p 'Test namespace: ' test_namespace
   read -r -p 'Rehearsal manifest: ' rehearsal_manifest
   read -r -p 'Rehearsal CFS daily path: ' test_daily
   t() { rancher kubectl -n "$test_namespace" "$@"; }
   test -n "$test_namespace" && test "$test_namespace" != simboard &&
     t apply -f "$rehearsal_manifest" &&
     mount=$(t get cronjob postgres-backup-test -o 'jsonpath={.spec.jobTemplate.spec.template.spec.volumes[?(@.name=="backups")].hostPath.path}') &&
     test "$mount" = "$test_daily" && resolved_mount=$(realpath -e -- "$mount") &&
     resolved_live=$(realpath -e -- "$backup_root/daily") && test "$resolved_mount" != "$resolved_live" &&
     t create job postgres-backup-rehearsal --from=cronjob/postgres-backup-test
   t wait --for=condition=Complete job/postgres-backup-rehearsal --timeout=5m
   t logs job/postgres-backup-rehearsal
   sh deploy/spin/operations/check-postgres-backup.sh "$test_daily"
   ```

   Verify the backup UID can read the created dump and an unrelated identity cannot. [Test alert delivery](#test-alert-delivery) before enabling dev. Set `spec.suspend: false` in the private copy, apply it, then check for the first scheduled Job:

   ```bash
   vi "$manifest"
   k apply -f "$manifest"
   k get cronjob/postgres-backup
   k get jobs -o 'custom-columns=NAME:.metadata.name,OWNER:.metadata.ownerReferences[0].name,SUCCEEDED:.status.succeeded'
   ```

The job keeps 30 days of daily dumps. A matching `.ok` means the catalog and retention checks passed, not that a restore passed. Keep the last restore-verified copy in `verified/`. Remove hidden temporary files only when no backup Job is running.

### Alert on a failed or missed backup

Run this from the checkout on Perlmutter as the backup UID. It saves your existing [`scrontab`](https://docs.nersc.gov/jobs/workflow/scrontab/), adds the 06:15 UTC alert under the `e3sm` allocation, and verifies the installed schedule. Run when existing jobs are idle: Slurm resubmits the combined schedule. Do not edit it concurrently.

```bash
(
  set -euo pipefail
  umask 077
  backup_root=/global/cfs/cdirs/e3sm/simboard/operations/db-backups/dev
  checker="$(git rev-parse --show-toplevel)/deploy/spin/operations/check-postgres-backup.sh"
  check_line="15 6 * * * /bin/sh \"$checker\" \"$backup_root/daily\""
  read_schedule() {
    if scrontab -l >| "$1"; then return 0; fi
    [[ $(<"$1") == "no crontab for $(id -un)" ]] || return 1
    : >| "$1"
  }
  original=$(mktemp "$HOME/scrontab-before-simboard.XXXXXX")
  if ! read_schedule "$original"; then
    rm -f -- "$original"
    echo 'Could not read the existing scrontab; nothing installed.' >&2
    exit 1
  fi
  if grep -Fxq -- "$check_line" "$original"; then
    rm -f -- "$original"
    echo 'The scheduled backup check is already listed; no changes made.'
    exit 0
  fi
  if grep -Fq 'check-postgres-backup.sh' "$original"; then
    rm -f -- "$original"
    echo 'Review the existing test, disabled, or modified checker entry with scrontab -e before retrying.' >&2
    exit 1
  fi
  printf 'Original scrontab saved to %s\n' "$original"

  read -r -p 'Operator email: ' alert_email
  if [[ -z "$alert_email" ]]; then
    echo 'Enter an operator email.' >&2
    exit 1
  fi
  if [[ ! -r "$checker" || ! -d "$backup_root/daily" ]]; then
    echo 'Check the checkout path and create the CFS daily directory first.' >&2
    exit 1
  fi
  install -d -m 0700 "$backup_root/alerts"
  updated=$(mktemp)
  current=$(mktemp)
  trap 'rm -f -- "$updated" "$current"' EXIT
  {
    cat "$original"
    printf '\n'
    cat <<EOF
#SCRON -q cron
#SCRON -C cron
#SCRON -A e3sm
#SCRON --job-name=simboard-dev-backup-alert
#SCRON -t 00:05:00
#SCRON -o $backup_root/alerts/simboard-dev-backup-check.log
#SCRON --mail-type=FAIL
#SCRON --mail-user=$alert_email
$check_line
EOF
  } >| "$updated"

  if ! read_schedule "$current" || ! cmp -s "$original" "$current"; then
    echo 'Could not confirm the scrontab is unchanged; nothing installed.' >&2
    exit 1
  fi
  scrontab "$updated"
  if ! scrontab -l | cmp -s "$updated" -; then
    echo 'Could not verify the install; inspect scrontab -l before retrying.' >&2
    exit 1
  fi
  echo 'Backup alert installed; existing entries preserved.'
)
```

If the regular alert is already installed without a job name, use `scrontab -e` to add `#SCRON --job-name=simboard-dev-backup-alert` to its block. Rerunning the installer skips existing entries.

#### Test alert delivery

Leave the dev backup CronJob suspended until the test email arrives.

1. On Perlmutter, create an empty directory under `backup_root` and print the test paths and a time five minutes ahead (UTC):

   ```bash
   test_daily=$(mktemp -d "$backup_root/alert-test.XXXXXX")
   test_log="$backup_root/alerts/simboard-dev-alert-test.log"
   printf 'Test directory: %s\nTest log: %s\n' "$test_daily" "$test_log"
   date -u -d '+5 minutes' '+%M %H'
   ```

2. Run `EDITOR=nano scrontab -e` and copy the entire alert block. In the copy:
   - Set `#SCRON --job-name=simboard-dev-backup-alert-test` so the test does not share the regular alert's singleton dependency.
   - Replace `15 6` with the printed minute and hour, `#SCRON -o` with the test log path, and the final `daily/` argument with the test directory.

   Leave the regular 06:15 UTC entry unchanged.
3. Find the test by name with `squeue --me -q cron -o '%i %j %T %R'`. The test should fail because the directory is empty. Confirm the operator receives the email, remove only the test block with `scrontab -e`, then run:

   ```bash
   rmdir "$test_daily"
   scrontab -l | grep -F 'check-postgres-backup.sh'
   ```

   Confirm only the regular alert remains. Once the rehearsal and email test pass, return to [Configure and enable the backup](#configure-and-enable-the-backup).

For a failed-dump rehearsal, use invalid test credentials and a fresh test directory. A same-day `.ok` would skip the dump.

#### Investigate an alert

Keep existing archives. A Perlmutter outage can stop the checker itself. Check the CronJob, Job logs, and backup storage:

```bash
k describe cronjob postgres-backup
k get jobs
read -r -p 'Failed backup Job: ' job
k logs "job/$job"
du -sh "$backup_root"
```

### Verify a restore

1. Select a successful `postgres-backup` Job, not a manual Job. Match the UTC date in its log to the dump. The [manual restore in #528](https://github.com/E3SM-Project/simboard/issues/528#issuecomment-7640659496) does not count.

   ```bash
   k get jobs -o 'custom-columns=NAME:.metadata.name,OWNER:.metadata.ownerReferences[0].name,MANUAL:.metadata.annotations.cronjob\.kubernetes\.io/instantiate,SUCCEEDED:.status.succeeded'
   read -r -p 'Scheduled backup Job: ' job
   k logs "job/$job"
   read -r -p 'UTC backup date from the log (YYYY-MM-DD): ' backup_date
   dump="$backup_root/daily/simboard-dev-$backup_date.dump"
   test -f "$dump" && test -s "$dump" && test -f "${dump%.dump}.ok"
   ```

2. Create a disposable pod with no Service or PVC. Stop if the dump checks or pod setup fail. Recreate any additional archive roles before restoring; dumps do not include cluster roles.

   ```bash
   image=$(k get deployment/db -o 'jsonpath={.spec.template.spec.containers[?(@.name=="db")].image}')
   restore_owner=$(k exec deployment/db -c db -- printenv POSTGRES_USER)
   restore_db=$(k exec deployment/db -c db -- printenv POSTGRES_DB)
   k run simboard-restore-test --image="$image" --restart=Never --override-type=strategic \
     --overrides='{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsUser":999,"runAsNonRoot":true},"containers":[{"name":"simboard-restore-test","securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}' \
     --command -- sleep infinity
   k wait --for=condition=Ready pod/simboard-restore-test --timeout=120s
   k exec -i pod/simboard-restore-test -- sh -eu -s -- "$restore_owner" "$restore_db" <<'SH'
   mkdir -m 700 /tmp/pgsocket
   export PGHOST=/tmp/pgsocket PGUSER="$1"
   initdb -D /tmp/pgdata -U "$PGUSER" -A trust
   pg_ctl -D /tmp/pgdata -l /tmp/postgres.log -o '-c listen_addresses= -k /tmp/pgsocket' -w start
   psql -X -v ON_ERROR_STOP=1 -d postgres \
     -c 'CREATE ROLE simboard_readonly NOLOGIN;' \
     -c 'CREATE ROLE simboard_dev_backup NOLOGIN;'
   createdb -- "$2"
   SH
   ```

3. Restore in one transaction. Compare the Alembic revision, counts, and grants with the expected dev state.

   ```bash
   k exec -i pod/simboard-restore-test -- pg_restore --exit-on-error --single-transaction \
     -h /tmp/pgsocket -U "$restore_owner" -d "$restore_db" < "$dump"
   k exec pod/simboard-restore-test -- psql -X -v ON_ERROR_STOP=1 \
     -h /tmp/pgsocket -U "$restore_owner" -d "$restore_db" \
     -c 'SELECT version_num FROM public.alembic_version;' \
     -c 'SELECT count(*) FROM public.users;' \
     -c 'SELECT count(*) FROM public.cases;' \
     -c 'SELECT count(*) FROM public.executions;' \
     -c '\dp public.*'
   ```

   After verification, record the Job, dump, date, and results without exposing data. Repeat after PostgreSQL, backup-role, or storage changes.

   ```bash
   install -m 600 "$dump" "$backup_root/verified/" && k delete pod simboard-restore-test
   ```

### Recover the live database and clean up an old claim

1. **Pause writes.** Record the backend replica count and enabled ingestion and backup CronJobs before pausing them. If the shell is lost, restore `backend_replicas` and `resume_jobs` from that record. Stop other writers, wait for active Jobs, and notify operators or pause the checker with `scrontab -e`.

   ```bash
   k get cronjobs
   backend_replicas=$(k get deployment/backend -o 'jsonpath={.spec.replicas}')
   read -r -a resume_jobs -p 'Enabled ingestion and backup CronJobs (space-separated): '
   (
     for job in "${resume_jobs[@]}"; do
       k patch "cronjob/$job" --type=merge -p '{"spec":{"suspend":true}}' || exit 1
     done
     k scale deployment/backend --replicas=0
   ) && k get jobs,pods
   ```

   If the old DB is readable, take a final dump before stopping it. Keep it outside `daily/`; this is not a scheduled backup.

   ```bash
   fresh_dump=$(mktemp "$backup_root/simboard-dev-final.XXXXXX") &&
     k exec deployment/db -c db -- sh -ec 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
       >| "$fresh_dump" && test -s "$fresh_dump" &&
     k exec -i deployment/db -c db -- pg_restore --list < "$fresh_dump"
   ```

2. **Restore to a new claim.** Keep the old claim. Prepare a standalone pod manifest with the live DB image, numeric owner, `simboard-db` Secret, `/var/lib/postgresql/data` mount, and `PGDATA`. Mount only the new claim and omit labels matching the live `db` Service.

   ```bash
   k get deployment/db -o yaml
   k get pvc
   read -r -p 'Replacement pod manifest: ' replacement_manifest
   read -r -p 'Replacement pod name: ' replacement_pod
   read -r -p 'Verified dump to restore: ' dump
   test -f "$dump" && test -s "$dump"
   k scale deployment/db --replicas=0
   k get pods
   k create -f "$replacement_manifest" &&
     k wait --for=condition=Ready "pod/$replacement_pod" --timeout=120s
   k exec -it "pod/$replacement_pod" -- sh -ec \
     'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

   On the empty DB, create the backup login with the password from `simboard-dev-backup-db`. Recreate any other archive roles and live logins before restoring. Existing data directories are not reinitialized on startup.

   ```sql
   CREATE ROLE simboard_dev_backup LOGIN;
   \password simboard_dev_backup
   \q
   ```

   ```bash
   k exec -i "pod/$replacement_pod" -- sh -ec \
     'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_restore --exit-on-error --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
     < "$dump"
   ```

3. **Verify and switch.** Run the [restore SQL checks](#verify-a-restore) in the replacement pod's `psql` session. Test TCP authentication with each live login. Do not keep the drill's socket-only listener or `trust` rules.

   ```bash
   replacement_ip=$(k get pod "$replacement_pod" -o 'jsonpath={.status.podIP}')
   replacement_db=$(k exec "pod/$replacement_pod" -- printenv POSTGRES_DB)
   read -r -p 'Live backend database login: ' backend_db_user
   (
     for login in "$backend_db_user" simboard_dev_backup; do
       k exec -it "pod/$replacement_pod" -- psql -X -W -v ON_ERROR_STOP=1 \
         -h "$replacement_ip" -U "$login" -d "$replacement_db" -c 'SELECT 1' || exit 1
     done
   )
   ```

   Delete the isolated pod before mounting its claim in `db`. Change only the claim reference and confirm it points to the new PVC before scaling up.

   ```bash
   k delete "pod/$replacement_pod" --wait=true
   k edit deployment/db
   k get deployment/db -o 'jsonpath={.spec.template.spec.volumes[*].persistentVolumeClaim.claimName}{"\n"}'
   ```

   ```bash
   k scale deployment/db --replicas=1 && k rollout status deployment/db --timeout=5m
   k get endpointslices -l kubernetes.io/service-name=db
   k scale deployment/backend --replicas="$backend_replicas" &&
     k rollout status deployment/backend --timeout=5m
   curl -fsS https://simboard-dev-api.e3sm.org/api/v1/health
   ```

4. **Resume only after SimBoard reads the expected data.** Resume the previously enabled jobs, re-enable the checker if paused, and confirm it passes after the next scheduled run.

   ```bash
   for job in "${resume_jobs[@]}"; do
     k patch "cronjob/$job" --type=merge -p '{"spec":{"suspend":false}}' || break
   done
   ```

5. **Delete the old claim only after a scheduled backup restore is verified and recorded.** Confirm the replacement is live. Check the old claim's namespace, UID, PV, reclaim policy, and references (including suspended workloads). If any check is inconclusive, keep it.

   ```bash
   read -r -p 'Old PVC name: ' old_claim
   k get pvc "$old_claim" -o 'custom-columns=NS:.metadata.namespace,NAME:.metadata.name,UID:.metadata.uid,PV:.spec.volumeName'
   old_pv=$(k get pvc "$old_claim" -o 'jsonpath={.spec.volumeName}')
   k get pv "$old_pv" -o 'custom-columns=PV:.metadata.name,RECLAIM:.spec.persistentVolumeReclaimPolicy'
   workloads=$(k get pods,deployments,statefulsets,daemonsets,replicasets,jobs,cronjobs -o json) &&
     jq -r --arg claim "$old_claim" '.items[]
       | select(.kind != "ReplicaSet" or .spec.replicas != 0)
       | select(any(.. | objects | .persistentVolumeClaim?.claimName?; . == $claim))
       | "\(.kind)/\(.metadata.name)"' <<< "$workloads"
   ```

   The query must succeed with no output. It ignores zero-replica ReplicaSets; keep the claim if an older revision still needs it for rollback. Otherwise run `k delete pvc "$old_claim"`. Do not delete the PV directly.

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
