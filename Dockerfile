# One image, two processes:
#   scanner (default CMD): python -m src.scanner      -> /health, /metrics on $PORT (8080)
#   admin GUI:             uvicorn src.gui:app --host 0.0.0.0 --port 8081 --no-server-header --ws-max-size 65536
#                          (behind a proxy also --forwarded-allow-ips / FORWARDED_ALLOW_IPS)
# Both share state only through the SQLite DB in /app/data (DB_PATH).
#
# The release workflow builds it with --build-arg VERSION=X.Y.Z (the release
# tag) and adds the build-specific OCI labels (revision, created, version).
# The base image is pinned by digest: Renovate proposes its updates as
# fix(deps) pull requests, so a merged base image update ships as a patch
# release. No `# syntax=` line on purpose: the Dockerfile frontend built into
# BuildKit (pinned in the workflows) is enough, and a syntax image would be
# one more download that nothing pins.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

LABEL org.opencontainers.image.title="ikea-scraper" \
      org.opencontainers.image.description="Watches the IKEA second-hand (Circular) offers of your stores and notifies new matches on Telegram, with an admin GUI" \
      org.opencontainers.image.url="https://github.com/lucaam/ikea_scraper" \
      org.opencontainers.image.source="https://github.com/lucaam/ikea_scraper" \
      org.opencontainers.image.documentation="https://lucaam.github.io/ikea_scraper/"

# Logs are in UTC; the GUI shows times in the browser's time zone.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Etc/UTC \
    DB_PATH=/app/data/ikea_tracker.db

WORKDIR /app

# tini: PID 1 that forwards signals (graceful shutdown of the scan in
# progress) and reaps children.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -c "import fastapi, httpx, uvicorn, authlib, prometheus_client; print('runtime ok')"

# Unprivileged runtime user (uid/gid 1000, as in the Helm chart). The code
# stays owned by root, so the app cannot rewrite itself; only the data
# directory (and /tmp) is writable.
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown appuser:appuser /app/data

COPY src/ ./src/
RUN python -m compileall -q src

# The release version (the tag without "v"; src.__version__ reads
# IKS_VERSION). Declared after the last RUN so that a new version reuses the
# build cache of every layer above.
ARG VERSION=0.0.0-dev
ENV IKS_VERSION=$VERSION
LABEL org.opencontainers.image.version=$VERSION

USER 1000:1000

# 8080: scanner /health and /metrics
# 8081: admin GUI
EXPOSE 8080 8081

# Probes the scanner on $PORT (default 8080). A GUI container must set PORT to
# its uvicorn port (docker-compose.yml overrides this check for the GUI).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, sys, urllib.request; port = os.environ.get('PORT') or '8080'; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "src.scanner"]
