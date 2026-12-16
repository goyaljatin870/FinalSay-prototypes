# FinalSay — Microsoft Azure Deployment Guide

Azure Static Web Apps and GitHub Pages publish separate builds of the React PWA. Both call the same FastAPI service on Azure Container Apps. Production uses PostgreSQL over TLS. Blob Storage is optional.

## GitHub push and deployment

1. In **Settings → Pages**, select **GitHub Actions** as the publishing source. The Pages workflow reads the configured base path, including for a custom domain.
2. Configure the Actions variables and secrets below. Set `VITE_API_URL` to the public HTTPS base ending in `/api` with no trailing slash. Both frontend builds embed this value.
3. Configure the existing Container App for production using the backend settings below. Include both frontend origins in `FINALSAY_CORS_ORIGINS`, with no trailing slash or repository path. Set `FINALSAY_PUBLIC_APP_URL` to the canonical frontend base for emailed password-reset links. For Pages, include the repository path.
4. Give the workflow permission to publish the GHCR package and the Container App permission to pull it. For private GHCR packages, configure registry pull credentials on the Container App. The Azure service principal needs access to update the target Container App.
5. A push to `main` deploys both frontends. The Azure workflow tests the code, starts the release image with a temporary PostgreSQL database, loads both cached models, publishes the commit-tagged image, updates the Container App, checks backend readiness, then uploads the prebuilt Static Web Apps bundle. The Pages workflow publishes its own project-path build.
6. On each frontend, open a nested route directly and sign in. Check that both origins can call the API. A successful readiness check establishes database connectivity. Submit a test notice to verify comparison.

For scheduled polling, set the same `FINALSAY_CRON_SECRET` in GitHub Actions secrets and on the Container App. The hourly workflow uses `VITE_API_URL` by default. An existing `FINALSAY_BACKEND_URL` override takes the backend origin without `/api`.

---

## 1. Required Environment Variables

### Backend (Azure Container Apps)
| Variable | Required | Example / Value | Purpose |
|---|---|---|---|
| `PORT` | Optional (defaults to 8000) | `8000` | Port uvicorn binds to on `0.0.0.0` |
| `FINALSAY_ENVIRONMENT` | Prod | `production` | Enables strict PostgreSQL, HTTPS CORS, HSTS, and JWT checks |
| `FINALSAY_DATABASE_URL` | Prod | `postgresql+psycopg2://finalsay_admin:<PASS>@<SERVER>.postgres.database.azure.com:5432/finalsay?sslmode=require` | Azure PostgreSQL Flexible Server URL with SSL (`sqlite:///./finalsay.db` for seeded demo mode) |
| `FINALSAY_DATABASE_SSL_REQUIRE` | Optional | `true` | Automatically enforced for `*.postgres.database.azure.com` |
| `FINALSAY_JWT_SECRET` | Prod | 32+ random characters | HS256 JWT signing secret |
| `FINALSAY_CORS_ORIGINS` | Prod | `https://lemon-grass-09a9c0e00.4.azurestaticapps.net,https://goyaljatin870.github.io` | Explicit comma-separated HTTPS frontend origins |
| `FINALSAY_COMPARISON_MODEL` | Yes | `semantic` for production | Notice verification comparison engine |
| `FINALSAY_SCRAPE_INTERVAL_SECONDS` | Prod | `3600` | Background official notice polling interval (seconds) |
| `FINALSAY_INITIAL_ADMIN_EMAIL` | Optional | `admin@university.edu` | Bootstraps initial admin account on empty DB |
| `FINALSAY_INITIAL_ADMIN_PASSWORD` | Optional | 16+ characters | Initial admin password |
| `FINALSAY_AZURE_BLOB_CONNECTION_STRING` | Optional | Azure Storage connection string | Archives uploaded submission documents in Blob Storage |
| `FINALSAY_AZURE_BLOB_CONTAINER` | Optional | `finalsay-uploads` | Blob container name |
| `FINALSAY_RATE_LIMIT_ENABLED` | Optional | `true` | Enables auth brute-force protection (`429`) |

