# Dev agent instructions

Goal: continue the development of ikea_scraper.

1. Quick context:
   - the scanner (`python -m src.scanner`, also `python -m src`) searches every
     enabled watched product in the enabled stores (`src/engine.py`, IKEA
     client `src/ikea.py`, matching `src/matching.py`), records offers, price
     history and matches in SQLite (`src/db.py`, `DB_PATH`), sends the
     Telegram notifications (`src/telegram.py`), runs the work queued by the
     GUI and serves `/health` and `/metrics` on `PORT` (8080, `src/health.py`,
     `src/metrics.py`);
   - the GUI (`uvicorn src.gui:app`, port 8081) is a separate process that
     reads the database and writes only what an administrator decides
     (`src/gui.py`, `src/gui_auth.py`, `src/gui_queries.py`,
     `src/ws_broadcast.py`, `src/static/`);
   - `src/legacy.py` imports the data of the old Flask app once.
2. First checks:
   - `pip install -r requirements.txt -r requirements-dev.txt`;
   - `python -m pytest -q`;
   - `pre-commit run --all-files` and `python scripts/check_docs.py`.
3. Rules:
   - new deployment settings only in `src/config.py`, documented in the README
     and in the chart `env` map; runtime settings in `db.SETTINGS`;
   - database calls from async code through `await db.aio(...)`;
   - schema changes as new migrations; never delete user data;
   - no `except Exception: pass`; Italian texts for users, English logs,
     never the token in a log;
   - tests without network, real IKEA or real Telegram (`httpx.MockTransport`).
4. Frequent tasks (prompts):
   - "IKEA changed a field of the offers API: update `src/ikea.py` and its
     fixtures."
   - "Add a notification channel besides Telegram."
   - "Add a filter to the offers view of the GUI."
5. Pushing and deployment:
   - the expected remote is `git@github.com:lucaam/ikea_scraper.git`;
   - the agent does NOT push, merge or force-push without the user's
     explicit confirmation.
