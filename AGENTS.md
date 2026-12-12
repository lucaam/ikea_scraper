# AGENTS: instructions for AI assistants

Reusable prompts and rules for an assistant (Claude Code, Copilot, ...) that
picks up work on this repository. Agent-specific files: `agents/`.

## Dev assistant

Suggested prompt:

> You are a development assistant for `ikea_scraper`.
> - Show the current state (main files, tests), then run the tests locally.
> - Propose the next steps and make minimal, focused changes on a branch.
> - Commit with Conventional Commits messages (`feat: add X`, `fix: correct Y`);
>   the pull request title decides the release.
> - For larger changes, write a short summary and open a draft pull request.

## Release manager

Suggested prompt:

> You are the release manager of `ikea_scraper`. Releases are automatic: every
> push to `main` goes through the "Release" workflow (`release.yml`), which
> computes the version from the Conventional Commits since the last tag
> (`python scripts/release/version.py plan` locally), publishes the signed
> image and chart on GHCR and creates the tag and the release. Check that the
> pull request title has the right type, that the "Release" run on `main` is
> green and that release `vX.Y.Z` has the image (amd64/arm64) and the chart.
> Force or republish a release (`gh workflow run release.yml --ref main -f
> bump=patch` or `-f tag=vX.Y.Z`) only with the user's confirmation; never
> merge without it.

## Local onboarding

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt -r requirements-browser.txt
python -m playwright install chromium      # GUI browser tests (once)
# tests (a throw-away database per test, no network); IKS_BROWSER_TESTS=0 skips the browser ones
python -m pytest -q
# only the GUI in the browser (Playwright; screenshots in ${IKS_SCREENSHOTS_DIR:-/tmp/iks-gui-screenshots})
IKS_BROWSER_TESTS=required python -m pytest -q -m browser tests/browser
# vendored third-party files of the GUI (src/static/vendor)
python scripts/vendor_assets.py check
# lint
pre-commit run --all-files && python scripts/check_docs.py
# run the scanner and the GUI locally (same DB_PATH)
export DB_PATH=/tmp/iks-dev/ikea_tracker.db
python -m src.scanner
SECRET_KEY="$(openssl rand -hex 32)" ADMIN_TOKEN="<admin-token>" \
  uvicorn src.gui:app --host 127.0.0.1 --port 8081
# image
docker build -t iks:dev --build-arg VERSION=0.0.0-dev .
scripts/smoke_test_image.sh iks:dev 0.0.0-dev
# Helm chart
helm lint charts/ikea-scraper --strict && helm unittest charts/ikea-scraper
```

## Rules

- Conventional Commits; English everywhere in the repository (code, comments,
  docs, commits, pull requests). User-facing texts of the GUI and of the
  Telegram messages are Italian; logs are English and never contain the bot
  token.
- `src/config.py` is the only source of the deployment settings: a new one
  also goes in the README configuration table and in the `env` map of
  `charts/ikea-scraper/values.yaml` (`scripts/check_docs.py` checks it; GUI
  settings of `src/gui_auth.py` go in `gui.env` or `gui.secrets`).
  What an administrator changes at runtime belongs in the database
  (`src/db.py` `SETTINGS`), edited in the GUI.
- The scanner and the GUI are separate processes that share only the SQLite
  database: one scanner per database; the GUI writes only what an
  administrator decides and queues work for the scanner (scans, commands).
- Database: every schema change is a new numbered migration in `src/db.py`
  (`_MIGRATIONS`, `SCHEMA_VERSION`); never edit an applied migration, never
  delete user data (the old `legacy_scans` table and files stay).
- Be gentle with IKEA: one request per watched product and scan, the delay
  and backoff of `src/ikea.py`; tests never reach the network.
- GUI: ES modules without a bundler (`src/static/core/` + one view per file
  in `src/static/views/`), no CDN (`src/static/vendor/`), CSP `'self'` with
  Trusted Types: never `innerHTML` and the like, build the DOM with
  `core/dom.js`. GUI tests in Playwright (`tests/browser/`).
- No version commits: the tag `vX.Y.Z` is the only source of the version,
  injected at build time (image: `--build-arg VERSION` → `IKS_VERSION`;
  chart: `helm package --version --app-version`; `Chart.yaml` stays `0.0.0`).
  Rules and workflow in `RELEASE.md`; the script is
  `scripts/release/version.py` (tests in `tests/test_release_version.py`).
- Pull requests are squash-merged: the title (Conventional Commits) becomes
  the commit on `main` and decides the release (`feat` minor,
  `fix`/`perf`/`revert`/`fix(deps)`/`build(deps)` patch,
  `chore`/`docs`/`ci`/... none, `!` major).
- Never push, merge or force-push without the user's explicit confirmation.
