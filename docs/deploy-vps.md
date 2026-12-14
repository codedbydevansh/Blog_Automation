# Running on a VPS (Docker)

One small Linux VPS runs everything, so nobody has to run a script on their own machine:

| Service | What it does |
|---|---|
| `scheduler` | A batch every `SCHEDULER_TICK_MINUTES` (5): new and retried rows, topic planning, each client's publishing schedule |
| `trigger` | `POST /run` for the Google Sheet, so a new row starts a run straight away |
| `caddy` | HTTPS for the trigger endpoint, with a free Let's Encrypt certificate it renews itself |
| `bot` | Discord approval buttons |

The scheduler and a triggered run share the run lock on the `blog-data` volume, so they take turns and never process the same row at once.

## 1. The server

- Any VPS with 1 vCPU, 2 GB RAM and 20 GB disk running Ubuntu 24.04 (Hostinger VPS, DigitalOcean, Hetzner ...). Generation runs on OpenRouter, so there is no model to host.
- A DNS **A record** for the automation's domain, e.g. `automation.yourcompany.com`, pointing at the server's IP.
- Firewall: allow 22 (SSH), 80 and 443 only.
- Install Docker: `curl -fsSL https://get.docker.com | sh`

## 2. Code and secrets

```bash
git clone https://github.com/codedbydevansh/Blog_Automation.git /opt/blog-automation
cd /opt/blog-automation
```

Copy two files there from a machine that has them (never commit them):

- **`.env`**: the same settings as on a laptop, plus:

  ```env
  AUTOMATION_DOMAIN=automation.yourcompany.com
  LLM_PROVIDER=openrouter          # there is no local Ollama on the server
  TRIGGER_API_KEYS=gsheet:<a key of 32+ characters>
  ```

  Paths (`LOG_FILE_PATH`, `GOOGLE_CREDS_FILE`, ...) in `.env` are ignored: `docker-compose.yml` sets the container's own. A `$` inside a value must be written `$$`.

- **`service_account.json`**: the Google service account. Make it readable by the container's user only:

  ```bash
  sudo chown 10001:10001 service_account.json && sudo chmod 400 service_account.json
  chmod 600 .env
  ```

## 3. Start

```bash
docker compose up -d --build
docker compose ps                 # all four "running"; trigger "healthy" after ~30 s
curl https://automation.yourcompany.com/health      # {"status": "ok"}
```

The first start asks Let's Encrypt for the certificate, which takes a few seconds once DNS points at the server.

If the Supabase schedules migration (`admin_panel/supabase/migrations/20261212000000_client_schedules.sql`) is not applied yet, the scheduler treats every client as unscheduled and works as before.

## 4. Point the Google Sheet at it

Follow [trigger-endpoint.md](trigger-endpoint.md) section 3 with `AUTOMATION_URL = https://automation.yourcompany.com/run` and the `gsheet` key from `.env`. Then use **Blog automation → Turn on automatic runs**, so a new complete row starts a run straight away instead of waiting for the next scheduler tick.

## Day to day

| Task | Command |
|---|---|
| Follow the logs | `docker compose logs -f scheduler trigger` |
| The agent's own log and decision logs | `docker compose exec scheduler ls logs/ logs/site_runs` |
| Update to the latest code | `git pull && docker compose up -d --build` |
| Change a setting, or add, rotate or revoke a trigger key | edit `.env`, then `docker compose up -d` (recreates the containers in seconds). A revoked key keeps working until you do |
| Stop everything | `docker compose down` (the volumes, and so all state, are kept) |
| Back up state | `docker run --rm -v blog-automation_blog-data:/d -v "$PWD":/b busybox tar czf /b/blog-data.tgz -C /d .` |

`blog-data` holds request checkpoints (what stops a retry from creating a second WordPress post), topic plans, the run lock and the logs. Back it up before moving to another server. Removing it (`docker compose down -v`) loses that history.

## Security notes

- Secrets reach the containers at run time only. The image holds `src/` and the Python packages, nothing else (`.dockerignore`).
- The containers run as a non-root user (uid 10001).
- The trigger server is not published: only caddy (ports 80/443) is. It listens on the private compose network with `TRIGGER_BEHIND_PROXY=true`, which makes it refuse any `/run` call that did not come through the HTTPS proxy. Do not add a `ports:` entry to the `trigger` service.
- Caddy serves only `/run` and `/health`; every other path is a 404.
