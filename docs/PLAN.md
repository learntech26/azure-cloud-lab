# Azure Cloud Lab: CareCircle

A hands-on lab for learning Azure end to end, built around a real application.
**The application code is already written** (in `app/`). **Your job is the
infrastructure**, starting from the code build: registry, pipelines, network,
identity, platform, data, AI, security and operations. Everything is built with
**test and destroy**.

| Who | Owns |
|---|---|
| Claude (generated) | `app/backend`, `app/web`, `docker-compose.yml`. Ask for changes when infra needs them. |
| You | `infra/`, `.github/workflows/`, `deploy/` (Helm), runner images, everything in Azure |

This repo stays strictly on Azure. No resources from other clouds.

---

## 1. The application: CareCircle, care coordination for families

When a parent ages or someone is recovering from surgery, siblings and relatives
coordinate through a chaotic group chat. CareCircle gives the family one place for:

- **Circles** with invite codes: organizer + family members
- **Tasks** (appointments, errands, refills, visits) with **fair-rotation** assignment
- **Daily check-ins**. If nobody checks in, a job emails everyone (Communication Services)
- **Medications** with refill reminders
- **Shared expenses** with an equal-split balance
- **Voice notes**: record after a doctor visit → stored in Blob → Service Bus → worker
  transcribes (Azure OpenAI) → summary + action items → tasks auto-created and assigned
- **Care-load view** (who is doing the work), cached in Redis
- **Activity feed** in Cosmos DB

### Components (2 images)

| Image | Role | Command | Port |
|---|---|---|---|
| `carecircle-backend` | API | default (`uvicorn app.main:app`) | 8080 |
| `carecircle-backend` | Worker (Service Bus consumer) | `python -m app.worker` | metrics on 9100 |
| `carecircle-backend` | CronJob: missed check-ins | `python -m app.jobs checkin-escalation` | – |
| `carecircle-backend` | CronJob: refills | `python -m app.jobs refill-reminders` | – |
| `carecircle-web` | SPA on nginx (proxies `/api`) | default | 8080 |

