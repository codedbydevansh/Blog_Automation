# SEO audit worker (TK-1562, TK-1563): the Claude Code CLI with the Claude SEO skill pack,
# run headless by src/seo_audit.py, behind a small HTTP service (src/seo_worker_server.py)
# that the scheduler sends the admin panel's audits to. It also prints the PDF reports
# (src/html_to_pdf.py) with the skill's own headless Chromium. Built from the repository root:
#
#   docker compose --profile seo up -d --build seo
#   docker compose --profile seo run --rm seo /opt/app/bin/python /app/src/seo_audit.py --kind audit --url https://example.com
#
# Kept apart from the blog services on purpose: the Claude process can run shell
# commands, so this container gets ANTHROPIC_API_KEY and the worker token, nothing else
# (no Supabase, WordPress, Google or Discord secrets). See docs/seo-audit.md.
FROM node:22-bookworm-slim

# Pinned versions. Bump them together with CLI_VERSION / SKILL_VERSION in src/seo_audit.py.
ARG CLAUDE_CODE_VERSION=2.1.351
ARG CLAUDE_SEO_TAG=v2.7.1
ARG CLAUDE_SEO_COMMIT=f317970ffd379e0ace12876190f6d08695323f64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

# python3 + venv: the skill's own scripts run in a venv it builds at setup.
# libatomic1: Playwright's bundled Node driver needs it (install-deps and PDF printing).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates git python3 python3-venv tini fonts-dejavu-core libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Our own code (src/seo_audit.py, safe_http.py) runs in its own venv with the versions the
# main app uses: Debian's urllib3 1.26 lacks NameResolutionError, which safe_http needs.
RUN python3 -m venv /opt/app \
    && /opt/app/bin/pip install "requests==2.34.2" "urllib3==2.8.0"

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && claude --version

# Fixed non-root user; the skill installs under its home (~/.claude).
RUN useradd --uid 10002 --create-home --home-dir /home/seo --shell /bin/bash seo \
    && mkdir -p /app /data \
    && chown seo:seo /data
USER seo
WORKDIR /home/seo

# Check that the release tag is still the commit we reviewed, then run its installer
# (skills, agents, scripts and the Python runtime with headless Chromium).
# Exit 10 from the installer = Chromium incomplete; the root step below fixes its libraries.
RUN git clone --quiet --depth 1 --branch "${CLAUDE_SEO_TAG}" https://github.com/AgriciDaniel/claude-seo /tmp/claude-seo \
    && test "$(git -C /tmp/claude-seo rev-parse HEAD)" = "${CLAUDE_SEO_COMMIT}" \
    && CLAUDE_SEO_TAG="${CLAUDE_SEO_TAG}" bash /tmp/claude-seo/install.sh \
    && rm -rf /tmp/claude-seo

# Chromium's system libraries (needs root), then back to the app user.
USER root
RUN /home/seo/.claude/skills/seo/.venv/bin/python -m playwright install-deps chromium \
    && rm -rf /var/lib/apt/lists/*

USER seo
# The installer may leave Chromium out (its exit 10 above); the skill's screenshots and
# our PDF report need it, so download it as the app user (~/.cache/ms-playwright).
RUN /home/seo/.claude/skills/seo/.venv/bin/python -m playwright install chromium

COPY src/seo_audit.py src/safe_http.py src/client_registry.py src/seo_worker_server.py src/html_to_pdf.py /app/src/

# Reports and runs.jsonl go to /data (a volume in docker-compose.yml). PDF_PYTHON: the
# skill's venv, which has Playwright and Chromium.
ENV SEO_AUDIT_DIR=/data \
    CLAUDE_BIN=/usr/local/bin/claude \
    PDF_PYTHON=/home/seo/.claude/skills/seo/.venv/bin/python \
    SEO_WORKER_PORT=8790

EXPOSE 8790
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/opt/app/bin/python", "/app/src/seo_worker_server.py"]
