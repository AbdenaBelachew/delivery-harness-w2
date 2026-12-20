# Build: docker buildx build --platform linux/amd64 -t verified-delivery-harness .
# BASE can point at an internal/allowed mirror, e.g. --build-arg BASE=harbor.example/library/python:3.12-slim
# A previously built harness image can also be used as BASE; it already runs as USER harness.
ARG BASE=python:3.12-slim
FROM --platform=linux/amd64 ${BASE}
USER root
WORKDIR /app
RUN if ! command -v git >/dev/null 2>&1; then \
      apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*; \
    fi \
 && if ! id -u harness >/dev/null 2>&1; then \
      useradd --create-home --uid 10001 harness; \
    fi
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY migrations ./migrations
# The durable state (SQLite, products, ledger, conversations) lives in /data/workdir. Do not change this default and do not let an
# env file override it with ./workdir; recreate containers with -e SIMHOURS_WORKDIR=/data/workdir -e HARNESS_EXPECT_WORKDIR=/data/workdir.
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PORT=8080 SIMHOURS_WORKDIR=/data/workdir HARNESS_EXPECT_WORKDIR=/data/workdir
RUN mkdir -p /data/workdir && chown -R harness /data
USER harness
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz',timeout=2)"
# Listens on $PORT; durable files go under $SIMHOURS_WORKDIR. exec form via sh so $PORT expands and SIGTERM reaches uvicorn.
CMD ["sh", "-c", "exec uvicorn harness.api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
