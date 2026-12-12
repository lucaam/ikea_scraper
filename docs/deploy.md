# Deploy

The image `ghcr.io/lucaam/ikea_scraper` runs either process: the scanner
(default command, `python -m src.scanner`) or the admin GUI
(`uvicorn src.gui:app ...`). Both need the same database file (`DB_PATH`,
`/app/data/ikea_tracker.db` in the image) on a volume they share, run as uid
1000 and work with a read-only root filesystem (only `/app/data` and `/tmp`
are written).

Rules for every deployment:

- **exactly one scanner** (a second one would send every notification twice);
- the scanner and the GUI on **the same host**, sharing the volume;
- the GUI behind **HTTPS** when it is reachable from other machines;
- the scanner's port 8080 (`/health`, `/metrics`) **never public**.

## Docker Compose

`docker-compose.yml` runs both containers from the release image, with a
named volume for the database:

```bash
cp examples/docker-compose.env.example .env     # fill in SECRET_KEY, ADMIN_TOKEN, TELEGRAM_BOT_TOKEN
docker compose up -d
docker compose logs -f scanner
```

- `IKS_IMAGE` in `.env` pins another image (e.g. `ghcr.io/lucaam/ikea_scraper:1.0.0`);
  `docker compose pull && docker compose up -d` updates.
- The ports are published on `127.0.0.1` (`BIND_ADDRESS` changes it): put a
  reverse proxy with TLS in front of the GUI.
- Behind a reverse proxy in another container of the same Compose network,
  set `FORWARDED_ALLOW_IPS` to the address the proxy connects from (the
  gateway of the network, e.g. `172.18.0.1`, or the proxy container's
  address) and `SESSION_COOKIE_SECURE=true`. Without it every client looks
  like the proxy: the login throttling would then count everybody together.
- The scanner has `stop_grace_period: 30s`: it lets the scan in progress
  stop at the next product (`SCANNER_SHUTDOWN_TIMEOUT_SECONDS`, 20 s).

Health: `curl http://127.0.0.1:8080/health` (scanner) and
`curl http://127.0.0.1:8081/health` (GUI). The image `HEALTHCHECK` probes the
scanner; the GUI service of the Compose file has its own.

## Helm

