# Build: docker buildx build --platform linux/amd64 -t verified-delivery-harness .
FROM --platform=linux/amd64 python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY migrations ./migrations
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1
# Listens on $PORT; durable files go under $SIMHOURS_WORKDIR
CMD ["sh", "-c", "uvicorn harness.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
