# Build: docker buildx build --platform linux/amd64 -t verified-delivery-harness .
# BASE can point at an internal/allowed mirror, e.g. --build-arg BASE=harbor.example/library/python:3.12-slim
ARG BASE=python:3.12-slim
FROM --platform=linux/amd64 ${BASE}
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 harness
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY migrations ./migrations
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PORT=8080 SIMHOURS_WORKDIR=/data
RUN mkdir -p /data && chown harness /data
USER harness
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz',timeout=2)"
# Listens on $PORT; durable files go under $SIMHOURS_WORKDIR. exec form via sh so $PORT expands and SIGTERM reaches uvicorn.
CMD ["sh", "-c", "exec uvicorn harness.api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
