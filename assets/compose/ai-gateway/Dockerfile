FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AI_GATEWAY_CONFIG=/app/config.yaml \
    AI_GATEWAY_DB_PATH=/data/ai_gateway.db \
    AI_GATEWAY_WWW_DIR=/app/www

RUN pip install --no-cache-dir \
    fastapi==0.115.12 \
    "uvicorn[standard]==0.34.2" \
    httpx==0.28.1 \
    pyyaml==6.0.2 \
    python-multipart==0.0.20

WORKDIR /app
COPY app/ /app/app/
COPY www/ /app/www/
COPY config.yaml /app/config.yaml

RUN adduser --disabled-password --gecos "" --uid 10001 gateway \
    && mkdir -p /data \
    && chown -R 10001:10001 /app /data

VOLUME ["/data"]
USER 10001:10001
EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
