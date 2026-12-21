FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TWIGGY_DB=/var/lib/twiggy/twiggy.db
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY scripts/download_dataset.py scripts/download_dataset.py
RUN python scripts/download_dataset.py

COPY backend backend
RUN mkdir -p /var/lib/twiggy && chown 10001:10001 /var/lib/twiggy
USER 10001:10001

EXPOSE 8000
CMD ["sh", "-c", "exec python -m uvicorn backend.app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\""]
