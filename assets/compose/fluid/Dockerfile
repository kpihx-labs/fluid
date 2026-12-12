FROM python:3.12-alpine
WORKDIR /app
# Build context = skill root (see compose.yaml). Flat layout for container import.
COPY scripts/api/app.py /app/app.py
COPY scripts/ops/window.py /app/window.py
ENV PYTHONUNBUFFERED=1
EXPOSE 7676
CMD ["python3", "/app/app.py"]