### Frontend Build & GitHub Repository Settings
| Variable / Secret | Where | Example / Value |
|---|---|---|
| `vars.VITE_API_URL` | GitHub Actions Variables | `https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api` |
| `secrets.AZURE_STATIC_WEB_APPS_API_TOKEN_LEMON_GRASS_09A9C0E00` | GitHub Actions Secrets | Static Web Apps deployment token. New repositories can use `AZURE_STATIC_WEB_APPS_API_TOKEN`. |
| `secrets.AZURE_CREDENTIALS` | GitHub Actions Secrets | Service principal JSON (`az ad sp create-for-rbac --sdk-auth`) |
| `vars.AZURE_CONTAINER_APP_NAME` | GitHub Actions Variables | `finalsay-backend` |
| `vars.AZURE_RESOURCE_GROUP` | GitHub Actions Variables | `rg-finalsay-prod` |

---

## 2. Exact Azure CLI Provisioning Commands

```bash
# Variables (prefer centralindia or southindia for live Indian university portal scraping)
RG="rg-finalsay-prod"
LOC="centralindia"
ACA_ENV="finalsay-env"
ACA_APP="finalsay-backend"
SWA_NAME="finalsay-web"
PG_SERVER="finalsay-pg-$(openssl rand -hex 3)"
STORAGE_ACC="finalsaystore$(openssl rand -hex 3)"

# 1. Resource Group
az group create --name "$RG" --location "$LOC"

# 2. Azure Database for PostgreSQL Flexible Server (SSL required)
az postgres flexible-server create \
  --resource-group "$RG" --name "$PG_SERVER" --location "$LOC" \
  --admin-user finalsay_admin --admin-password "<STRONG_DB_PASSWORD>" \
  --sku-name Standard_B1ms --tier Burstable --storage-size 32 --yes
az postgres flexible-server db create --resource-group "$RG" --server-name "$PG_SERVER" --database-name finalsay
az postgres flexible-server firewall-rule create \
  --resource-group "$RG" --name "$PG_SERVER" \
  --rule-name AllowAzureServices --start-ip-address 0.0.0.0 --end-ip-address 0.0.0.0

# 3. Azure Storage Account + Blob Container (for uploaded files)
az storage account create --name "$STORAGE_ACC" --resource-group "$RG" --location "$LOC" --sku Standard_LRS --https-only true
BLOB_CONN=$(az storage account show-connection-string --name "$STORAGE_ACC" --resource-group "$RG" --query connectionString -o tsv)
az storage container create --name finalsay-uploads --connection-string "$BLOB_CONN"

# 4. Azure Container Apps Environment & Backend App
az containerapp env create --name "$ACA_ENV" --resource-group "$RG" --location "$LOC"
az containerapp create \
  --name "$ACA_APP" --resource-group "$RG" --environment "$ACA_ENV" \
  --image ghcr.io/<github-owner>/finalsay-prototypes:latest \
  --ingress external --target-port 8000 --min-replicas 1 --max-replicas 3 \
  --cpu 2 --memory 4Gi \
  --secrets jwt-secret="<32_PLUS_CHAR_SECRET>" \
            db-url="postgresql+psycopg2://finalsay_admin:<STRONG_DB_PASSWORD>@${PG_SERVER}.postgres.database.azure.com:5432/finalsay?sslmode=require" \
            blob-conn="$BLOB_CONN" \
  --env-vars PORT=8000 \
             FINALSAY_ENVIRONMENT=production \
             FINALSAY_COMPARISON_MODEL=semantic \
             FINALSAY_SCRAPE_INTERVAL_SECONDS=3600 \
             FINALSAY_CORS_ORIGINS="https://<your-swa-host>.azurestaticapps.net,https://<github-owner>.github.io" \
             FINALSAY_JWT_SECRET=secretref:jwt-secret \
             FINALSAY_DATABASE_URL=secretref:db-url \
             FINALSAY_AZURE_BLOB_CONNECTION_STRING=secretref:blob-conn \
             FINALSAY_AZURE_BLOB_CONTAINER=finalsay-uploads

# 5. Azure Static Web Apps (Frontend)
az staticwebapp create --name "$SWA_NAME" --resource-group "$RG" --location eastasia
```

---

## 3. Health Checks & Verification

```bash
curl -fsS https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api/health
curl -fsS https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api/health/ready
```

---

## 3B. Geo-Restricted Indian Portals (DU & Mumbai)

`mu.ac.in` and `exam.du.ac.in` drop requests from non-Indian cloud regions (observed on Azure `australiaeast` and GitHub Actions `westus3`). Live probing from Azure `centralindia` (`finalsay-in-poller-9753a995.azurewebsites.net`, Free `F1` Linux Python 3.11) confirmed:
- **`university-of-mumbai` (`mu.ac.in`)**: succeeds cleanly from Azure `centralindia` via [scripts/run_azure_india_poller.sh](scripts/run_azure_india_poller.sh) and [india_poller_wsgi.py](backend/finalsay/services/india_poller_wsgi.py).
- **`university-of-delhi` (`exam.du.ac.in`)**: `34.100.165.93` currently times out at TCP connect from Microsoft Azure egress ranges (including `centralindia`), while answering in `<0.6s` from Indian non-Azure IPs.

