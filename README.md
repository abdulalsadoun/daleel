# Daleel

**Publish a service once, correctly, everywhere.**

Daleel is the missing glue between your reverse proxy and your local DNS. Every time you stand up a new self-hosted service, you do the same two chores: create a proxy host in Nginx Proxy Manager, then create a matching CNAME record in Pi-hole. Forget the second step and the domain doesn't resolve. Do it on only one of your Pi-holes and it breaks the day the other one answers the query.

Daleel turns that into one action. Fill in a name, an IP, and a port — it creates the proxy host **and** the DNS record on every Pi-hole you run, remembers what it created, and tells you when reality has drifted from what it expects.

> **Status:** early but functional. Publish, unpublish, adoption, drift detection, multi-instance fan-out, and Discord notifications all work and are covered by tests. Expect rough edges; issues welcome.

---

## What it does

- **Atomic publish** — one form creates the NPM proxy host and a CNAME record on *every* DNS instance attached to the target. If the proxy host fails, nothing is left behind. If one Pi-hole is down, the publish still succeeds and the gap is recorded and retryable.
- **Adopt your existing setup** — Daleel scans your NPM and Pi-holes, lists every proxy host it doesn't manage yet, and can adopt them one click at a time. Adoption is read-only against your infrastructure: it records what already exists, and flags any Pi-hole that's *missing* a record so you can fix it with one click.
- **Drift detection** — the Drift page compares Daleel's ledger against what actually exists remotely. Deleted a CNAME by hand in the Pi-hole UI? Daleel notices, flags it, and offers to recreate it. It also lists orphaned DNS records that point at nothing.
- **Multi-instance** — run two Pi-holes for redundancy? Attach both to a target and every publish lands on both. The dashboard shows per-instance health and per-record sync state.
- **Notifications** — add a Discord webhook as an instance and every publish, unpublish, repair, adoption, and drift detection posts a color-coded message to your channel.
- **Pluggable providers** — Pi-hole v6, Nginx Proxy Manager, and Discord are implementations of three small interfaces (`DnsProvider`, `ProxyProvider`, `NotifyProvider`). AdGuard Home, Traefik, Slack, ntfy, etc. are each one class away. PRs welcome.
- **No build step, no framework** — FastAPI + SQLite + vanilla JS. One container, one volume, three themes (Noor, Layl, Terminal).

## What it is *not*

Daleel is not a monitoring stack, not a DHCP server, and not a replacement for NPM or Pi-hole — it drives their existing APIs. It also isn't a Docker-label autodiscovery tool: it works for *anything* with an IP and a port (LXCs, VMs, bare metal, another box entirely), not just containers.

---

## Requirements

- **Nginx Proxy Manager** — any recent version. You need the admin email + password (NPM has no long-lived API keys; Daleel logs in and manages the short-lived token automatically).
- **Pi-hole v6** — Daleel targets the v6 REST API (`/api/...`). Pi-hole v5's legacy `api.php` is **not** supported. You need an *app password*: Pi-hole admin → Settings → Web interface / API → Configure app password.
- **Docker + Docker Compose** on any host that can reach both of the above.

---

## Quickstart

```bash
git clone https://github.com/abdulalsadoun/daleel.git
cd daleel
cp .env.example .env
# generate a secret key and put it in .env (see below)
docker compose up -d
```

Open `http://<host>:8080` and the setup wizard takes it from there.

### The `.env` file, explained

The `.env` file holds exactly one thing you *must* set, and a few you *can*:

```dotenv
# REQUIRED. Daleel stores your NPM password, Pi-hole app password, and
# Discord webhook URL encrypted in its database. This key is what
# encrypts them. Generate a random one:
#
#     python3 -c "import secrets; print(secrets.token_urlsafe(32))"
#
# or:  openssl rand -base64 32
#
# Treat it like a password. If you lose it or change it, stored
# credentials can no longer be decrypted and you'll need to re-enter
# them (easiest: delete ./config and run setup again).
DALEEL_SECRET_KEY=

# OPTIONAL. Where the SQLite database lives inside the container.
# The default matches the volume in docker-compose.yml — leave it alone
# unless you know why you're changing it.
#DALEEL_DATABASE_URL=sqlite+aiosqlite:////config/daleel.db

# OPTIONAL. Session cookie lifetime in seconds (default: 7 days).
#DALEEL_SESSION_MAX_AGE=604800
```

Design rule: **environment variables always win.** Anything set here is locked and shown read-only in the web UI; anything *not* set here is configurable through the UI and stored in the database. Set the secret key in `.env`, do everything else in the browser.

### The `docker-compose.yml`, explained

```yaml
services:
  daleel:
    build: .                      # builds from this repo's Dockerfile
    container_name: daleel
    restart: unless-stopped
    ports:
      - "8080:8080"               # HOST:CONTAINER — see below
    env_file: .env                # loads DALEEL_SECRET_KEY etc.
    volumes:
      - ./config:/config          # persists the database
```

