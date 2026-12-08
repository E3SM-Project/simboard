# Operations

Follow the section that matches the work you are doing.

## Deploy the SimBoard service

1. [Deployment and Release Guide](deployment-and-release.md) — build, release, migrate, and roll back.
2. [NERSC Spin Ingestion Operations Runbook](nersc-spin-runbook.md) — configure the NERSC Spin service, secrets, mounts, and NERSC ingestion CronJobs.
3. [Spin Helm rehearsal](spin-helm-rehearsal.md) — test a fresh Helm install and upgrade without changing the running dev deployment.

## Add or operate an HPC site job

1. [HPC API Token Authentication](hpc-api-token-authentication.md) — create the service account and token used by the job.
2. [Test Ingestion Operations](test-ingestion-operations.md) — validate provisioning, refresh, API environments, and generated cron configuration in an isolated test deployment.
3. [Set Up Ingestion Operations](setup-ingestion-operations.md) — provision remote-site operations, configure protected environments and cron jobs, and run v3 backfill or diagnostics discovery.

## Database access

- [Read-Only Database Access](read-only-database-access.md) — SSH-tunneled PostgreSQL access for the read-only account.
