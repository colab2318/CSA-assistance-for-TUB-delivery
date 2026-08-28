# CSA TUB Assistant — container image for Azure Container Apps.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TUB_DATA_DIR=/data \
    TUB_ENV_FILE=/data/.env

WORKDIR /app

# System deps for python-pptx / lxml etc.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libxml2-dev libxslt1-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first for better layer caching.
COPY pyproject.toml ./
COPY app/ ./app/
COPY webapp/ ./webapp/
COPY README.md ./
RUN pip install --upgrade pip && pip install .

# Persistent data dir (mount an Azure Files share here in production).
RUN mkdir -p /data

EXPOSE 8000
CMD ["python", "-m", "uvicorn", "webapp.main:app", "--host", "0.0.0.0", "--port", "8000"]
