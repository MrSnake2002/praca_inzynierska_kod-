FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY evaluation /app/evaluation
ENV PYTHONUNBUFFERED=1 REPORT_DIR=/out MPLCONFIGDIR=/tmp
ENTRYPOINT ["python", "-m", "evaluation.report"]
