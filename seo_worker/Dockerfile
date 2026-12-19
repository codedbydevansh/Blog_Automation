# SEO audit worker (TK-1562, TK-1563): the Claude Code CLI with the Claude SEO skill pack,
# run headless by src/seo_audit.py, behind a small HTTP service (src/seo_worker_server.py)
# that the scheduler sends the admin panel's audits to. It also prints the PDF reports
# (src/html_to_pdf.py) with the skill's own headless Chromium. Built from the repository root:
#
#   docker compose --profile seo up -d --build seo
#   docker compose --profile seo run --rm seo /opt/app/bin/python /app/src/seo_audit.py --kind audit --url https://example.com
#
# Kept apart from the blog services on purpose: the Claude process reads untrusted pages,
# so this container gets the audit API key and the worker token, nothing else (no Supabase,
# WordPress, Google or Discord secrets). Inside it (GitHub #37):
#   * the worker (src/seo_worker_server.py) runs as `worker` and holds those two secrets;
#   * the Claude process runs as `seo`, through one sudoers rule, with no secret at all: it
#     reaches the model through a relay in the worker (src/seo_relay.py) with a one-run token,
#     so it cannot read the key or the worker token from any environment or file;
#   * the skill, its scripts and its Python are owned by root, so a run cannot change them
#     for the next one. See docs/seo-audit.md.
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
        bash ca-certificates git python3 python3-venv tini fonts-dejavu-core libatomic1 sudo \
    && rm -rf /var/lib/apt/lists/*

# Our own code (src/seo_audit.py, safe_http.py) runs in its own venv with the versions the
# main app uses: Debian's urllib3 1.26 lacks NameResolutionError, which safe_http needs.
RUN python3 -m venv /opt/app \
    && /opt/app/bin/pip install "requests==2.34.2" "urllib3==2.8.0"

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && claude --version

# Two fixed non-root users. `seo` runs the Claude process (the skill installs under its
# home, ~/.claude); `worker` runs the HTTP service and owns /data. worker is in the seo group,
# so it can hand a run's work folder to seo (seo_audit._share_with_cli_user); seo cannot read
# worker's environment or files.
RUN useradd --uid 10002 --create-home --home-dir /home/seo --shell /bin/bash seo \
    && useradd --uid 10003 --create-home --home-dir /home/worker --shell /usr/sbin/nologin --groups seo worker \
    && mkdir -p /app /data \
    && chown worker:worker /data && chmod 0755 /data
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

USER root
# The PDF report (GitHub #45): the brand font (Urbanist, SIL Open Font License, the admin
# panel's font; seo_worker/fonts/OFL.txt) for Chromium through fontconfig, as the printer
# blocks every network request; and pypdf, to put the cover in front of the numbered pages.
COPY seo_worker/fonts/ /usr/local/share/fonts/urbanist/
RUN fc-cache -f \
    && fc-list | grep -q Urbanist \
    && /home/seo/.claude/skills/seo/.venv/bin/python -m pip install --no-cache-dir "pypdf==6.21.4"

# The skill, its agents, its Python and Chromium belong to root from here: a run (as seo)
# can use them but not edit them in place.
# The sudoers rules: worker may start the Claude CLI as seo with the variables
# seo_audit.as_cli_user() names (SETENV), and print a PDF as seo (seo_worker_server.render_pdf),
# so the worker itself never runs code from seo's home. Nothing else.
RUN chown -R root:root /home/seo/.claude/skills /home/seo/.claude/agents /home/seo/.cache/ms-playwright \
    && chmod -R go-w /home/seo/.claude/skills /home/seo/.claude/agents /home/seo/.cache/ms-playwright \
    && printf '%s\n' \
        'Defaults:worker !requiretty, !lecture' \
        'worker ALL=(seo) NOPASSWD:SETENV: /usr/local/bin/claude' \
        'worker ALL=(seo) NOPASSWD:SETENV: /home/seo/.claude/skills/seo/.venv/bin/python /app/src/html_to_pdf.py *' \
        > /etc/sudoers.d/seo-cli \
    && chmod 0440 /etc/sudoers.d/seo-cli && visudo -c -f /etc/sudoers.d/seo-cli

COPY src/seo_audit.py src/seo_relay.py src/safe_http.py src/client_registry.py src/seo_worker_server.py src/html_to_pdf.py /app/src/

# Reports and runs.jsonl go to /data (a volume in docker-compose.yml). PDF_PYTHON: the
# skill's venv, which has Playwright and Chromium.
ENV SEO_AUDIT_DIR=/data \
    CLAUDE_BIN=/usr/local/bin/claude \
    PDF_PYTHON=/home/seo/.claude/skills/seo/.venv/bin/python \
    PLAYWRIGHT_BROWSERS_PATH=/home/seo/.cache/ms-playwright \
    SEO_CLI_USER=seo \
    SEO_CLI_GROUP=seo \
    SEO_CLI_HOME=/home/seo \
    SEO_WORKER_PORT=8790

USER worker
WORKDIR /home/worker

EXPOSE 8790
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/opt/app/bin/python", "/app/src/seo_worker_server.py"]
