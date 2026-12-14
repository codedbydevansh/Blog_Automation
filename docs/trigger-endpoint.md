# Authenticated trigger endpoint

`src/trigger_server.py` exposes one endpoint that starts a batch run (the same thing `python src/runner.py --once` does). Every call must carry a valid key in the `Authorization` header. Without one, nothing runs.

```
POST https://<your-host>/run
Authorization: Bearer <key>
```

| Response | Meaning | Automation runs? |
|---|---|:---:|
| `202 {"status":"started","run_id":"trg_…"}` | Key accepted; the batch runs in the background. Results arrive as usual: sheet, Discord and `logs/agent.log` | ✅ |
| `401` | No `Authorization: Bearer …` header | ❌ |
| `403` | Key not in `TRIGGER_API_KEYS` (wrong, revoked or too short), or the request reached the proxy over plain HTTP | ❌ |
| `400` | The URL has a query string. Keys go in the header only, so the endpoint refuses any `?…` | ❌ |
| `409 {"status":"already_running"}` | A batch this server started is still running | ❌ |

The endpoint replies right away because a batch takes minutes and Apps Script stops waiting after about a minute. If the scheduler (`runner.py --mode …`) happens to be mid-run, the triggered batch still gets `202` but then skips itself because of the run lock. You can see this in `logs/agent.log`.

`GET /health` returns `{"status":"ok"}` without a key so a proxy or uptime check can use it. It never starts anything.

## 1. Create a key per caller

Each caller (the Google Sheet, and later n8n or anything else) gets its own key, so you can revoke one without breaking the others.

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put the keys in `.env`, never in code or in the repo (`.env` is git-ignored), as comma-separated `label:key` pairs:

```env
TRIGGER_API_KEYS=gsheet:PASTE_KEY_HERE
```

Keys shorter than 32 characters are ignored. The label (`gsheet`) is what the logs record as the caller. The key itself is never logged, and the existing log redaction also masks any `Bearer …` value.

**Rotate or revoke without a code change.** When the server runs from the project folder (`python src/trigger_server.py`), it reads `TRIGGER_API_KEYS` from `.env` again on every request, so no restart is needed.
- Rotate: add the new key next to the old one (`gsheet:OLD,gsheet-new:NEW`), update the caller, then delete the old pair.
- Revoke: delete the pair. The next request with that key gets `403`.

**In Docker a key change needs `docker compose up -d`.** The image has no `.env` (`.dockerignore`): compose passes it to the container as environment variables when the container starts, so the keys are fixed until it is recreated. After adding, rotating or revoking a key, run `docker compose up -d` (it recreates the containers in seconds, see [deploy-vps.md](deploy-vps.md)). Until then a deleted key still works. The server's startup log says which source it reads keys from.

## 2. Run it behind HTTPS

The server only accepts HTTPS. Pick one of these:

**A. Behind an HTTPS reverse proxy or tunnel (recommended).** Keep the default `TRIGGER_HOST=127.0.0.1` so the server isn't reachable from outside, and put something with a real certificate in front of it. For example, Cloudflare Tunnel (`cloudflared tunnel --url http://127.0.0.1:8787`), or Caddy/nginx forwarding `https://automation.example.com` to `127.0.0.1:8787`. The proxy should send `X-Forwarded-Proto`. A request the proxy received over plain `http` is refused with `403`.

**B. Serve TLS directly.** Set `TRIGGER_TLS_CERT` and `TRIGGER_TLS_KEY` to a certificate and private key (PEM). TLS 1.2+ only. In this mode you may set `TRIGGER_HOST=0.0.0.0`. Each connection's TLS handshake runs in its own thread and must finish within 10 seconds, and a connection that sends nothing for 10 seconds is closed, so idle or half-open clients cannot stall the endpoint.

The server refuses to start on a non-loopback address without TLS, and refuses to start with no usable key.

```bash
python src/trigger_server.py
# Trigger endpoint listening on http (behind an HTTPS proxy)://127.0.0.1:8787/run, keys: gsheet
```