1. **Automated Mumbai sync (and best-effort DU check) on Azure `centralindia`**:
   `.github/workflows/azure-deploy.yml` and `.github/workflows/scheduled-poll.yml` run `scripts/run_azure_india_poller.sh`, which provisions/uses the Free `F1` Linux Web App in `centralindia` (or ACI when `Microsoft.ContainerInstance` is registered), and `FINALSAY_REMOTE_SYNC_ONLY_SLUGS=university-of-delhi,university-of-mumbai` delegates both slugs away from `australiaeast`.
   *(On Azure subscriptions allowing >1 Container App Environment, you can alternatively deploy the cron Container App Job below:)*
```bash
az deployment group create \
  --resource-group "$RG" \
  --template-file infra/azure/india-poller.bicep \
  --parameters containerImage="ghcr.io/<github-owner>/finalsay-prototypes:latest" \
               apiUrl="https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api" \
               cronSecret="<FINALSAY_CRON_SECRET>"
```
2. **Manual/workstation sync for DU (`exam.du.ac.in`) from an Indian non-Azure network**:
```bash
PYTHONPATH=backend FINALSAY_CRON_SECRET="<FINALSAY_CRON_SECRET>" python -m finalsay.services.remote_sync \
  --api-url https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api \
  --slugs university-of-delhi \
  --fail-on-error
```

---

## 4. Database Migrations, Backups & Recovery

### Startup Schema Migrations
FinalSay runs idempotent schema migrations (`finalsay/migrations.py`) automatically at startup via `Base.metadata.create_all` and `run_migrations(engine)` (adding missing columns and composite performance indexes safely without destructive resets).

### Azure PostgreSQL Backup & Point-in-Time Recovery (PITR)
Verify automated backups and configure retention (`7–35 days`) and geo-redundancy per institutional policy:
```bash
# Inspect current backup retention on Azure PostgreSQL Flexible Server
az postgres flexible-server show --resource-group "$RG" --name "$PG_SERVER" --query "{backup:backup}"

# Restore to a point in time into a new recovery server before cutting over traffic
az postgres flexible-server restore \
  --resource-group "$RG" --name "${PG_SERVER}-restored" \
  --source-server "$PG_SERVER" --restore-time "2026-12-03T00:00:00Z"
```
Verify **Azure Blob Storage** soft-delete retention is enabled on `$STORAGE_ACC` so deleted/overwritten submission artifacts remain recoverable.

---

## 5. Monitoring, Logging & Troubleshooting

### Azure Container Apps Logs & Availability Alerts
- **Structured request logs** (`METHOD path -> status (latency_ms)`) and unhandled exception traces go to `stdout` / Azure Container Apps Log Analytics.
- Stream live logs or inspect errors via Azure CLI:
  ```bash
  az containerapp logs show --name "$ACA_APP" --resource-group "$RG" --follow
  ```
- Configure Azure Monitor alerts on `/api/health/ready` (`503`), HTTP `5xx` spikes, and container restarts. Set `--min-replicas 1` in production to eliminate cold-start timeouts (`25s+` scale-from-zero delay).

### Common Troubleshooting
- **503 on `/api/health/ready`**: Verify `FINALSAY_DATABASE_URL`, firewall rules (`AllowAzureServices`), and `sslmode=require`.
- **CORS blocked in browser**: Confirm `FINALSAY_CORS_ORIGINS` matches the exact `https://<app>.azurestaticapps.net` origin.
- **422 on image upload**: Tesseract OCR binary is unavailable in the container or image pixels/MIME failed validation; confirm `Dockerfile` Tesseract packages and ask users to submit clear PNG/JPEG/PDF files or paste text.
- **500 on startup with `ValueError`**: Check `FINALSAY_ENVIRONMENT=production` requirements (`FINALSAY_JWT_SECRET >= 32 chars`, PostgreSQL URL, explicit HTTPS `FINALSAY_CORS_ORIGINS`, non-mock `FINALSAY_COMPARISON_MODEL`, `FINALSAY_SCRAPE_INTERVAL_SECONDS > 0`).
