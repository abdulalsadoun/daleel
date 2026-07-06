# Daleel (دليل)

*Publish a service once, correctly, everywhere.*

Daleel is the missing glue between your reverse proxy and your local DNS.
One action creates the Nginx Proxy Manager proxy host **and** the Pi-hole
CNAME record — across every Pi-hole you run — and keeps a ledger so it can
tear them down cleanly and tell you when reality has drifted.

Supports **Pi-hole v6** (the new API) and **Nginx Proxy Manager**. The
provider architecture is pluggable: AdGuard Home, Traefik, and friends are
one class away.

## Quickstart

```bash
cp .env.example .env   # set DALEEL_SECRET_KEY
docker compose up -d
```

Open `http://localhost:8080` and the setup wizard walks you through adding
your first DNS and proxy instances.

## Status

Early scaffold. Core orchestration (publish/unpublish fan-out, ledger,
partial-failure handling) is implemented and tested; web UI in progress.

## Development

```bash
pip install -r requirements.txt pytest pytest-asyncio
python -m pytest tests/
```

## License

MIT
