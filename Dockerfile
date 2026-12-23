# Blog automation: one image, run as three services by docker-compose.yml
# (scheduler, trigger endpoint, Discord approval bot).
#
# Secrets never go in the image: .env and service_account.json are excluded by
# .dockerignore and given to the containers at run time (see docs/deploy-vps.md).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# DejaVu fonts: the article visuals fall back to them when Arial is not installed.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

COPY src/ src/
COPY config/ config/

# Runs as a fixed non-root user. logs/ holds the run lock, request checkpoints,
# topic plans and decision logs: docker-compose.yml mounts a volume over it.
RUN useradd --uid 10001 --home-dir /app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/logs /app/secrets \
    && chown -R app:app /app/logs
USER app

CMD ["python", "src/runner.py", "--mode", "scheduler", "--run-on-start"]
