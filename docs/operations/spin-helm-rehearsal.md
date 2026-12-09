# Spin Helm rehearsal

Rehearse the fresh Helm install for [#304](https://github.com/E3SM-Project/simboard/issues/304) in `simboard-test`. Leave the running `simboard` namespace and production unchanged. The chart uses fixed resource names, so a different release name in `simboard` is not enough.

## 1. Create the namespace and PVC in Rancher

1. Open the [Spin Rancher dashboard](https://rancher2.spin.nersc.gov/), select the **development** cluster, and go to **Cluster → Projects/Namespaces**. Under the **E3SM** project, click **Create Namespace** and name it `simboard-test`. Use **Group by Project** if needed.
2. Set the namespace filter to **`simboard-test`**. Go to **Storage → PersistentVolumeClaims → Create** and set:

   | Field | Value |
   | --- | --- |
   | Name | `db-simboard-test-pvc` |
   | Storage class | Spin NFS class, such as `nfs-client-vast` |
   | Access mode | Single Node Read/Write (`ReadWriteOnce`) |
   | Capacity | `1Gi` or more |

   Provision new storage; do not select a live dev volume. If Rancher cannot create the namespace or claim, contact the project administrator. Do not switch to `simboard`.

## 2. Provision test Secrets and DNS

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

1. In Rancher, go to **Storage → Secrets** in `simboard-test`. Open `simboard-db` and `simboard-backend-env` with **⋮ → Edit Config**. Fill the missing values with test credentials. Verify both connection URLs use the namespace-local `db` Service and test databases, with credentials matching the test Postgres Secret. `DATABASE_URL` must name the database provisioned by `POSTGRES_DB`; migrations run on startup. Replace `DOMAIN_URL`, `FRONTEND_*`, and `GITHUB_REDIRECT_URL` with test URLs. Use test OAuth credentials. See the [Secret key reference](nersc-spin-runbook.md#prerequisites-create-first). Never use dev or production database credentials.
2. In **Storage → Secrets**, check for `registry-nersc`. If missing, create a **Registry** Secret with that name, server `registry.nersc.gov`, and authorized pull credentials. Create a **TLS Certificate** Secret named `simboard-tls-cert` with a certificate and private key for the two dedicated test hosts. Arrange DNS for those hosts using the [Spin custom DNS guidance](https://docs.nersc.gov/services/spin/connecting/#https-access-and-custom-dns-names).
3. Skip the ingestion Secrets while the CronJobs are suspended. Do not install Helm until the required Secrets are populated. If you fill templates locally instead of in Rancher, keep the filled files outside Git.

## 3. Set rehearsal values

Create `$HOME/simboard-test.values.yaml` with the YAML below, replacing both example hostnames. If the file already exists, edit it in place. Do not edit `deploy/spin/dev/values.yaml` or put credentials in the override file.

```yaml
images:
  backend:
    tag: dev
  frontend:
    tag: dev
existingDbClaim: db-simboard-test-pvc
ingress:
  frontendHost: simboard-test.example.org
  backendHost: simboard-test-api.example.org
  aliasHost: ""
cronJobs:
  suspend: true
```

Use the published `dev` tags as shown, or pin `sha-<commit>` tags from the [dev build logs](deployment-and-release.md#dev-builds-push-to-main). No new build or registry push is needed.

**The dev frontend image points to the live dev API.** Check the two test HTTPS health endpoints directly; don't use the browser app for login or writes. Testing the browser against the test API would require a separate frontend build.

Leave `ingress.aliasHost` empty unless your DNS setup needs a Spin alias. Use `lb.simboard-test.development.svc.spin.nersc.org` if needed, never the live dev alias.

## 4. Preview and install with Helm

[Configure Helm for Spin](https://docs.nersc.gov/services/spin/helm/). Set `SPIN_DEV_CONTEXT` to the development kubeconfig context, `NERSC_UID` to your authorized numeric UID, and `RANCHER_USERID` to your Rancher user ID. Confirm the Rancher CLI project and Helm context both target Spin development. From the repo root, in Bash:

```bash
chart=deploy/spin
test_values="${TEST_VALUES:-$HOME/simboard-test.values.yaml}"
args=(--kube-context "${SPIN_DEV_CONTEXT:?}" -n simboard-test
  -f "$chart/dev/values.yaml" -f "$test_values"
  --set "spin.runAsUser=${NERSC_UID:?}" --set-string "rancherUserId=${RANCHER_USERID:?}")
rendered=$(mktemp)
helm lint "$chart" "${args[@]}" &&
  helm template simboard-test "$chart" "${args[@]}" > "$rendered"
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

1. In Rancher under **Workloads → Pods**, check that the test pods are ready and the backend's `migrate` init container succeeded. Use `curl -fsS` against the test frontend's `/health` and the test API's `/api/v1/health` over HTTPS.
2. Write a disposable record directly to the test database, not through the browser app. Select another published backend commit tag in the override and run `helm upgrade simboard-test "$chart" "${args[@]}" --wait`. Verify the new image, the same PVC and record, and that no ingestion Jobs started.
3. Run `helm uninstall simboard-test -n simboard-test --kube-context "${SPIN_DEV_CONTEXT:?}"`, then `rm -f "$rendered"`. Helm does not delete the separately provisioned resources. Once the test data is disposable, remove the test PVC and Secrets in Rancher, and retire the test DNS records if no longer needed.
