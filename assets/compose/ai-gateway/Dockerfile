FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN pip install --no-cache-dir \
    fastapi==0.115.12 \
    "uvicorn[standard]==0.34.2" \
    httpx==0.28.1 \
    pyyaml==6.0.2

WORKDIR /app
COPY app/ /app/app/
COPY config.yaml /app/config.yaml

RUN adduser --disabled-password --gecos "" --uid 10001 gateway \
    && chown -R 10001:10001 /app

USER 10001:10001
EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