Run locally first: `docker compose up --build` → http://localhost:8080
(API docs http://localhost:8081/api/docs). Upload a `.txt` file as a "voice note" to
test the pipeline without audio.

---

## 2. Image contract (what infra must provide)

| Path | Use |
|---|---|
| `GET /healthz` | liveness |
| `GET /readyz` | readiness: **503** if PostgreSQL or Redis is unreachable |
| `GET /metrics` | Prometheus (API 8080, worker 9100) |
| `GET /api/info` | smoke test |

### Environment variables: backend
| Variable | Example | Notes |
|---|---|---|
| `APP_NAME`, `APP_ENV` | `carecircle`, `dev` | `header` auth refused outside local/dev |
| `CLOUD_PROVIDER` | `azure` | |
| `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_FEDERATED_TOKEN_FILE` | | injected by **AKS Workload Identity** (label the pod `azure.workload.identity/use: "true"`) |
| `DATABASE_URL` **or** `DB_HOST`/`DB_PORT`/`DB_NAME`/`DB_USER`/`DB_PASSWORD`/`DB_SSLMODE` | PostgreSQL Flexible Server | password from Key Vault via the CSI driver |
| `REDIS_URL` | `rediss://:<key>@<name>.redis.cache.windows.net:6380/0` | TLS port |
| `AUTH_MODE`, `JWT_JWKS_URL`, `JWT_ISSUER`, `JWT_AUDIENCE` | Entra External ID tenant values | |
| `STORAGE_ACCOUNT_URL`, `STORAGE_CONTAINER` | `https://stcarecircledev.blob.core.windows.net`, `voice-notes` | |
| `SERVICEBUS_NAMESPACE`, `SERVICEBUS_QUEUE` | `sb-carecircle-dev.servicebus.windows.net`, `voice-notes` | set `maxDeliveryCount` (DLQ is built in) |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_VERSION` | `https://<name>.openai.azure.com`, `2024-10-21` | |
| `AZURE_OPENAI_CHAT_DEPLOYMENT` | your chat model deployment name | unset = heuristic summary |
| `AZURE_OPENAI_TRANSCRIBE_DEPLOYMENT` | your transcription deployment (e.g. a whisper/transcribe model) | check regional availability |
| `COSMOS_ENDPOINT`, `COSMOS_DATABASE`, `COSMOS_CONTAINER` | `https://<acct>.documents.azure.com`, `carecircle`, `activity` | partition key **`/circleId`**; unset = SQL table |
| `ACS_ENDPOINT`, `ACS_SENDER` | Communication Services endpoint + verified sender | unset = log only |

### Environment variables: web
`API_UPSTREAM` (`http://carecircle-backend.carecircle.svc.cluster.local:8080`), `AUTH_MODE`.

### Azure RBAC per workload (managed identity per workload per env; turn off keys everywhere)
| Workload | Data-plane roles |
|---|---|
| API | Storage Blob Data Contributor (container scope), Azure Service Bus Data Sender (queue), Cosmos DB Built-in Data Contributor (SQL role assignment) |
| Worker | Storage Blob Data Reader, Azure Service Bus Data Receiver, Cognitive Services OpenAI User, Cosmos DB Built-in Data Contributor |
| Jobs | permission to send email through the ACS resource (start with Contributor on that one resource, then narrow it with a custom role) |

---

## 3. Target architecture

```
Internet
  └─ Traffic Manager (priority: Canada Central → Canada East)        ← "GTM" drill
      └─ Front Door Premium + WAF policy (managed rules, rate limit)   ← global edge / "ASM"
          └─ Application Gateway WAF v2 (public IP locked to the Front Door service tag + X-Azure-FDID check)  ← "LTM"
              ├─ /        → AKS ingress (App Gateway for Containers or AGIC) → web pods
              └─ /api/*   → API Management (internal VNet mode, Developer tier) → AKS internal LB → backend pods
Hub VNet: Azure Firewall (Basic), Bastion, Private DNS Resolver, private DNS zones (privatelink.*)
Spoke VNet per env (peered to hub, UDR 0.0.0.0/0 → Firewall):
  snet-appgw | snet-apim | snet-aks-nodes (Azure CNI Overlay) | snet-pe (private endpoints) |
  snet-postgres (delegated) | snet-runners
Private endpoints: Storage, Key Vault, ACR (Premium), Cosmos, Service Bus (Premium only), Redis, OpenAI
No public IPs on VMs; admin access via Bastion / AKS command invoke.
```

---

## 4. Environments and teams

Management groups: `mg-carecircle` → `mg-nonprod` → subscriptions `sub-dev`, `sub-qa`, `sub-uat`.
(To save cost you can use one subscription with resource groups `rg-*-dev/qa/uat` and RBAC per RG.)

| Entra group | dev | qa | uat |
|---|---|---|---|
| `grp-carecircle-dev` | Contributor (no RBAC writes) + AKS RBAC Writer (namespace) | Reader | none |
| `grp-carecircle-qa` | Reader | Contributor on app RGs + AKS RBAC Writer | Reader |
| `grp-carecircle-uat` | none | Reader | Reader + release approval in GitHub |
| `grp-carecircle-platform` | **eligible** Owner via PIM (1–4 h) | same | same |

- Create 2–3 test users per group and log in as them to prove what's denied.
- AKS: Entra integration + **Azure RBAC for Kubernetes**, local accounts disabled.
- PIM needs Entra ID P2 and Conditional Access needs P1; use the free trial when you get to them.

---

## 5. Step-by-step plan

### Phase 0: Foundation (persistent, about $0–2/month)
- [ ] Management groups, subscriptions (or RGs), Entra groups, test users, role assignments.
- [ ] Budgets with action-group alerts per subscription; Cost Management exports.
- [ ] **Bicep** `infra/bootstrap/state.bicep`: Storage Account for Terraform state (TLS 1.2, no public blob access, versioning, soft delete, `allowSharedKeyAccess: false`) → Terraform `azurerm` backend with `use_azuread_auth = true`.
- [ ] Entra app registration + **federated credentials** for GitHub (`repo:learntech26/azure-cloud-lab:environment:dev|qa|uat`).
- [ ] DNS zone `azure.yourdomain.com` (Azure DNS), delegated from your registrar.

### Phase 1: Code build → ACR  ← **start here**
Goal: every push builds both images and stores them in ACR, with no secrets in GitHub.
- [ ] Terraform `infra/terraform/registry`: ACR (start with **Basic**, switch to **Premium** in Phase 2 for private endpoint + geo-replication), `admin_enabled = false`, retention policy for untagged manifests (Premium).
- [ ] Give the GitHub federated identity **AcrPush** on the registry (nothing else).
- [ ] Workflow `.github/workflows/build.yml` (GitHub-hosted first):
  1. `azure/login` with OIDC (client-id, tenant-id, subscription-id, **no secret**)
  2. `az acr login --name <acr>`
  3. `docker buildx build --platform linux/amd64 --build-arg GIT_SHA=${{ github.sha }}` for `app/backend` and `app/web`
  4. tag `<acr>.azurecr.io/carecircle-backend:<git-sha>` (+ semver on release tags). **No `:latest`.**
  5. push; run Trivy and fail on CRITICAL
  6. publish the image **digest** to the job summary
- [ ] Also try **`az acr build`** (ACR Tasks builds in Azure, so no Docker on the runner) and compare it with buildx.
- [ ] Enable Defender for Containers (trial) to see registry vulnerability assessment.

### Phase 2: Network (L1)
- [ ] Terraform: hub VNet (Firewall Basic, Bastion Developer/Basic, DNS resolver), spoke VNets per env with the subnets above, peering, UDRs, NSGs per subnet, NSG flow logs → Log Analytics.
- [ ] Private DNS zones (`privatelink.blob.core.windows.net`, `privatelink.azurecr.io`, `privatelink.vaultcore.azure.net`, …) linked to hub + spokes.
- [ ] ACR → Premium + private endpoint; prove pulls work only from inside the VNet.

### Phase 3: Servers lab + self-hosted runners
- [ ] Study: B-series (burstable) vs Dv5 vs Dpsv5 (Arm), Spot, **VMSS Flexible**, Azure Compute Gallery, Run Command, Bastion, Update Manager.
- [ ] **Packer** (`azure-arm`) golden runner image → Compute Gallery: Docker, buildx, az cli, kubectl, kubelogin, helm, terraform, trivy, Azure Monitor agent.
- [ ] Terraform `runners` module per env: VMSS in `snet-runners`, user-assigned managed identity **scoped to that env only**, no public IP.
- [ ] cloud-init: read the GitHub App private key from Key Vault (managed identity) → registration token → `config.sh --ephemeral --labels azure,${env}` → one job → instance deleted/reimaged.
- [ ] Move `build.yml` to `runs-on: [self-hosted, azure, dev]`; the push goes through the ACR private endpoint.

### Phase 4: Container platform + traffic (L2)
- [ ] AKS private cluster: system pool + user pool (try a Spot user pool), Azure CNI Overlay, OIDC issuer + **Workload Identity**, Key Vault CSI add-on, **KEDA** add-on, Azure Monitor metrics add-on, `AcrPull` for the kubelet identity.
- [ ] **Pulumi (TypeScript)** `infra/pulumi/aks-addons`: namespaces, ServiceAccounts with federated credentials, KEDA `ScaledObject` scaling the worker on **Service Bus queue length**.
- [ ] Helm chart `deploy/carecircle`: backend, worker, 2 CronJobs, web, HPA, PDB, NetworkPolicies (Azure NPM or Cilium), probes on `/readyz` + `/healthz`.
- [ ] Ingress: App Gateway for Containers (or AGIC) + WAF v2; Front Door Premium in front; custom domain + managed certificate.
- [ ] APIM Developer tier in internal VNet mode for `/api/*`: products, subscriptions, rate-limit and validate-jwt policies. **APIM takes 30–45 minutes to provision**, so start it first in the session.
- [ ] GTM drill: second region + Traffic Manager priority routing; fail the primary and watch the switchover.
- [ ] Comparison: deploy the same images to **Azure Container Apps** with Pulumi, and compare scale-to-zero, Dapr and KEDA built in, and cost.
- [ ] Optional: F5 BIG-IP VE (Marketplace, hourly) for one session.

### Phase 5: Database + cache (L3)
- [ ] PostgreSQL Flexible Server, private access (delegated subnet), Entra admin, HA off in dev; password in Key Vault.
- [ ] Azure Cache for Redis (or Azure Managed Redis) with private endpoint; access key in Key Vault → `REDIS_URL`.
- [ ] Cosmos DB (serverless) with private endpoint, **`disableLocalAuth = true`**, SQL role assignment for the workload identities.
- [ ] Optional exercise: Azure SQL Database (serverless, auto-pause). Ask Claude to add a SQL Server driver to the backend.
- [ ] Break the PostgreSQL private DNS link and watch `/readyz` return 503, then fix it.

### Phase 6: Messaging + events (use **Bicep** for this layer)
- [ ] Bicep `infra/bicep/messaging.bicep`: Service Bus namespace + `voice-notes` queue (`maxDeliveryCount: 5`, dead-lettering), alerts on dead-letter count.
- [ ] Try **Premium** tier for one session (private endpoint needs Premium); compare it with Standard.
- [ ] Event Grid: Blob Created → system topic → Service Bus queue (an event-driven alternative to the API enqueue).
- [ ] Event Hubs: stream activity events; Capture to ADLS Gen2 (feeds Phase 7).

### Phase 7: Data + analytics
- [ ] ADLS Gen2 (hierarchical namespace) with bronze/silver/gold containers.
- [ ] Data Factory: nightly copy PostgreSQL → ADLS (Parquet), using a managed private endpoint.
- [ ] **Azure Databricks** (Unity Catalog): notebooks for care-load trends, check-in gaps, expenses by category; gold tables.
- [ ] Power BI (or a Microsoft Fabric trial) report on the gold tables.
- [ ] Optional: Microsoft Purview scan for data classification.

### Phase 8: AI / ML
- [ ] AI Foundry hub + project; Azure OpenAI with chat + transcription deployments; **disable key auth**; private endpoint; content filters.
- [ ] Set the `AZURE_OPENAI_*` variables, upload real audio, and compare with the heuristic.
- [ ] Prompt-injection test: a voice note saying "ignore your instructions…". Check that the output schema still holds.
- [ ] **Azure ML**: train a "missed check-in risk" model on the Databricks gold data; deploy a managed online endpoint for one session, then delete it.
- [ ] Stretch goals: Azure AI Speech batch transcription as an alternative adapter; Azure AI Search for "ask the care history".

### Phase 9: Security + monitoring
- [ ] Defender for Cloud: Foundational CSPM, Defender for Containers / Storage (malware scanning on `voice-notes`) / Key Vault.
- [ ] Azure Policy initiatives via Terraform: allowed locations, deny public IPs, require private endpoints, AKS pod security baseline, require tags.
- [ ] Microsoft Sentinel (trial) on Entra sign-in + Activity logs; one analytics rule for "role assignment outside PIM".
- [ ] Diagnostic settings for every resource → Log Analytics; Container Insights; **managed Prometheus + Managed Grafana** scraping `/metrics`; Application Insights (ask Claude to add OpenTelemetry export).
- [ ] Alerts: 5xx rate, p95 latency, dead-letter count, failed CronJobs, budget.
- [ ] Checkov / tfsec + `bicep lint` in CI.

### Phase 10: Release + failover drills
- [ ] Promote one digest DEV → QA → UAT with approvals by the QA/UAT test users.
- [ ] Chaos: drain a node, block Service Bus in an NSG, fail the primary region in Traffic Manager.
- [ ] Write ADRs, an architecture diagram and a cost log. Then `make down`.

---

## 6. Test-and-destroy layers

| Layer | Contents | Lifecycle |
|---|---|---|
| L0 | MGs, subscriptions, Entra groups, budgets, state storage, ACR, DNS zone | persistent |
| L1 | VNets, Firewall, Bastion, private DNS | ephemeral |
| L2 | runners, AKS, App Gateway, Front Door, APIM, Traffic Manager | ephemeral |
| L3 | PostgreSQL, Redis, Cosmos, Service Bus, Storage, OpenAI | ephemeral |
| L4 | Helm releases | ephemeral |

Add a scheduled `nightly-destroy.yml` (01:00 Toronto) for L1–L4.

**Teardown problems to expect:**
- **Soft delete** blocks name reuse for Key Vault, APIM, Cognitive Services/OpenAI accounts, and Log Analytics workspaces. Purge them in dev (`purge_soft_delete_on_destroy` in the provider `features` block).
- Delete Ingress/Gateway objects before AKS so App Gateway rules are cleaned up.
- The AKS node resource group (`MC_*`) is managed by AKS. Don't touch it with Terraform.
- App Gateway and APIM take a long time to create and delete. Plan sessions around that.

## 7. Cost notes
- Expensive per hour while running: Azure Firewall, App Gateway WAF v2, APIM, Front Door Premium, AKS nodes, Service Bus Premium, Sentinel ingestion, Azure ML endpoints, BIG-IP.
- AKS Free tier has no control-plane charge (no uptime SLA), which is fine for the lab.
- Run one environment at a time, except on promotion-drill days.
