# Backend-only Python Web Application
FROM python:3.11-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/

# Keep application code root-owned (read-only to runtime user); grant write access only to data dir
RUN groupadd --gid 1001 appgroup \
    && useradd --uid 1001 --gid appgroup --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data /app/app/data \
    && chown -R appuser:appgroup /app/data /app/app/data

USER appuser

EXPOSE 10000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\") or \"10000\"}/readyz', timeout=3)" || exit 1

CMD ["sh", "-c", "python -m app.db.bootstrap && exec gunicorn --bind 0.0.0.0:${PORT:-10000} --workers 1 --threads 4 --timeout 120 --access-logfile - --error-logfile - app.main:app"]
