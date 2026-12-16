#!/usr/bin/env bash
set -euo pipefail

: "${API_URL:?Set API_URL}"
: "${CRON_SECRET:?Set CRON_SECRET}"
: "${RG_NAME:?Set RG_NAME}"
: "${IMAGE:?Set IMAGE}"

SLUGS="${INDIA_POLLER_SLUGS:-university-of-delhi,university-of-mumbai}"
CONTAINER_NAME="${INDIA_POLLER_CONTAINER_NAME:-finalsay-in-poller}"
REGIONS="${INDIA_POLLER_REGIONS:-centralindia southindia jioindiawest}"

ACI_STATE=$(az provider show --namespace Microsoft.ContainerInstance --query registrationState -o tsv 2>/dev/null || echo "unknown")
echo "Microsoft.ContainerInstance registrationState=$ACI_STATE"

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

if [ -z "$DEPLOYED_LOC" ]; then
  echo "ERROR: Unable to create ephemeral India poller container instance in any of: $REGIONS"
  exit 1
fi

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

echo "--- India poller container logs ---"
az container logs --resource-group "$RG_NAME" --name "$CONTAINER_NAME" || true
echo "--- End India poller logs ---"

if [ "$EXIT_CODE" != "0" ]; then
  echo "ERROR: India poller container exited with state=$CONT_STATE exitCode=$EXIT_CODE"
  exit 1
fi
