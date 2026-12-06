FROM python:3.12-alpine
WORKDIR /app
COPY server/app.py server/window.py /app/
ENV PYTHONUNBUFFERED=1
EXPOSE 7676
CMD ["python3", "/app/app.py"]
