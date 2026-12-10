FROM python:3.12-slim

# Pango for WeasyPrint PDFs + Noto fonts for every Indian script on bills.
RUN apt-get update && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libffi8 shared-mime-info \
      fonts-noto-core fonts-noto-ui-core fonts-noto-extra \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
# APP_ENV=prod: the server refuses to start without a real APP_SECRET and Supabase sign-in
# verification (see Settings.problems). Override only for local experiments.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_ENV=prod STORAGE_DIR=/srv/storage \
    WEB_CONCURRENCY=2

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY profiles ./profiles
# Read at runtime: planner prompts (services/prompts.py), language + Speaky packs (services/config.py, speaky_lang.py).
COPY prompts ./prompts
COPY config ./config

# Never run as root.
RUN useradd --create-home --uid 10001 speakbook && mkdir -p /srv/storage && chown -R speakbook /srv/storage
USER speakbook

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/v1/health', timeout=4)"

# Several workers are safe: voice sessions live in the database (SESSION_STORE=db).
# --proxy-headers: the platform's load balancer terminates TLS.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY:-2} --proxy-headers --forwarded-allow-ips='*' --timeout-keep-alive 75"]
