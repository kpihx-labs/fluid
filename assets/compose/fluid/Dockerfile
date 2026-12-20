FROM python:3.12-alpine
RUN apk add --no-cache docker-cli docker-cli-compose git
WORKDIR /app
# Build context = project root (see compose.yaml).
COPY src/fluid /app/fluid
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
EXPOSE 7676
CMD ["python3", "-m", "fluid.api.app"]
