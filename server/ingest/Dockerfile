# context: .. (potrzebuje schemas/)
FROM python:3.12-slim
WORKDIR /app
COPY server/ingest/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY schemas /app/schemas
COPY server/ingest/ingest /app/ingest
ENV SCHEMA_PATH=/app/schemas/measurement.schema.json PYTHONUNBUFFERED=1
CMD ["python", "-m", "ingest.main"]
