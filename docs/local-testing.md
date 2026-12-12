# Local development and testing

## Setup

Python 3.14 or later (the image and CI use 3.15):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt -r requirements-browser.txt
python -m playwright install chromium      # browser tests of the GUI (once)
pre-commit install                          # hooks on commit (lint) and push (tests)
pre-commit install --hook-type commit-msg   # Conventional Commits check
npm ci                                      # commitlint (optional locally)
```

## Running both processes

Both read the same database: point `DB_PATH` at a scratch file.

```bash
export DB_PATH=/tmp/iks-dev/ikea_tracker.db
# terminal 1: the scanner (without TELEGRAM_BOT_TOKEN it records offers, sends nothing)
TELEGRAM_BOT_TOKEN='<a test bot>' python -m src.scanner
# terminal 2: the GUI on http://127.0.0.1:8081/
SECRET_KEY="$(openssl rand -hex 32)" ADMIN_TOKEN=dev-admin-token-0123 \
  uvicorn src.gui:app --host 127.0.0.1 --port 8081 --no-server-header --ws-max-size 65536
```

The scanner talks to the real IKEA API: keep the scan interval high and the
watched products few while developing. `IKEA_OFFERS_URL` and
`IKEA_STORES_URL` point it at a fake server when needed.

## Tests

```bash
python -m pytest -q                         # every test (none reaches the network)
IKS_BROWSER_TESTS=0 python -m pytest -q     # without the browser tests
IKS_BROWSER_TESTS=required python -m pytest -q -m browser tests/browser
```

- Every test gets its own database file (`tests/conftest.py`); the IKEA and
  Telegram clients are tested with `httpx.MockTransport`.
- The browser tests start the GUI on a seeded database and drive it with
  Playwright (Chromium): every view, both themes, a phone viewport, no
  console error and no CSP or Trusted Types violation. They save screenshots
  in `${IKS_SCREENSHOTS_DIR:-/tmp/iks-gui-screenshots}`; in CI they are the
  `gui-screenshots` artifact.

## Linters and documentation

```bash
pre-commit run --all-files     # ruff, black, isort, shellcheck, actionlint, zizmor, schemas, helm lint
python scripts/check_docs.py   # every setting is in README.md and in the chart
mkdocs serve                   # the documentation site on http://127.0.0.1:8000/
mkdocs build --strict
```

A new setting goes in `src/config.py`, in the configuration table of
`README.md` and in the `env` map of `charts/ikea-scraper/values.yaml`
(`check_docs.py` fails otherwise; a GUI setting of `src/gui_auth.py` goes in
`gui.env` or `gui.secrets`).

## Helm chart

```bash
helm lint charts/ikea-scraper --strict
for values in charts/ikea-scraper/ci/*-values.yaml; do helm lint charts/ikea-scraper --strict -f "$values"; done
helm plugin install https://github.com/helm-unittest/helm-unittest.git --version 1.3.0 --verify=false
helm unittest charts/ikea-scraper
helm template iks charts/ikea-scraper -f charts/ikea-scraper/ci/gateway-values.yaml
```

The test suites are in `charts/ikea-scraper/tests/`; CI also validates every
`ci/*-values.yaml` rendering with kubeconform.

## Image

```bash
docker build -t iks:dev --build-arg VERSION=0.0.0-dev .
scripts/smoke_test_image.sh iks:dev 0.0.0-dev     # the checks of CI and of the release
```

The smoke test runs both processes as the chart does (read-only root
filesystem, uid 1000, shared volume) with `--network none`: nothing reaches
IKEA or Telegram.

## Release preview

```bash
git fetch --tags
python scripts/release/version.py plan                      # the next release and its notes
python scripts/release/version.py check-title "fix(scanner): ..."
./scripts/prepare_release.sh                                # the pre-merge checks
```
