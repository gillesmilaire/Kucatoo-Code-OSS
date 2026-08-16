# Kucatoo-Code — Fly.io container image.
# Boots `python run_webapp.py` (HOST/PORT from env). Secrets come from
# `fly secrets` — NEVER baked in (see .dockerignore).
#
# Two build flavors — the tier-image split (docs/wiki/hosting.md,
# docs/plan/hosting-vm-tiers-and-lifecycle-2026-08-11.md §1):
#   BUILD=full (default) -> + CPU torch + requirements-full.txt
#                           (sentence-transformers, chromadb, onnxruntime),
#                           ~2.5–3 GB. Plus/Pro tiers and the operator's
#                           own instance (default keeps today's behavior).
#   BUILD=slim           -> requirements.txt only, ~600–800 MB, no torch.
#                           Micro/Basic tiers; local embeddings degrade to
#                           remote/keyword mode and LTM keeps its in-memory
#                           index (all lazy imports fail soft).
#
# Build + tag both:
#   docker build --build-arg BUILD=slim -t kucatoo-code:slim .
#   docker build --build-arg BUILD=full -t kucatoo-code:full .
# (see docker-build.sh / docker-build.bat)
FROM python:3.13-slim

ARG BUILD=full

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt requirements-full.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# FULL only — CPU torch FIRST: the default PyPI torch pulls CUDA (~2.5 GB)
# which is useless on Fly's CPU machines. Installing the cpu wheel
# beforehand makes the full-requirements pass treat torch as satisfied.
RUN if [ "$BUILD" = "full" ]; then \
        pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
        pip install --no-cache-dir -r requirements-full.txt; \
    fi

COPY . .

# Runtime configuration (machine-local envs; secrets via `fly secrets set`).
ENV HOST=0.0.0.0 \
    PORT=8080 \
    DATA_DIR=/data/data \
    WORKSPACE_DIR=/data/workspace

EXPOSE 8080

CMD ["python", "run_webapp.py"]
