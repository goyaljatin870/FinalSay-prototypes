# FinalSay — Microsoft Azure Deployment Guide

FinalSay runs exclusively on **Microsoft Azure** (Azure Static Web Apps for the React PWA frontend, Azure Container Apps for the FastAPI backend, optional Azure Database for PostgreSQL Flexible Server with SSL, and optional Azure Blob Storage for archived uploads).

---

## 1. Required Environment Variables

### Backend (Azure Container Apps)
| Variable | Required | Example / Value | Purpose |
|---|---|---|---|
| `PORT` | Yes (auto-set by ACA ingress) | `8000` | Port uvicorn binds to on `0.0.0.0` |
| `FINALSAY_ENVIRONMENT` | Prod | `production` | Enables strict PostgreSQL, HTTPS CORS, HSTS, and JWT checks |
| `FINALSAY_DATABASE_URL` | Prod | `postgresql+psycopg2://finalsay_admin:<PASS>@<SERVER>.postgres.database.azure.com:5432/finalsay?sslmode=require` | Azure PostgreSQL Flexible Server URL with SSL (`sqlite:///./finalsay.db` for seeded demo mode) |
| `FINALSAY_DATABASE_SSL_REQUIRE` | Optional | `true` | Automatically enforced for `*.postgres.database.azure.com` |
| `FINALSAY_JWT_SECRET` | Prod | 32+ random characters | HS256 JWT signing secret |
| `FINALSAY_CORS_ORIGINS` | Prod | `https://lemon-grass-09a9c0e00.4.azurestaticapps.net` | Explicit comma-separated HTTPS frontend origins |
| `FINALSAY_COMPARISON_MODEL` | Yes | `mock` (512MB–1GB) or `semantic` (2GB+ RAM) | Notice verification comparison engine |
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
| `secrets.AZURE_STATIC_WEB_APPS_API_TOKEN_LEMON_GRASS_09A9C0E00` | GitHub Actions Secrets | Static Web Apps deployment token |
| `secrets.AZURE_CREDENTIALS` | GitHub Actions Secrets | Service principal JSON (`az ad sp create-for-rbac --sdk-auth`) |
| `vars.AZURE_CONTAINER_APP_NAME` | GitHub Actions Variables | `finalsay-backend` |
| `vars.AZURE_RESOURCE_GROUP` | GitHub Actions Variables | `rg-finalsay-prod` |

---

## 2. Exact Azure CLI Provisioning Commands

```bash
# Variables
RG="rg-finalsay-prod"
LOC="australiaeast"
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
  --cpu 0.5 --memory 1.0Gi \
  --secrets jwt-secret="<32_PLUS_CHAR_SECRET>" \
            db-url="postgresql+psycopg2://finalsay_admin:<STRONG_DB_PASSWORD>@${PG_SERVER}.postgres.database.azure.com:5432/finalsay?sslmode=require" \
            blob-conn="$BLOB_CONN" \
  --env-vars PORT=8000 \
             FINALSAY_ENVIRONMENT=production \
             FINALSAY_COMPARISON_MODEL=mock \
             FINALSAY_SCRAPE_INTERVAL_SECONDS=3600 \
             FINALSAY_CORS_ORIGINS="https://<your-swa-host>.azurestaticapps.net" \
             FINALSAY_JWT_SECRET=secretref:jwt-secret \
             FINALSAY_DATABASE_URL=secretref:db-url \
             FINALSAY_AZURE_BLOB_CONNECTION_STRING=secretref:blob-conn \
             FINALSAY_AZURE_BLOB_CONTAINER=finalsay-uploads

# 5. Azure Static Web Apps (Frontend)
az staticwebapp create --name "$SWA_NAME" --resource-group "$RG" --location "$LOC"
```

---

## 3. Health Checks & Verification

```bash
curl -fsS https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/health
curl -fsS https://finalsay-backend.nicewave-0409bde1.australiaeast.azurecontainerapps.io/api/health/ready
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
