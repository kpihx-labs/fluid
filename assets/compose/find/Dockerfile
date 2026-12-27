FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN pip install --no-cache-dir fastapi==0.169.0 starlette==1.11.2 \
    uvicorn==0.58.0 httpx==0.28.1 pyyaml==6.0.2 maxminddb==3.3.0 websockets==15.0.1

WORKDIR /app
COPY app/ /app/app/
COPY www/ /app/www/
COPY config.yaml /app/config.yaml

RUN adduser --disabled-password --gecos "" --uid 10001 find \
    && install -d -o 10001 -g 10001 -m 0700 /data
VOLUME ["/data"]
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "128"]
