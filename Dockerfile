FROM mirror.gcr.io/library/python:3.11-slim

# Tesseract backs image OCR; without it image submissions return HTTP 422.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       tesseract-ocr tesseract-ocr-hin tesseract-ocr-kan tesseract-ocr-mar \
    && rm -rf /var/lib/apt/lists/*

ARG INSTALL_ML=true

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir --upgrade "pip>=26.2" \
    && pip install --no-cache-dir -r requirements.txt
COPY backend/requirements-ml.txt ./requirements-ml.txt
# Install CPU-only PyTorch (~180 MB instead of ~2.95 GB CUDA wheels) when ML is enabled.
RUN if [ "$INSTALL_ML" = "true" ]; then \
      pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "torch>=2.0,<2.16" \
      && pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements-ml.txt; \
    fi

ENV HF_HOME=/opt/finalsay/hf-cache
RUN useradd --create-home --uid 1000 finalsay \
    && mkdir -p "$HF_HOME" \
    && chown finalsay:finalsay /app "$HF_HOME"
USER finalsay
COPY --chown=finalsay:finalsay backend/finalsay/config.py ./finalsay/config.py

# Bake the configured embedding and NLI artifacts when INSTALL_ML=true so
# offline inference requires no runtime Hugging Face downloads.
RUN if [ "$INSTALL_ML" = "true" ]; then \
      HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 python -c "from finalsay.config import get_settings; from sentence_transformers import CrossEncoder, SentenceTransformer; s = get_settings(); SentenceTransformer(s.semantic_embedding_model, device='cpu'); CrossEncoder(s.semantic_nli_model, device='cpu', max_length=512)"; \
    fi

# Keep the model cache layer reusable across application-only releases.
COPY --chown=finalsay:finalsay backend/ ./
COPY --chmod=755 scripts/docker-entrypoint.sh /entrypoint.sh

ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
ARG DEFAULT_COMPARISON_MODEL=mock
ARG RELEASE_SHA=dev
ENV FINALSAY_COMPARISON_MODEL=${DEFAULT_COMPARISON_MODEL}
ENV FINALSAY_RELEASE_SHA=${RELEASE_SHA}
ENV FINALSAY_SCRAPE_INTERVAL_SECONDS=3600

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health/ready', timeout=4)"

ENTRYPOINT ["/entrypoint.sh"]