| Variable | Default | Notes |
|---|---|---|
| `TRIGGER_API_KEYS` | — | Required. `label:key` pairs, comma-separated, 32+ characters each |
| `TRIGGER_HOST` | `127.0.0.1` | Non-loopback only with TLS set |
| `TRIGGER_PORT` | `8787` | |
| `TRIGGER_TLS_CERT` / `TRIGGER_TLS_KEY` | — | PEM paths; set both to serve HTTPS directly |
| `TRIGGER_BEHIND_PROXY` | `false` | Docker only (set by `docker-compose.yml`): listen on the private container network behind the bundled Caddy proxy, and refuse any `/run` without `X-Forwarded-Proto: https`. See [deploy-vps.md](deploy-vps.md) |

Google Apps Script only calls public HTTPS URLs with a valid certificate. A self-signed certificate or a `localhost` address will not work from the sheet.

## 3. Google Sheets (Apps Script)

The key goes in **Script Properties**, not in a cell and not in the code.

1. In the sheet: **Extensions → Apps Script**.
2. **Project Settings (⚙) → Script Properties → Add script property**:
   - `AUTOMATION_URL` = `https://<your-host>/run`
   - `AUTOMATION_API_KEY` = the `gsheet` key from `.env`
   `AUTOMATION_URL` must start with `https://` and be the final address (no redirect): the script refuses any other URL rather than send the key where it could be read, and does not follow redirects.
3. Paste the whole of [`deploy/apps-script/Code.gs`](../deploy/apps-script/Code.gs) into `Code.gs` and save. If the request tab is not called `Sheet1`, also add a Script Property `MAIN_SHEET_NAME` with its name (the same as `GOOGLE_WORKSHEET_NAME`).
4. Reload the sheet. A **Blog automation** menu appears:
   - **Run now** starts a run straight away. Approve the permissions prompt the first time.
   - **Turn on automatic runs** installs an *On change* trigger. From then on, adding or editing a row starts a run once the row is a complete request (title, audience, tone, keywords and website filled; status blank, `NEW`, `READY` or `RETRY`). Calls are at least a minute apart. Rows added within that minute, or while a run is busy, are picked up by the server's scheduler within `SCHEDULER_TICK_MINUTES` (5).
   - **Turn off automatic runs** removes the trigger.

   The agent's own writes to the sheet go through the Sheets API, which never fires the trigger, so they cannot start runs in a loop. Each row is still processed once, whatever starts the run.

Anyone with edit access to the sheet can open the script and read Script Properties, so give edit access only to people you trust. If someone who had access leaves, rotate the `gsheet` key.

## 4. n8n (not in use yet)

n8n isn't used today. Nothing in the code is specific to it, and it would use the same header:

1. Add a `n8n:<new key>` pair to `TRIGGER_API_KEYS`.
2. In n8n: **Credentials → New → Header Auth**. Name: `Authorization`. Value: `Bearer <new key>`.
3. In an **HTTP Request** node: Method `POST`, URL `https://<your-host>/run`, Authentication **Generic Credential Type → Header Auth**, and pick that credential. The key stays in n8n's credential store, not in the workflow JSON.

## Checking it

```bash
curl -i -X POST https://<your-host>/run                                   # 401, nothing runs
curl -i -X POST https://<your-host>/run -H "Authorization: Bearer wrong"  # 403, nothing runs
```

`python -m pytest tests/test_trigger_server.py` covers missing, wrong and revoked keys, keys in the URL, plain HTTP through a proxy, a second trigger during a run, and that no key reaches the logs. It uses a stub batch, so nothing real runs. It also checks that the Apps Script's column positions match the sheet. `node --test deploy/apps-script/Code.test.mjs` runs the Apps Script against fakes: which rows start a run, the one-minute spacing, failed calls, installing the trigger once, and that the key is never sent to a non-HTTPS URL, through a redirect, or with a Script Property missing.