The chart is published with every release as
`oci://ghcr.io/lucaam/charts/ikea-scraper`, with the same version as the image
(`image.tag` defaults to the chart's `appVersion`). Never install it from the
Git checkout: `charts/ikea-scraper` has the placeholder version `0.0.0`.

```bash
kubectl create namespace ikea-scraper
kubectl -n ikea-scraper create secret generic ikea-scraper-telegram \
  --from-literal=TELEGRAM_BOT_TOKEN='<token>'
helm upgrade --install ikea-scraper oci://ghcr.io/lucaam/charts/ikea-scraper \
  --version <version> -n ikea-scraper \
  --set secret.name=ikea-scraper-telegram
kubectl -n ikea-scraper get secret ikea-scraper-gui-secret \
  -o jsonpath='{.data.ADMIN_TOKEN}' | base64 -d; echo
```

What it creates (release `ikea-scraper`; another release name `<r>` gives
`<r>-ikea-scraper`):

| Object | Name | Notes |
|---|---|---|
| Deployment (scanner) | `ikea-scraper` | 1 replica (0 stops it), Recreate, `/health` probes |
| Deployment (GUI) | `ikea-scraper-gui` | `gui.enabled`; required podAffinity to the scanner's node |
| PVC | `ikea-scraper-data` | `db.pvc.*`, `helm.sh/resource-policy: keep` (survives an uninstall); `db.pvc.existingClaim` reuses one |
| Secret (token) | `secret.name`, or `ikea-scraper-telegram` from `secret.botToken` | key `secret.botTokenKey` (`TELEGRAM_BOT_TOKEN`) |
| Secret (GUI) | `gui.existingSecret`, or `ikea-scraper-gui-secret` | generated `SECRET_KEY` and (without OAuth) `ADMIN_TOKEN`, kept across upgrades; `gui.secrets.*` |
| Services | `ikea-scraper` (80 → 8080), `ikea-scraper-gui` (8081) | |
| Ingress / HTTPRoute | `ikea-scraper` / `ikea-scraper-gui` | `ingress.*` / `gatewayApi.*`, to the GUI only |
| ServiceMonitor | `ikea-scraper` | `metrics.serviceMonitor.enabled` |
| ServiceAccount | `ikea-scraper-sa` | no API token mounted |

Settings: the `env` map (both processes) and `gui.env` (GUI only), see
[Configuration](configuration.md). The chart refuses secrets in plain text in
those maps and the variables it manages (`PORT`, `DB_PATH`,
`FORWARDED_ALLOW_IPS`). `SCANNER_SHUTDOWN_TIMEOUT_SECONDS` defaults to
`terminationGracePeriodSeconds` (30) minus 10 s.

Pods run as uid/gid 1000 with `fsGroup: 1000`, `runAsNonRoot`, a read-only
root filesystem, no capabilities, no privilege escalation and the
`RuntimeDefault` seccomp profile: they meet Pod Security "restricted".

### Storage

- A local (block) volume: keep the default `SQLITE_JOURNAL_MODE` (WAL).
- NFS or SMB: set `env.SQLITE_JOURNAL_MODE: delete`. WAL needs shared memory
  between the processes, which network filesystems do not provide safely.
- The volume is ReadWriteOnce: the GUI is scheduled on the scanner's node
  (`gui.colocateWithScanner`), and the scanner prefers the GUI's node. With
  `replicaCount: 0` the GUI stays Pending.

### Exposing the GUI

Gateway API (e.g. Traefik):

```yaml
gatewayApi:
  enabled: true
  gatewayName: traefik-gateway
  gatewayNamespace: traefik
  sectionName: websecure
  hosts: [ikea.example.com]
gui:
  env:
    SESSION_COOKIE_SECURE: true
```

Ingress:

```yaml
ingress:
  enabled: true
  className: nginx
  hosts:
    - host: ikea.example.com
      paths: [{path: /, pathType: Prefix}]
  tls:
    - secretName: ikea-example-tls
      hosts: [ikea.example.com]
```

`gui.forwardedAllowIps` (default `*`) is the list of addresses uvicorn trusts
for `X-Forwarded-*`. `*` is fine while only the ingress controller can reach
the GUI Service; then the per-address login limits see the left-most
`X-Forwarded-For` address, which the client writes, so only the limits shared
by all addresses hold. Narrow it to the network of the ingress controller
(e.g. `10.42.0.0/16`) to make uvicorn take the address the controller
appended.

### Monitoring

`/metrics` of the scanner (scraped by the ServiceMonitor):

| Metric | Type | Meaning |
|---|---|---|
| `iks_build_info{version}` | info | version of the scanner |
| `iks_scans_total{trigger,status}` | counter | scans by trigger (schedule, startup, manual) and outcome |
| `iks_scan_duration_seconds` | histogram | duration of the scans |
| `iks_ikea_requests_total{endpoint,outcome}` | counter | requests to IKEA |
| `iks_ikea_request_duration_seconds` | histogram | latency of the requests to IKEA |
| `iks_offers_new_total`, `iks_offers_gone_total`, `iks_price_drops_total` | counter | offers found, gone, cheaper |
| `iks_notifications_total{kind,status}` | counter | Telegram messages sent / failed |
| `iks_last_scan_timestamp_seconds`, `iks_last_successful_scan_timestamp_seconds` | gauge | when the last (successful) scan ended |
| `iks_offers_available`, `iks_watches_enabled`, `iks_stores_enabled` | gauge | current totals |

An alert on `time() - iks_last_successful_scan_timestamp_seconds > 3 * <interval>`
catches a scanner that stopped working, e.g. after a change of IKEA's API.

## Flux

[`examples/flux/`](https://github.com/lucaam/ikea_scraper/tree/main/examples/flux)
has an `OCIRepository` that accepts only the charts signed by the release
workflow of this repository (cosign keyless, `spec.verify`; Flux 2.8 or
later) and a `HelmRelease` that uses it (`chartRef`), with the Secrets
created outside Git (SOPS, Sealed Secrets, External Secrets). For a homelab
layout with Traefik's Gateway API, Authentik, NFS storage and SOPS secrets:

```yaml
values:
  secret:
    name: ikea-scraper-telegram          # TELEGRAM_BOT_TOKEN (SOPS)
  gui:
    existingSecret: ikea-scraper-gui     # SECRET_KEY + OAUTH_* (SOPS)
    env:
      SESSION_COOKIE_SECURE: true
  env:
    SQLITE_JOURNAL_MODE: delete          # the PVC is on NFS
  db:
    pvc:
      storageClass: nfs-flash
  gatewayApi:
    enabled: true
    gatewayName: traefik-gateway
    gatewayNamespace: traefik
    sectionName: websecure
    hosts: [ikea.example.com]
  metrics:
    serviceMonitor:
      enabled: true
```

Pin the release in the `OCIRepository` (`ref.tag`, or `ref.semver` to follow
releases); Renovate can update `ref.tag` and its digest together.

## Security of the GUI

- **Login**: `ADMIN_TOKEN` (compared in constant time, failed attempts
  throttled per address and globally) and/or OAuth2 / OIDC with PKCE.
- **Sessions on the server**: the cookie carries only a random id; logout and
  revocation (*Accessi*) end a session even if its cookie was copied;
  rotating `ADMIN_TOKEN` ends every token session; sessions expire after
  `SESSION_MAX_AGE_SECONDS` and after `SESSION_IDLE_TIMEOUT_SECONDS` without
  activity (the automatic reloads of an open tab do not count).
- **CSRF**: state-changing requests authenticated by the cookie must come
  from the GUI's own origin (`Sec-Fetch-Site`, `Origin`); API clients use the
  `Authorization: Bearer` header.
- **Limits**: request bodies above 64 KiB are refused; state-changing
  requests and the login pages are rate-limited per client address.
- **Browser hardening**: a Content Security Policy that allows only the GUI's
  own scripts and styles (images also from `https://www.ikea.com`), Trusted
  Types (no HTML built from strings), `frame-ancestors 'none'`,
  `X-Content-Type-Options`, a strict `Referrer-Policy` and
  `Permissions-Policy`, HSTS over HTTPS; every third-party file is vendored
  and verified (`scripts/vendor_assets.py check`), no CDN.
- **Secrets stay on the server**: the GUI never shows the Telegram token,
  the OAuth client secret or `SECRET_KEY`; the GUI process does not even
  receive the Telegram token.

### Limits on requests

Per client address and minute: 120 state-changing requests without the
bearer token, 30 `GET /login` / `GET /auth` (300 from all addresses
together); 10 failed token logins per address in 5 minutes (100 from all
addresses). Over a limit the GUI answers 429 with `Retry-After`.

## Backups

The whole state is the SQLite file. Copy it while the processes run with
SQLite's own backup:

```bash
docker compose exec scanner python -c "import sqlite3; s = sqlite3.connect('/app/data/ikea_tracker.db'); d = sqlite3.connect('/app/data/backup.db'); s.backup(d)"
kubectl -n ikea-scraper exec deploy/ikea-scraper -- python -c "import sqlite3; s = sqlite3.connect('/app/data/ikea_tracker.db'); d = sqlite3.connect('/app/data/backup.db'); s.backup(d)"
```

then copy `backup.db` off the volume.
