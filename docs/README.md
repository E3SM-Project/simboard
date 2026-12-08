# SimBoard Docs

SimBoard is an E3SM web platform for finding, understanding, and comparing
model simulations. Browse cases and individual runs (called *executions*),
compare published diagnostic plots, and find performance results in PACE.

Researchers and developers compare simulations to see how changes in model
setup or code affect results. SimBoard brings configurations, provenance, and
links to published results together to help them interpret differences and
reproduce experiments. It does not serve raw model output.

## For Users

- [Find and compare executions](user/index.md#find-and-compare-executions)
- [Compare diagnostic plots](user/compare-diagnostics.md)
- [Publish zppy diagnostics links](user/diagnostics.md)
- [Check ingestion coverage](user/ingestion-coverage.md)
- [Upload a performance archive](user/manual-upload.md)

## For Contributors

- [Developer guide](developer/index.md)
- [Contribution workflow](https://github.com/E3SM-Project/simboard/blob/main/CONTRIBUTING.md)
- [Metadata ingestion architecture](architecture/metadata-ingestion.md)

## For Backend Developers

- [Backend guide](backend/README.md)

## For Frontend Developers

- [Frontend guide](frontend/README.md)

## For Operations and Deployment

- [CI/CD overview](cicd/README.md)
- [Operations overview](operations/index.md)
- [Deployment reference](operations/deployment-and-release.md)
- [NERSC Spin runbook](operations/nersc-spin-runbook.md)
- [HPC token and service-account auth](operations/hpc-api-token-authentication.md)
- [Read-only database access](operations/read-only-database-access.md)
- [Ingestion operations](operations/setup-ingestion-operations.md)
- [Ingestion operations testing](operations/test-ingestion-operations.md)
