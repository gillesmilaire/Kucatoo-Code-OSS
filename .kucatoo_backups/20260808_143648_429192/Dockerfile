# Kucatoo-Code — Fly.io container image.
# Boots `python run_webapp.py` (HOST/PORT from env). Secrets come from
# `fly secrets` — NEVER baked in (see .dockerignore).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
# CPU-only torch FIRST: the default PyPI torch pulls CUDA (~2.5 GB) which is
# useless on Fly's CPU machines. Installing the cpu wheel beforehand makes
# the requirements pass treat torch as satisfied.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Runtime configuration (machine-local envs; secrets via `fly secrets set`).
ENV HOST=0.0.0.0 \
    PORT=8080 \
    DATA_DIR=/data/data \
    WORKSPACE_DIR=/data/workspace

EXPOSE 8080

CMD ["python", "run_webapp.py"]
