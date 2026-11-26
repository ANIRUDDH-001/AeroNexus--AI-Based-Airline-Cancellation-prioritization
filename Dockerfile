# AeroNexus operations API (the product): aeronexus_api.operations:app on the real-data CoreService.
# Code only: the image contains NO data, models or cost parameters. Mount the local confidential workspace at run time:
#   docker build -t aeronexus-ops .
#   docker run --rm -p 127.0.0.1:8000:8000 \
#     -v "<your confidential root>:/data/confidential" aeronexus-ops
# The root must be writable (compute-slot lock, controller review database, audit logs). Without it the API still
# starts: /v1/health reports canonical UNAVAILABLE and every core operation NOT_READY (no synthetic fallback).
# The API answers only loopback Host/Origin headers: publish the port on 127.0.0.1 and put any wider access behind
# your own VPN / internal reverse proxy with AERONEXUS_ALLOWED_ORIGINS set to its exact origin.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    AERONEXUS_CONFIDENTIAL_ROOT=/data/confidential \
    AERONEXUS_LOCAL_API_PORT=8000
# libgomp1: OpenMP runtime required by LightGBM
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY packages/core packages/core
COPY packages/data packages/data
COPY apps/api apps/api
RUN pip install ./packages/core[serving] ./packages/data ./apps/api \
    && python -c "import aeronexus_api.operations" \
    && useradd --create-home --uid 10001 aeronexus && mkdir -p /data/confidential && chown aeronexus /data/confidential
USER aeronexus

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/v1/health', timeout=4).status == 200 else 1)"
# exec form: uvicorn is PID 1 and receives SIGTERM directly -> graceful shutdown (lifespan exit) on `docker stop`.
CMD ["uvicorn", "aeronexus_api.operations:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "20"]
