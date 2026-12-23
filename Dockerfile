FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AI_RAG_LITE_HOST=0.0.0.0 AI_RAG_LITE_DATA_DIR=/data AI_RAG_LITE_REQUIRE_DB=1
WORKDIR /opt/lite
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -M lite && install -d -m 700 -o lite /data
COPY app/ app/
COPY scripts/ scripts/
COPY run.py .
USER 10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["python","scripts/health.py"]
CMD ["python","run.py"]
