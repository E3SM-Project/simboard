# Spin Helm rehearsal

Rehearse the fresh Helm install for [#304](https://github.com/E3SM-Project/simboard/issues/304) in `simboard-test`. Leave the running `simboard` namespace and production unchanged. The chart uses fixed resource names, so a different release name in `simboard` is not enough.

## 1. Create the namespace and PVC in Rancher

1. Open the [Spin Rancher dashboard](https://rancher2.spin.nersc.gov/), select the **development** cluster, and go to **Cluster → Projects/Namespaces**. Under the **E3SM** project, click **Create Namespace** and name it `simboard-test`. Use **Group by Project** if needed.
2. Set the namespace filter to **`simboard-test`**. Go to **Storage → PersistentVolumeClaims → Create** and set:

   | Field         | Value                                     |
   | ------------- | ----------------------------------------- |
   | Name          | `db-simboard-test-pvc`                    |
   | Storage class | Spin NFS class, such as `nfs-client-vast` |
   | Access mode   | Single Node Read/Write (`ReadWriteOnce`)  |
   | Capacity      | `1Gi` or more                             |

   Provision new storage; do not select a live dev volume. If Rancher cannot create the namespace or claim, contact the project administrator. Do not switch to `simboard`.

## 2. Provision test Secrets

On a Perlmutter login node, load the Spin module in the shell you'll use for the rehearsal:

```bash
module load spin/2.0
rancher --version
```

If you haven't logged in yet or your token expired, follow [NERSC's Rancher CLI login instructions](https://docs.nersc.gov/services/spin/cli/#generate-the-api-credentials-login) and select the **E3SM project on the development cluster**. Verify that the CLI can see the rehearsal PVC before creating any Secrets:

```bash
rancher kubectl -n simboard-test get pvc db-simboard-test-pvc
```

From the repo root, create both Secret entries in one command:

```bash
secrets=deploy/spin/dev/storage/secrets
rancher kubectl -n simboard-test create \
  -f "$secrets/simboard-backend-env.template.yaml" \
  -f "$secrets/simboard-db.template.yaml"
```

1. In Rancher, go to **Storage → Secrets** in `simboard-test`. Open `simboard-db` and `simboard-backend-env` with **⋮ → Edit Config**. Fill the missing values with test credentials. Verify both connection URLs use the namespace-local `db` Service and test databases, with credentials matching the test Postgres Secret. `DATABASE_URL` must name the database provisioned by `POSTGRES_DB`; migrations run on startup. Replace `DOMAIN_URL`, `FRONTEND_*`, and `GITHUB_REDIRECT_URL` with test URLs. Keep `ENV=production` so the container reads settings from the Secret, and `ENVIRONMENT=dev` for the test environment. Use test OAuth credentials. See the [Secret key reference](nersc-spin-runbook.md#prerequisites-create-first). Never use dev or production database credentials.
2. In **Storage → Secrets**, check for `registry-nersc`. If missing, create a **Registry** Secret with that name, server `registry.nersc.gov`, and authorized pull credentials. The rehearsal checks the Services inside the cluster, so you don't need to create custom DNS records or provision a certificate for public HTTPS.
3. Skip the ingestion Secrets while the CronJobs are suspended. Do not install Helm until the required Secrets are populated. If you fill templates locally instead of in Rancher, keep the filled files outside Git.

## 3. Set rehearsal values

Create or edit `$HOME/simboard-test.values.yaml`. Use test-only hostnames; they don't need to resolve for the internal health checks. Set `spin.runAsUser` to your authorized numeric NERSC UID and `rancherUserId` to your Rancher user ID (not your API token). Do not edit `deploy/spin/dev/values.yaml` or put credentials in the override file.

```yaml
rancherUserId: "REPLACE_WITH_RANCHER_USER_ID"
spin:
  runAsUser: null # Replace with your numeric NERSC UID.
images:
  backend:
    tag: sha-ded416e
  frontend:
    tag: dev
existingDbClaim: db-simboard-test-pvc
ingress:
  frontendHost: simboard-test.example.org
  backendHost: simboard-test-api.example.org
  aliasHost: lb.simboard-test.development.svc.spin.nersc.org
cronJobs:
  suspend: true
```

For the rehearsal, install the older backend image from [dev build #126](https://github.com/E3SM-Project/simboard/actions/runs/47904445900), then upgrade to the newer one from [dev build #128](https://github.com/E3SM-Project/simboard/actions/runs/48168025862). Both are published to the NERSC registry. No new build or push is needed.

**The dev frontend image points to the live dev API.** Check the test Services directly; don't use the browser app for login or writes. Testing the browser against the test API would require a separate frontend build.

Keep `ingress.aliasHost` as shown. Spin's `ING-002` admission policy requires the namespace-specific host on the Ingress, even if the test hostnames do not use CNAMEs.

## 4. Preview and install with Helm

Helm needs its own Kubernetes connection even if `rancher kubectl` works. In Rancher, go to **Cluster Management**, open the **development** cluster menu, and select **Download KubeConfig**. Save it privately on Perlmutter as `$HOME/.kube/development.yaml`; do not put it in Git. See [Rancher's kubeconfig instructions](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/manage-clusters/access-clusters/use-kubectl-and-kubeconfig).

Check the connection before installing. The namespace should not already have a `simboard-test` Helm release:

```bash
kubeconfig="$HOME/.kube/development.yaml"
chmod 600 "$kubeconfig"
helm list --kubeconfig "$kubeconfig" -n simboard-test
```

Stop if the connection fails or the release already exists. Confirm the Rancher CLI also targets the development cluster. From the repo root, in Bash, set `TEST_VALUES` only if you saved the override somewhere other than the default path:

```bash
chart=deploy/spin
test_values="${TEST_VALUES:-$HOME/simboard-test.values.yaml}"
args=(--kubeconfig "$kubeconfig" -n simboard-test
  -f "$chart/dev/values.yaml" -f "$test_values")
rendered=$(mktemp)
helm lint "$chart" "${args[@]}" &&
  helm template simboard-test "$chart" "${args[@]}" >| "$rendered"
```

Stop if Helm reports an error. Confirm the render targets `simboard-test`, uses the test hosts and PVC, and suspends the CronJobs. It must not create Secrets, PVCs, or `LoadBalancer` Services. In Rancher, confirm the test backend Secret has no live dev URLs. Run a server-side dry run:

```bash
rancher kubectl -n simboard-test apply --dry-run=server -f "$rendered"
```

Install only if the dry run passes:

```bash
helm install simboard-test "$chart" "${args[@]}" --wait
```

## 5. Verify, upgrade, and clean up

**Check the test Services.** Both health requests should return `200`. This checks the app inside the cluster, not public HTTPS.

```bash
rancher kubectl -n simboard-test rollout status deployment/backend --timeout=5m
rancher kubectl -n simboard-test logs deployment/backend -c migrate
rancher kubectl -n simboard-test exec deployment/backend -c backend -- python -c \
  'from urllib.request import urlopen; print(urlopen("http://frontend/health", timeout=5).status); print(urlopen("http://backend:8000/api/v1/health", timeout=5).status)'
```

**Create a test marker and upgrade.** Use a published backend `sha-…` tag different from the installed tag. Keep the CronJobs suspended.

```bash
test_psql() {
  rancher kubectl -n simboard-test exec -i deployment/db -- sh -ec \
    'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
}
test_psql <<'SQL'
CREATE TABLE IF NOT EXISTS helm_rehearsal_marker (id integer PRIMARY KEY);
INSERT INTO helm_rehearsal_marker VALUES (1) ON CONFLICT DO NOTHING;
SQL
pvc_uid=$(rancher kubectl -n simboard-test get pvc db-simboard-test-pvc -o jsonpath='{.metadata.uid}')
```

If you installed the older image from step 3, upgrade to the newer image as shown:

```bash
backend_tag=sha-2a96aa8
[[ "$backend_tag" =~ ^sha-[0-9a-f]+$ ]] &&
  helm upgrade simboard-test "$chart" "${args[@]}" --set-string "images.backend.tag=$backend_tag" --wait
```

**Confirm the upgrade.** Wait for the backend rollout even if Helm reports `deployed`: this Deployment allows its single replica to be temporarily unavailable. Both the Deployment and the ready pod should show the chosen tag. Also expect an unchanged PVC UID, a row with `id = 1`, suspended CronJobs, and no Jobs.

```bash
rancher kubectl -n simboard-test rollout status deployment/backend --timeout=5m
rancher kubectl -n simboard-test get deployment backend \
  -o 'custom-columns=NAME:.metadata.name,IMAGE:.spec.template.spec.containers[0].image'
rancher kubectl -n simboard-test get pods \
  -l 'workload.user.cattle.io/workloadselector=apps.deployment-simboard-test-backend' \
  -o 'custom-columns=NAME:.metadata.name,IMAGE:.spec.containers[0].image,READY:.status.containerStatuses[0].ready'
test "$pvc_uid" = "$(rancher kubectl -n simboard-test get pvc db-simboard-test-pvc -o jsonpath='{.metadata.uid}')" && echo 'PVC unchanged'
printf 'SELECT id FROM helm_rehearsal_marker;\n' | test_psql
rancher kubectl -n simboard-test get cronjobs,jobs
```

If the rollout times out, inspect the new pod's `migrate` and `backend` logs before retrying. If the Deployment image is incorrect, rerun the upgrade with the clean tag. Once the new pod is ready, repeat the two health checks.

### Clean up after verification

1. Uninstall only the rehearsal release:

   ```bash
   helm uninstall simboard-test --kubeconfig "$kubeconfig" -n simboard-test --wait
   rm -f "$rendered"
   ```

2. In Rancher, open **development → Cluster → Projects/Namespaces**. Under **E3SM**, find **`simboard-test`**, then choose **⋮ → Delete**. Confirm the name is `simboard-test`, not `simboard`, and that nothing else uses the namespace. This removes its Secrets and PVC, so delete it only once the test data is disposable. No separate Secret, PVC, or DNS cleanup is needed for this rehearsal.
