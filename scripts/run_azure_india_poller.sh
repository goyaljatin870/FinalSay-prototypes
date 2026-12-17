#!/usr/bin/env bash
set -euo pipefail

: "${API_URL:?Set API_URL}"
: "${CRON_SECRET:?Set CRON_SECRET}"
: "${RG_NAME:?Set RG_NAME}"

SLUGS="${INDIA_POLLER_SLUGS:-university-of-mumbai}"
BEST_EFFORT_SLUGS="${INDIA_POLLER_BEST_EFFORT_SLUGS:-university-of-delhi}"
REGIONS="${INDIA_POLLER_REGIONS:-centralindia southindia westindia}"
CONTAINER_NAME="${INDIA_POLLER_CONTAINER_NAME:-finalsay-in-poller}"
PLAN_NAME="${INDIA_POLLER_PLAN_NAME:-finalsay-in-poller-plan}"
FORCE_DEPLOY_POLLER="${FORCE_DEPLOY_POLLER:-false}"

ACI_STATE=$(az provider show --namespace Microsoft.ContainerInstance --query registrationState -o tsv 2>/dev/null || echo "unknown")
echo "Microsoft.ContainerInstance registrationState=$ACI_STATE"

if [ "$ACI_STATE" = "Registered" ] && [ -n "${IMAGE:-}" ]; then
  cleanup() {
    az container delete --resource-group "$RG_NAME" --name "$CONTAINER_NAME" --yes >/dev/null 2>&1 || true
  }
  trap cleanup EXIT

  DEPLOYED_LOC=""
  for loc in $REGIONS; do
    echo "Launching ephemeral India poller ACI in $loc ($RG_NAME)..."
    az container delete --resource-group "$RG_NAME" --name "$CONTAINER_NAME" --yes >/dev/null 2>&1 || true
    if az container create \
         --resource-group "$RG_NAME" \
         --name "$CONTAINER_NAME" \
         --location "$loc" \
         --os-type Linux \
         --image "$IMAGE" \
         --cpu 1 \
         --memory 1.5 \
         --restart-policy Never \
         --no-wait \
         --secure-environment-variables "FINALSAY_CRON_SECRET=$CRON_SECRET" \
         --command-line "python -m finalsay.services.remote_sync --api-url $API_URL --slugs $SLUGS --fail-on-error" \
         --output none; then
      DEPLOYED_LOC="$loc"
      break
    fi
  done

  if [ -n "$DEPLOYED_LOC" ]; then
    echo "India poller container scheduled in $DEPLOYED_LOC; waiting for completion..."
    CONT_STATE=""
    EXIT_CODE=""
    for _ in $(seq 1 96); do
      STATUS_LINE=$(az container show --resource-group "$RG_NAME" --name "$CONTAINER_NAME" -o json 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("|Unknown|")
    raise SystemExit(0)
iv = (d.get("instanceView") or {}).get("state") or ""
containers = d.get("containers") or [{}]
cs = ((containers[0].get("instanceView") or {}).get("currentState") or {})
st = cs.get("state") or ""
ec = "" if cs.get("exitCode") is None else str(cs.get("exitCode"))
print(f"{iv}|{st}|{ec}")
' || echo "|Unknown|")
      PROV_STATE="${STATUS_LINE%%|*}"
      REST="${STATUS_LINE#*|}"
      CONT_STATE="${REST%%|*}"
      EXIT_CODE="${REST#*|}"
      echo "India poller ACI state: instance=$PROV_STATE container=$CONT_STATE exit=$EXIT_CODE"
      if [ "$CONT_STATE" = "Terminated" ] || [ "$PROV_STATE" = "Succeeded" ] || [ "$PROV_STATE" = "Failed" ]; then
        break
      fi
      sleep 5
    done
    az container logs --resource-group "$RG_NAME" --name "$CONTAINER_NAME" || true
    if [ "$EXIT_CODE" = "0" ]; then
      exit 0
    fi
    echo "ERROR: India poller ACI exited with state=$CONT_STATE exitCode=$EXIT_CODE"
    exit 1
  fi
fi

WEB_STATE=$(az provider show --namespace Microsoft.Web --query registrationState -o tsv 2>/dev/null || echo "unknown")
echo "Microsoft.Web registrationState=$WEB_STATE"
REGISTERED_RPS=$(az provider list --query "[?registrationState=='Registered'].namespace" -o tsv 2>/dev/null | tr '\n' ' ' || true)
echo "Registered Azure RPs: $REGISTERED_RPS"

SUB_SUFFIX=$(az account show --query id -o tsv | python3 -c "import sys; print(sys.stdin.read().strip().replace('-', '')[-8:])")
WEBAPP_NAME="${INDIA_POLLER_WEBAPP_NAME:-finalsay-in-poller-${SUB_SUFFIX}}"

POLLER_HOST=$(az webapp show --name "$WEBAPP_NAME" --resource-group "$RG_NAME" --query defaultHostName -o tsv 2>/dev/null || true)
if [ -z "$POLLER_HOST" ]; then
  for loc in $REGIONS; do
    echo "Provisioning Free (F1) Linux India poller Web App $WEBAPP_NAME in $loc ($RG_NAME)..."
    if az appservice plan create \
         --name "$PLAN_NAME" \
         --resource-group "$RG_NAME" \
         --location "$loc" \
         --is-linux \
         --sku F1 \
         --output none && \
       az webapp create \
         --name "$WEBAPP_NAME" \
         --resource-group "$RG_NAME" \
         --plan "$PLAN_NAME" \
         --runtime "PYTHON:3.11" \
         --https-only true \
         --output none; then
      POLLER_HOST=$(az webapp show --name "$WEBAPP_NAME" --resource-group "$RG_NAME" --query defaultHostName -o tsv)
      break
    fi
    az webapp delete --name "$WEBAPP_NAME" --resource-group "$RG_NAME" 2>/dev/null || true
    az appservice plan delete --name "$PLAN_NAME" --resource-group "$RG_NAME" --yes 2>/dev/null || true
  done
fi

if [ -z "$POLLER_HOST" ]; then
  echo "ERROR: Could not provision Free (F1) Linux Web App in any of: $REGIONS"
  exit 1
fi

echo "India poller Web App host: https://${POLLER_HOST}"
printf 'https://%s\n' "${POLLER_HOST}" > /tmp/india-poller-url.txt
if [ -n "${GITHUB_ENV:-}" ]; then
  echo "INDIA_POLLER_URL=https://${POLLER_HOST}" >> "$GITHUB_ENV"
fi

NEEDS_DEPLOY="$FORCE_DEPLOY_POLLER"
if [ "$NEEDS_DEPLOY" != "true" ]; then
  if ! curl -fsS --retry 3 --retry-delay 5 --retry-all-errors --max-time 45 "https://${POLLER_HOST}/health" >/dev/null 2>&1; then
    NEEDS_DEPLOY="true"
  fi
fi

if [ "$NEEDS_DEPLOY" = "true" ]; then
  echo "Configuring settings and deploying India poller bundle to ${WEBAPP_NAME}..."
  az webapp config appsettings set \
    --name "$WEBAPP_NAME" \
    --resource-group "$RG_NAME" \
    --settings \
      SCM_DO_BUILD_DURING_DEPLOYMENT=true \
      WEBSITES_PORT=8000 \
      FINALSAY_BACKEND_API_URL="$API_URL" \
      FINALSAY_CRON_SECRET="$CRON_SECRET" \
      FINALSAY_DEFAULT_SLUGS="$SLUGS" \
    --output none
  az webapp config set \
    --name "$WEBAPP_NAME" \
    --resource-group "$RG_NAME" \
    --startup-file "gunicorn --bind=0.0.0.0:8000 --workers=1 --timeout=220 app:application" \
    --output none

  POLLER_STAGE=$(mktemp -d)
  trap 'rm -rf "$POLLER_STAGE" /tmp/india-poller.zip' EXIT
  mkdir -p "$POLLER_STAGE/finalsay/adapters" "$POLLER_STAGE/finalsay/services"
  cp backend/finalsay/__init__.py backend/finalsay/config.py "$POLLER_STAGE/finalsay/"
  cp backend/finalsay/adapters/__init__.py backend/finalsay/adapters/base.py backend/finalsay/adapters/live.py "$POLLER_STAGE/finalsay/adapters/"
  cp backend/finalsay/services/__init__.py backend/finalsay/services/extraction.py backend/finalsay/services/remote_sync.py backend/finalsay/services/india_poller_wsgi.py "$POLLER_STAGE/finalsay/services/"
  printf 'from finalsay.services.india_poller_wsgi import application\n' > "$POLLER_STAGE/app.py"
  printf 'pydantic>=2.7,<3\npydantic-settings>=2.3,<3\npypdf>=4.0,<6\ngunicorn>=22.0,<25\n' > "$POLLER_STAGE/requirements.txt"
  python3 -c '
import os, sys, zipfile
src, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
    for root, _, files in os.walk(src):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            zf.write(full, rel)
' "$POLLER_STAGE" /tmp/india-poller.zip

  DEPLOYED_ZIP="false"
  for attempt in 1 2 3; do
    if [ "$attempt" -eq 1 ]; then
      sleep 12
    else
      echo "Retrying Kudu zip deploy (attempt ${attempt}/3)..."
      sleep 20
    fi
    if az webapp deploy \
         --name "$WEBAPP_NAME" \
         --resource-group "$RG_NAME" \
         --src-path /tmp/india-poller.zip \
         --type zip \
         --timeout 300 \
         --output none; then
      DEPLOYED_ZIP="true"
      break
    fi
  done
  if [ "$DEPLOYED_ZIP" != "true" ]; then
    echo "ERROR: az webapp deploy failed after 3 attempts"
    exit 1
  fi

  echo "Waiting for India poller Web App /health..."
  curl -fsS --retry 15 --retry-delay 8 --retry-all-errors --max-time 30 "https://${POLLER_HOST}/health"
  echo ""
fi

echo "Triggering India poller sync for ${SLUGS}..."
HTTP_CODE=$(curl -sS --max-time 220 -o /tmp/india-poller-sync.json -w "%{http_code}" \
  -X POST -H "X-Cron-Secret: $CRON_SECRET" \
  "https://${POLLER_HOST}/sync?slugs=${SLUGS}")
cat /tmp/india-poller-sync.json || true
echo ""
if [ "$HTTP_CODE" != "200" ]; then
  echo "ERROR: India poller sync returned HTTP $HTTP_CODE"
  exit 1
fi

if [ -n "$BEST_EFFORT_SLUGS" ]; then
  echo "Attempting best-effort India poller sync for ${BEST_EFFORT_SLUGS}..."
  BE_CODE=$(curl -sS --max-time 220 -o /tmp/india-poller-best-effort.json -w "%{http_code}" \
    -X POST -H "X-Cron-Secret: $CRON_SECRET" \
    "https://${POLLER_HOST}/sync?slugs=${BEST_EFFORT_SLUGS}" || echo "000")
  cat /tmp/india-poller-best-effort.json 2>/dev/null || true
  echo ""
  if [ "$BE_CODE" != "200" ]; then
    echo "WARNING: best-effort sync for ${BEST_EFFORT_SLUGS} returned HTTP $BE_CODE (portal may block Azure AS8075 egress)."
  fi
fi