- **`ports: "8080:8080"`** — the **left** number is the port on your Docker host (change this one if 8080 is taken: `"8978:8080"`). The **right** number is inside the container and must stay `8080` — that's where the app listens.
- **`volumes: ./config:/config`** — this folder holds `daleel.db`: your instances, services, the ledger, and your encrypted credentials. It survives rebuilds and upgrades. **Back it up** like you'd back up any config, and **don't commit it** (the repo's `.gitignore` already excludes it). Deleting this folder is the "factory reset" — Daleel will run first-time setup again.
- **`env_file: .env`** — keeps secrets out of the compose file itself.

To upgrade later: `git pull && docker compose up -d --build`. The database schema is created automatically; your data lives in `./config` and is untouched by rebuilds.

---

## First run: the setup wizard

On first visit Daleel walks you through four steps:

1. **Admin password** — protects the web UI. 8 characters minimum. (Daleel controls your DNS and proxy config; don't expose it to the internet without additional auth in front.)
2. **Reverse proxy** — pick Nginx Proxy Manager, give it a name (e.g. `npm-main`), and enter its URL and admin credentials. Hit **Test connection** — the wizard won't let you save until the test passes, which catches wrong URLs and typo'd passwords immediately.
3. **DNS** — same for your Pi-hole: URL (including the web port, e.g. `http://10.0.0.10:80`) and the app password. Test, then save.
4. **Default target** — enter the **CNAME target**: the hostname new DNS records should point at, i.e. the domain that resolves to your NPM box (e.g. `npm.example.com`). Every service you publish gets a CNAME pointing here.

That's it. You land on the dashboard.

### Concepts (60-second version)

- **Instance** — one configured backend: a Pi-hole, an NPM, a Discord webhook. Add as many as you like under *Instances*.
- **Target** — a publish destination: **one** proxy instance + **any number** of DNS instances + the default CNAME target. With one NPM and two Pi-holes, one target fans every publish out to all three. Most homelabs need exactly one target.
- **Service** — a thing you've published: `jellyfin.example.com → 10.0.0.90:8096`.
- **Ledger / records** — Daleel's memory of what it created, where, with which remote ID. This is what makes clean deletes, retries, and drift detection possible.

---

## Adopting an existing homelab

You probably already have a dozen proxy hosts and CNAMEs made by hand. Open the **Drift** page and hit **Scan now**. You'll get three lists:

| Bucket | Meaning | Action |
|---|---|---|
| **Drifted** | Daleel created it; it's gone remotely | One-click recreate |
| **Unmanaged** | Exists in NPM, unknown to Daleel | One-click **Adopt** |
| **DNS-only** | CNAME with no proxy host behind it | Leftover cruft; informational for now |

**Adopt** reads the proxy host's forward IP/port from NPM, creates the service in Daleel, and checks each Pi-hole in the target for a matching record — marking any Pi-hole that's missing it as a retryable gap. Adoption never writes to NPM or Pi-hole; the only writes happen if *you* click retry to fill a gap.

Known limitation: an NPM proxy host with multiple domains is adopted under its first domain only.

## Notifications (Discord)

*Instances → Add instance → Discord webhook.* Paste a webhook URL (Discord: Server Settings → Integrations → Webhooks → New Webhook → Copy URL). **Test connection** validates the webhook *without* posting to the channel.

Once enabled you'll get color-coded embeds for: publishes (green, or amber naming any Pi-hole that failed), unpublishes, drift-repair retries, adoptions, and drift detections (red, naming exactly what vanished and where). A dead webhook never blocks an operation — failures are logged and skipped.

---

## Running Daleel behind Daleel

Once it's up, the natural move is publishing Daleel through itself: publish `daleel.example.com` → `<docker-host-ip>:8080`. Works fine — it's just another service. Do it *after* setup so you're not sawing off the branch you're standing on.

## Troubleshooting

- **"Bind for 0.0.0.0:8080 failed: port is already allocated"** — something on the host already uses 8080. Change the *left* side of the port mapping in `docker-compose.yml`.
- **Pi-hole test fails with 401** — you're likely using the admin *login* password instead of an *app password*, or targeting a v5 Pi-hole. Create an app password (Settings → Web interface / API) and confirm you're on v6.
- **NPM test fails** — the URL should be the NPM *admin* interface (default port `81`), not port 80/443. Credentials are the same email/password you use to log into NPM's UI.
- **"Could not decrypt a stored secret. Did DALEEL_SECRET_KEY change?"** — exactly what it says. Restore the original key, or delete `./config` and re-run setup.
- **Logs:** `docker logs daleel --tail 50`

## Development

```bash
pip install -r requirements.txt pytest pytest-asyncio
python -m pytest tests/        # 21 tests: orchestration, API, reconciliation, notifications
uvicorn app.main:app --reload  # run without Docker
```

The architecture in one paragraph: `app/providers/` defines three small interfaces (DNS, proxy, notify) plus a registry; concrete providers self-register and declare their own config schema, which the UI renders dynamically — so adding a backend touches zero core code. `app/services/orchestrator.py` owns publish/unpublish semantics (proxy host is the anchor; DNS fans out best-effort into a ledger). `app/services/reconcile.py` owns scan/adopt. The frontend is three static files, no build step; themes are CSS custom-property blocks under `[data-theme]`.

**Wanted:** AdGuard Home provider, Traefik provider, ntfy/Slack notifiers, DNS-only cleanup, multi-domain adoption.

## Roadmap

- [ ] Scheduled background drift scans (currently manual)
- [ ] AdGuard Home support
- [ ] Cleanup action for orphaned DNS-only records
- [ ] Admin password change from the UI
- [ ] SSL certificate selection per service (currently target-level default)

## License

MIT
