#!/bin/bash
# Azure App Service (Linux Python) startup command.
# Build deps, then launch uvicorn against the FastAPI app.
set -e

# Ensure persistent data dir exists on /home (App Service persistent share).
mkdir -p /home/data/TUBAssistant

# Install our package (and its deps) into the site's venv if not already.
# App Service's Oryx builder usually does this, but install is idempotent.
python -m pip install --upgrade pip >/dev/null
python -m pip install . >/dev/null 2>&1 || true

# Bind to App Service's required port and all interfaces.
exec python -m uvicorn webapp.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --log-level "${LOG_LEVEL:-info}"
