# IKEA Scraper

[![CI](https://github.com/lucaam/ikea_scraper/actions/workflows/ci.yml/badge.svg)](https://github.com/lucaam/ikea_scraper/actions/workflows/ci.yml)
[![Release](https://github.com/lucaam/ikea_scraper/actions/workflows/release.yml/badge.svg)](https://github.com/lucaam/ikea_scraper/actions/workflows/release.yml)
[![GHCR image](https://img.shields.io/docker/v/ghcr.io/lucaam/ikea_scraper?label=ghcr.io&sort=semver)](https://github.com/lucaam/ikea_scraper/pkgs/container/ikea_scraper)

Watches the second-hand corner of IKEA (the "Circular" / *Angolo delle
occasioni* offers: ex-display items, returns, damaged boxes) in the stores you
choose, and sends a Telegram message as soon as a product you watch shows up,
or gets cheaper. An admin GUI manages the watched products, the stores and
the recipients, and shows every offer, scan and notification.

Documentation: <https://lucaam.github.io/ikea_scraper/>

## How it works

One image, two processes, one SQLite database (the only channel between
them):

- **scanner** (`python -m src.scanner`): every few minutes it searches each
  watched product in the enabled stores (one paginated request to IKEA's
  public offers API per product, all stores at once), records the offers it
  finds with their price history, notices the ones that are gone and sends
  the Telegram notifications. It also runs what the GUI queues (scan now,
  test message, store list refresh). `/health` and `/metrics` (Prometheus)
  on port 8080.
- **admin GUI** (`uvicorn src.gui:app`, port 8081): products, stores, offers,
  scans, notifications, activity, settings, sessions and system status, with
  live updates. Login with an admin token and/or OAuth2 / OpenID Connect
  (Authentik, Keycloak, Google, GitHub, ...).

What a notification contains: product name and description, price (with the
full price and the discount), condition, reason of the discount, store, a
link to the offer on ikea.com and the product photo. Each offer is announced
once; a later price drop is announced again (configurable).

Matching modes of a watched product:

| Mode | Matches |
|---|---|
| exact name | the product name equals the query (e.g. `BILLY`); the behaviour of the old app |
| all words | every word of the query is in the name or the description (e.g. `divano letto`) |
| any result | every result of IKEA's own search for the query |

Each watched product can also have a maximum price and its own subset of the
enabled stores.

## Screenshots

The browser tests take a screenshot of every view of the GUI, in the light
and dark themes and on a phone: they are the `gui-screenshots` artifact of
the "GUI browser tests" job of [CI](https://github.com/lucaam/ikea_scraper/actions/workflows/ci.yml),
and locally `IKS_BROWSER_TESTS=required python -m pytest -m browser tests/browser`
writes them to `/tmp/iks-gui-screenshots`.

## Quick start

### Docker Compose

```bash
curl -fsSLO https://raw.githubusercontent.com/lucaam/ikea_scraper/main/docker-compose.yml
curl -fsSL -o .env https://raw.githubusercontent.com/lucaam/ikea_scraper/main/examples/docker-compose.env.example
# fill in .env: SECRET_KEY, ADMIN_TOKEN, TELEGRAM_BOT_TOKEN
docker compose up -d
```

Open <http://127.0.0.1:8081/>, log in with `ADMIN_TOKEN`, then:

1. **Negozi**: enable the stores to watch (the list comes from IKEA).
2. **Prodotti**: add the products (e.g. `KALLAX`, exact name).
3. **Notifiche**: add the Telegram chats (or set `TELEGRAM_CHAT_IDS`) and
   send a test message. The chat must have started the bot first (`/start`).
4. **Panoramica**: *Scansiona ora*, or wait for the next scan.

### Kubernetes (Helm)

Every release publishes a signed chart with the same version as the image:

```bash
kubectl create namespace ikea-scraper
kubectl -n ikea-scraper create secret generic ikea-scraper-telegram \
  --from-literal=TELEGRAM_BOT_TOKEN='<token>'
helm upgrade --install ikea-scraper oci://ghcr.io/lucaam/charts/ikea-scraper \
  --version <version> -n ikea-scraper --set secret.name=ikea-scraper-telegram
```

The chart creates the GUI Secret with a generated `SECRET_KEY` and
`ADMIN_TOKEN` (or uses `gui.existingSecret`), exposes the GUI with an
Ingress or a Gateway API HTTPRoute and scrapes `/metrics` with a
ServiceMonitor. Flux (OCIRepository with cosign verification + HelmRelease):
[`examples/flux/`](examples/flux/README.md). Details: [Deploy](docs/deploy.md).

### Upgrading from the old Flask version

The new scanner migrates the old database (`data/ikea_tracker.db`) in place
and imports `data/products.json` and `data/config.json` once: the watched
products, the stores, the chat id and the scan interval move into the
database, and the offers already notified are not sent again. Nothing is
deleted. Set `TELEGRAM_BOT_TOKEN` (the token in `config.json` still works,
with a warning), `SECRET_KEY` and `ADMIN_TOKEN`; the GUI moved from port 5000
to 8081. Step by step: [Upgrading](docs/upgrading.md).

## Configuration

Deployment settings are environment variables, read once at startup by
`src/config.py` (the GUI credentials by `src/gui_auth.py`). An invalid value
never stops a process: the default is used and the problem is logged at
startup and shown in the GUI (*Sistema*). What an administrator changes at
runtime lives in the database and is edited in the GUI: watched products,
enabled stores, recipients, the scan interval (`SCAN_INTERVAL_SECONDS` is
only its default), pausing the scans and the notification options.

<!-- section:configuration:start -->
#### IKEA

| Variable | Default | Description |
|---|---|---|
| `IKEA_COUNTRY` | `it` | Country of the IKEA site (two letters): the offers and the store list are per country, ikea.com/`<country>`/`<language>`. |
| `IKEA_LANGUAGE` | `it` | Language of the IKEA site (two letters). |
| `IKEA_OFFERS_URL` | the public Circular API | URL of the offers API; `{country}` and `{language}` are replaced. Change it only if IKEA moves it. |
| `IKEA_STORES_URL` | the store list of ikea.com | URL of the store list (JSON); `{country}` and `{language}` are replaced. |
| `IKEA_USER_AGENT` | `Mozilla/5.0 (compatible; ikea-scraper/<version>; +https://github.com/lucaam/ikea_scraper)` | User-Agent of the requests to IKEA. |
| `IKEA_TIMEOUT_SECONDS` | `20` | Timeout of one request to IKEA (1-300). |
| `IKEA_MAX_RETRIES` | `3` | Retries after a network error, HTTP 429 or 5xx, with exponential backoff that honours `Retry-After` (0-10). |
| `IKEA_REQUEST_DELAY_SECONDS` | `1.0` | Pause between two requests to IKEA (0-60): the API is public, be gentle. |
| `IKEA_PAGE_SIZE` | `64` | Results per page (1-64, the API maximum). |
| `IKEA_MAX_PAGES` | `10` | Pages read per product search (1-100). A search with more results is *truncated*: nothing is marked as gone for it; narrow the query. |
| `IKEA_PROXY` | - | HTTP(S) proxy for the requests to IKEA, e.g. `http://proxy:3128`. |

#### Scanner

| Variable | Default | Description |
|---|---|---|
| `SCAN_INTERVAL_SECONDS` | `600` | Default of the scan interval (60-86400). The value saved in the GUI (*Impostazioni*) wins. |
| `SCAN_ON_START` | `true` | Scan as soon as the scanner starts (otherwise after one interval). |
| `SCANNER_POLL_SECONDS` | `2` | How often the scanner looks for work queued from the GUI (0.2-60). |
| `SCANNER_HEARTBEAT_SECONDS` | `5` | How often the scanner writes its heartbeat for the GUI and `/health` (1-60). |
| `STORES_REFRESH_HOURS` | `24` | Refresh the IKEA store list every N hours (0-720; `0`: only from the GUI). The list is always downloaded when the database has no store. |
| `SCANNER_SHUTDOWN_TIMEOUT_SECONDS` | `20` | Seconds the scan in progress may take to stop on SIGTERM (0-600). Keep the container stop timeout (Compose `stop_grace_period`, Kubernetes `terminationGracePeriodSeconds`) about 10 s longer; the chart derives it. |
| `HOST` | `0.0.0.0` | Bind address of the scanner's `/health` and `/metrics`. |
| `PORT` | `8080` | Port of the scanner's `/health` and `/metrics` (the chart sets it from `containerPort`). |

#### Telegram

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | - | Token of the bot that sends the notifications (from [@BotFather](https://t.me/BotFather)); scanner only, keep it in a Secret. Without it the offers are recorded but nothing is sent. |
| `TELEGRAM_CHAT_IDS` | - | Recipients managed by the deployment, comma separated: a chat id (negative for groups and channels) or `@channelname`. Read-only in the GUI, in addition to the recipients added there. |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | Base URL of the Bot API (e.g. a local Bot API server). |
| `TELEGRAM_TIMEOUT_SECONDS` | `20` | Timeout of a Bot API call (1-300). |
| `TELEGRAM_MAX_RETRIES` | `3` | Retries after a network error, a 5xx or a flood wait (429, honouring `retry_after`) (0-10). |

#### Database and retention

| Variable | Default | Description |
|---|---|---|
| `DB_PATH` | `data/ikea_tracker.db` (image: `/app/data/ikea_tracker.db`) | The SQLite file shared by the scanner and the GUI (the chart sets it from `db.pvc.mountPath` and `db.fileName`). The default is the file of the old app, migrated in place. |
| `SQLITE_JOURNAL_MODE` | `wal` | `wal` needs a local filesystem; `delete` or `truncate` (rollback journal, `synchronous=FULL`) for a database on NFS/SMB. A database already in WAL switches as soon as no other connection is open. |
| `SCAN_RETENTION_DAYS` | `30` | Days of scan runs and their per-product results (`0` keeps them). |
| `EVENTS_RETENTION_DAYS` | `90` | Days of the activity log and of the notification log (`0` keeps them). |
| `GONE_OFFERS_RETENTION_DAYS` | `365` | Days an offer that is no longer available is kept, with its price history (`0` keeps them). |

#### Logging and health

| Variable | Default | Description |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (both processes). Logs go to stdout, in UTC. |
| `HEALTH_DEBUG` | `false` | Diagnostic details on `/health` (keep false in production). |
| `IKS_VERSION` | `0.0.0-dev` | The version of the code, set at build time by the image (`--build-arg VERSION`); shown in the logs, the GUI and `/metrics` (`iks_build_info`). Do not set it by hand. |

#### Admin GUI

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | random per process | Signs the session cookie: at least 32 random characters (`openssl rand -hex 32`). Without it sessions end at every restart. |
| `ADMIN_TOKEN` | - | Token login (form or `Authorization: Bearer` header for scripts); at least 16 characters. The GUI needs it or OAuth. |
| `SESSION_COOKIE_SECURE` | `auto` | `auto`: the session cookie is `Secure` when the request arrives over HTTPS (directly or from a trusted proxy); `true` / `false` force it. |
| `SESSION_MAX_AGE_SECONDS` | `43200` | Lifetime of a GUI session (300-604800). |
| `SESSION_IDLE_TIMEOUT_SECONDS` | `7200` | A session ends after this many seconds without activity (`0` = never; 300 up to the session lifetime). |
| `GUI_TRUSTED_ORIGINS` | - | Extra origins accepted for state-changing requests, comma separated (e.g. when a proxy rewrites `Host`). The origin of `OAUTH_REDIRECT_URI` is always trusted. |
| `GUI_DB_POLL_SECONDS` | `1` | How often the GUI reads new events from the database for the live view (0.2-60). |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | uvicorn: addresses whose `X-Forwarded-*` headers are trusted (the reverse proxy); the chart passes `gui.forwardedAllowIps`. |
| `OAUTH_CLIENT_ID` | - | OAuth2 / OIDC client id ([OAuth](docs/oauth.md)). |
| `OAUTH_CLIENT_SECRET` | - | OAuth2 client secret (a secret: Secret or `.env`). |
| `OAUTH_SERVER_METADATA_URL` | - | OpenID discovery URL (`https://<idp>/.well-known/openid-configuration`): endpoints and keys come from there. Recommended. |
| `OAUTH_AUTHORIZE_URL` | - | Authorization endpoint, for providers without discovery (GitHub). |
| `OAUTH_TOKEN_URL` | - | Token endpoint, for providers without discovery. |
| `OAUTH_USERINFO_URL` | - | Userinfo endpoint (identity claims), for providers without discovery. |
| `OAUTH_JWKS_URI` | - | Keys that verify the ID token when the endpoints are explicit. |
| `OAUTH_ISSUER` | - | Expected issuer of the ID token when the endpoints are explicit. |
| `OAUTH_SCOPE` | `openid profile email` | Scopes asked for (add `groups` when the provider needs it for the group claim). |
| `OAUTH_REDIRECT_URI` | from the request | Public callback URL, e.g. `https://ikea.example.com/auth`; set it behind a reverse proxy. |
| `OAUTH_ADMIN_GROUPS` | - | Provider groups (comma separated) whose members are administrators. Other users are administrators only if an admin gives their e-mail the `admin` role in the GUI (*Accessi*). |
| `OAUTH_ASSUME_EMAIL_VERIFIED` | `false` | Trust e-mails without an `email_verified` claim for the roles given in the GUI (GitHub). Never with Microsoft Entra ID. |
| `OAUTH_TIMEOUT_SECONDS` | `10` | Timeout of the calls to the identity provider (1-60). |
<!-- section:configuration:end -->

## Deployment notes

- **One scanner only.** A second scanner would send every notification twice:
  the chart refuses more than one replica and updates it with the Recreate
  strategy; with Compose do not scale the `scanner` service.
- **SQLite on NFS**: set `SQLITE_JOURNAL_MODE=delete` (WAL needs a local
  filesystem). The scanner and the GUI must run on the same host (the chart
  schedules the GUI next to the scanner: the volume is ReadWriteOnce).
- **Reverse proxy**: serve the GUI over HTTPS only, pass the proxy's address
  in `FORWARDED_ALLOW_IPS` (Compose) or `gui.forwardedAllowIps` (Helm), and set
  `OAUTH_REDIRECT_URI` with OAuth. Never expose the scanner's port 8080.
- **GUI security**: server-side sessions (logout and revocation really end
  them), CSRF protection by origin, throttled logins, a strict Content
  Security Policy with Trusted Types and no third-party CDN, no secrets in
  the browser. Details: [Deploy](docs/deploy.md#security-of-the-gui).
- **Be gentle with IKEA**: one request per watched product and scan, a pause
  between requests, backoff on errors. A scan interval below 5 minutes brings
  nothing: the offers do not change that fast.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt -r requirements-browser.txt
python -m playwright install chromium        # browser tests of the GUI (once)
python -m pytest -q                          # every test, no network
pre-commit install && pre-commit run --all-files && python scripts/check_docs.py
```

Running both processes locally, the chart, the image and the release
pipeline: [Local development and testing](docs/local-testing.md),
[CONTRIBUTING.md](CONTRIBUTING.md), [RELEASE.md](RELEASE.md).

## Releases

Every merge to `main` with a releasable Conventional Commit (`feat`, `fix`,
`perf`, `revert`, `fix(deps)`, breaking changes) is released automatically:
`ghcr.io/lucaam/ikea_scraper:X.Y.Z` (linux/amd64 and linux/arm64, also
`latest`) and the chart `oci://ghcr.io/lucaam/charts/ikea-scraper` `X.Y.Z`,
both signed with cosign and attested. See [Images, charts and
releases](docs/ghcr.md).
