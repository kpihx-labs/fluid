FROM python:3.12-alpine
WORKDIR /app
# Build context = project root (see compose.yaml).
COPY src/fluid /app/fluid
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
EXPOSE 7676
CMD ["python3", "-m", "fluid.api.app"]
