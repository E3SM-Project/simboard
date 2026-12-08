<p align="center">
  <span style="display:inline-block; background:#ffffff; padding:16px 24px; border-radius:12px;">
    <img src="frontend/public/logos/simboard-logo-full-white-bg.png" alt="SimBoard logo" width="360" />
  </span>
</p>

<p align="center">
  <a href="https://github.com/E3SM-Project/simboard/actions/workflows/build-backend-dev.yml"><img src="https://github.com/E3SM-Project/simboard/actions/workflows/build-backend-dev.yml/badge.svg" alt="Backend CI"></a>
  <a href="https://github.com/E3SM-Project/simboard/actions/workflows/build-frontend-dev.yml"><img src="https://github.com/E3SM-Project/simboard/actions/workflows/build-frontend-dev.yml/badge.svg" alt="Frontend CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License: Apache 2.0"></a>
</p>

## Overview

SimBoard is an E3SM web platform for finding, understanding, and comparing
model simulations. Browse cases and individual runs (called *executions* in
SimBoard), inspect their configuration, provenance, and related artifacts, and
compare execution metadata side by side. Open associated performance results
in PACE when a direct link is available, or search PACE from the execution
page. The Diagnostics workspace lets you compare supported published plots.
SimBoard links to published results rather than serving raw model output.

## Why SimBoard Exists

E3SM researchers and developers compare simulations to understand how changes
in model setup or code affect results. SimBoard brings configurations,
provenance, and links to diagnostics together so they can interpret differences
and reproduce experiments.

## Current Capabilities

- Ingest packaged simulation archives into normalized case and execution records
- Support automated performance metadata ingestion with configurations for Perlmutter (NERSC),
  Chrysalis (LCRC), and Compy (PNNL). See [Ingestion Coverage](docs/user/ingestion-coverage.md).
- Browse executions and cases from the UI
- View case details, execution details, artifacts, and external links
- Compare selected executions side by side
- Preserve provenance such as machine, Git metadata, HPC username, artifacts, and external links
- Resolve PACE experiment links from execution IDs
- Support browser-based GitHub auth and service-account token auth for privileged automation

## System Summary

SimBoard is organized as a React frontend, a FastAPI backend, and PostgreSQL-backed persistence. Together they handle metadata ingestion, normalization, browsing, comparison, provenance, and authenticated upload workflows.

For architecture diagrams, API/data-flow detail, and contributor-oriented system context, see [docs/developer/index.md](docs/developer/index.md).

## API

The REST API is served from a dedicated `-api` subdomain, **not** from the
frontend origin. The route prefix is `/api/v1` (`API_BASE` in
`backend/app/api/version.py`). The frontend resolves the API origin from the
`VITE_API_BASE_URL` build variable.

| Environment | API base URL                               | Notes                                      |
| ----------- | ------------------------------------------ | ------------------------------------------ |
| Dev         | `https://simboard-dev-api.e3sm.org/api/v1` | Frontend: `https://simboard-dev.e3sm.org/` |
| Prod        | `https://simboard-api.e3sm.org/api/v1`     | Frontend: `https://simboard.e3sm.org/`     |

- OpenAPI schema: `/openapi.json` (e.g. `https://simboard-dev-api.e3sm.org/openapi.json`)
- Interactive docs (Swagger UI): `/docs`

Requests to `https://simboard-dev.e3sm.org/api/...` (the frontend origin) return
`404`; use the `-api` subdomain above.

## Technology At A Glance

- Frontend: React, TypeScript, Vite, React Router, TanStack Query, Tailwind CSS, shadcn/ui
- Backend: FastAPI, Pydantic, SQLAlchemy, Alembic
- Database: PostgreSQL
- Auth: GitHub OAuth for browser flows, API tokens for service accounts
- Tooling: `uv`, `pnpm`, `ruff`, `ty`, `eslint`, `prettier`, `pre-commit`
- CI/CD: GitHub Actions plus NERSC-focused deployment/build docs under `docs/`

## Documentation Map

- Hosted docs: <https://simboard.readthedocs.io/>
- API base URLs and OpenAPI/Swagger endpoints: [API](#api)
- Local docs preview: `make docs-serve`
- Contributor guide: [docs/developer/index.md](docs/developer/index.md)
- Contribution workflow: [CONTRIBUTING.md](CONTRIBUTING.md)
- Backend details: [backend/README.md](backend/README.md)
- Frontend details: [frontend/README.md](frontend/README.md)
- Docs index: [docs/README.md](docs/README.md)
- CI/CD and deployment docs: [docs/cicd/README.md](docs/cicd/README.md)

## How to Contribute

Start with [CONTRIBUTING.md](CONTRIBUTING.md) for issue, branch, commit, PR, and validation expectations. If you are new to the repo, use the contributor guide at [docs/developer/index.md](docs/developer/index.md) for local setup, architecture, and development workflow.

## License

Apache License 2.0 — see [LICENSE](LICENSE).
