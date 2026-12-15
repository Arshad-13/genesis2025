# Build context: repository root (see backend/docker-compose.yml)
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu

COPY backend/ .

# DeepLOB model definition + trained checkpoints (resolved via app.config.ML_DIR_CANDIDATES)
COPY ml/src/model.py ./ml/src/
COPY ml/checkpoints/ ./ml/checkpoints/

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
