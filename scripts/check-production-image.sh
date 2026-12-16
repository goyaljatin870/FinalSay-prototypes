#!/usr/bin/env bash
# TEST_NETWORK must contain a disposable PostgreSQL service named postgres.
set -euo pipefail
: "${IMAGE:?Set IMAGE to the local image tag}"
: "${TEST_NETWORK:?Set TEST_NETWORK to the test database network}"
container=$(docker run -d --network "$TEST_NETWORK" \
  -e FINALSAY_ENVIRONMENT=production \
  -e FINALSAY_DATABASE_URL=postgresql+psycopg2://postgres@postgres:5432/finalsay \
  -e FINALSAY_JWT_SECRET="$(openssl rand -hex 32)" \
  -e FINALSAY_CORS_ORIGINS=https://frontend.example \
  -e FINALSAY_ENABLE_BACKGROUND_SCHEDULER=false \
  "$IMAGE")
trap 'docker rm -f "$container" >/dev/null' EXIT
for attempt in {1..90}; do
  if docker exec "$container" python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/api/health/ready', timeout=3)" 2>/dev/null; then
    docker exec "$container" python -c "
import math
from finalsay.config import get_settings
from finalsay.models_iface.semantic_model import SemanticComparisonModel, _load_models
s = get_settings()
assert s.comparison_model == 'semantic', f'unexpected model: {s.comparison_model}'
_load_models(s.semantic_embedding_model, s.semantic_nli_model)
model = SemanticComparisonModel()
vec = model.embed(['The examination will be held on 15 March 2026.'])
assert vec.shape[0] == 1 and all(math.isfinite(float(x)) for x in vec[0])
label, conf, _rat, _ev = model.classify_with_evidence(
    'The examination will be held on 15 March 2026.',
    'The examination will be held on 18 March 2026.',
)
assert math.isfinite(conf) and label != 'consistent', f'unexpected inference result: {(label, conf)}'
"
    exit 0
  fi
  if [[ $(docker inspect -f '{{.State.Running}}' "$container") != true ]]; then break; fi
  sleep 2
done
docker logs --tail 80 "$container"
exit 1
