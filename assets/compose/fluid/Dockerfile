FROM python:3.12-alpine
WORKDIR /app
COPY server/app.py /app/app.py
ENV PYTHONUNBUFFERED=1
EXPOSE 7676
CMD ["python3", "/app/app.py"]
