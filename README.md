# CareCircle on Azure

CareCircle coordinates family care for an aging parent or a relative recovering from surgery: shared tasks with fair rotation, daily check-ins with escalation, medications, shared expenses, and voice notes from appointments turned into summaries and tasks.

This repo is a **Azure learning lab**: the application is complete and ready to run,
and the infrastructure is yours to build, starting from the code build and image push to **Azure Container Registry**.

- **Plan:** [docs/PLAN.md](docs/PLAN.md). Read it first; Phase 1 is "code build → Azure Container Registry".
- **App:** `app/backend` (Python FastAPI: API, worker and jobs in one image) and `app/web` (static SPA on nginx).
- **Infra (you):** `infra/`, `.github/workflows/`, `deploy/`.

## Run it locally (no cloud needed)
```bash
docker compose up --build
# Web:      http://localhost:8080
# API docs: http://localhost:8081/api/docs
```
Local mode uses PostgreSQL, Redis (also used as the queue) and the local filesystem.
AI steps fall back to simple heuristics, so everything works without cloud credentials.
Set `CLOUD_PROVIDER=azure` and the variables in the plan's *Image contract* to use real Azure services.

## Images to build
| Image | Context | Dockerfile |
|---|---|---|
| `carecircle-backend` | `app/backend` | `app/backend/Dockerfile` |
| `carecircle-web` | `app/web` | `app/web/Dockerfile` |

Build for `linux/amd64` (your runners and nodes), pass `--build-arg GIT_SHA=<commit>`,
tag with the commit SHA, and deploy by **digest**.

## Layout
```
app/
  backend/      FastAPI app, worker, scheduled jobs, Dockerfile
  web/          SPA + nginx template, Dockerfile
docs/PLAN.md    the step-by-step lab plan
infra/          ← you: Terraform, native IaC, code-based IaC, bootstrap
deploy/         ← you: Helm chart
.github/        ← you: workflows (build → scan → push → deploy)
```
