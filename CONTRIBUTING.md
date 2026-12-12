# Contributing

## Workflow

1. Create a branch from `main` (`feat/...`, `fix/...`, `docs/...`).
2. Make focused changes with tests; keep the English-only rule for code,
   comments, docs, commits and pull requests (the GUI and the Telegram
   messages are Italian).
3. Run the checks locally (below), push, open a pull request with a
   [Conventional Commits](https://www.conventionalcommits.org/) title: it
   becomes the squash commit on `main` and decides the release (`feat`
   minor, `fix`/`perf`/`revert`/`fix(deps)` patch, `!` major, the other types
   none; see [RELEASE.md](RELEASE.md)).
4. Every required check must be green; the branch is squash-merged. Update a
   branch by rebasing it on `main`, not by merging `main` into it.

## Local checks

```bash
python -m pytest -q
pre-commit run --all-files
python scripts/check_docs.py
helm lint charts/ikea-scraper --strict && helm unittest charts/ikea-scraper
mkdocs build --strict
./scripts/prepare_release.sh      # all of the above, plus commitlint and the release preview
```

Hooks: `pre-commit install` (linters on commit, tests on push) and
`pre-commit install --hook-type commit-msg` (Conventional Commits; `npm ci`
installs commitlint).

## Code layout

| Path | What |
|---|---|
| `src/config.py` | every deployment setting (environment variables) |
| `src/db.py` | SQLite schema, migrations and every query; runtime settings (`SETTINGS`) |
| `src/legacy.py` | one-time import of the old Flask app's data |
| `src/ikea.py`, `src/matching.py` | IKEA offers and stores API client; query matching |
| `src/engine.py`, `src/scanner.py` | one scan; the scanner process (schedule, commands, heartbeat, shutdown) |
| `src/telegram.py` | Telegram Bot API client and message formatting |
| `src/health.py`, `src/metrics.py` | the scanner's `/health` and `/metrics` |
| `src/gui.py`, `src/gui_auth.py`, `src/gui_queries.py`, `src/ws_broadcast.py` | the admin GUI: API, authentication, queries, live updates |
| `src/static/`, `src/templates/` | the GUI front end (ES modules, vendored assets) and its two server pages |
| `charts/ikea-scraper/` | the Helm chart, its unit tests and CI values |
| `scripts/` | release planning, smoke test, docs check, vendored assets |
| `tests/` | pytest suites (`tests/browser/`: Playwright) |

## Rules of thumb

- A new deployment setting: `src/config.py` + the README configuration table +
  the chart `env` map (`check_docs.py` enforces it). Something an
  administrator should change at runtime: a setting in `db.SETTINGS`, edited
  in the GUI.
- A schema change: a new migration in `src/db.py`, with a test that migrates
  a database of the previous version. Never delete user data.
- Tests never use the network: `httpx.MockTransport` for IKEA and Telegram.
- The GUI builds the DOM with `src/static/core/dom.js` only (Trusted Types:
  no `innerHTML`), loads nothing from a CDN, and every view is covered by the
  browser tests.
- Workflows: actions pinned by SHA, `permissions: {}` at the top and the
  minimum per job, `persist-credentials: false`, a `timeout-minutes` on every
  job (actionlint and zizmor check them).
