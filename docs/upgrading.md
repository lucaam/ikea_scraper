# Upgrading from the Flask version

The first version was a single Flask app (port 5000) that kept its state in
`/app/data`:

| Old file | Content |
|---|---|
| `data/ikea_tracker.db` | table `scans`: one row per product, store and scan, with `notification = 'Inviata'` for the offers sent to Telegram |
| `data/products.json` | the watched product names |
| `data/config.json` | `telegram.token`, `telegram.chat_id`, `scan_interval`, `stores` (store names) |

## What the new version does with them

1. **The database is migrated in place** by the first process that opens it
   (scanner or GUI): `DB_PATH` defaults to the same file,
   `data/ikea_tracker.db`; the old table is renamed `legacy_scans` and kept as
   it is, the new tables are added next to it.
2. **The scanner imports the old data, once**, at its first start, in one
   transaction (recorded in the database, so it never runs twice), from the
   files next to the database:
    - every name of `products.json` as a watched product with the *exact
      name* match (the old behaviour);
    - the stores of `config.json` as enabled stores. The old app mapped store
      names to ids with a hard-coded table that had two mistakes, both fixed
      on import: "IKEA Cagliari" had Genova's id (232; Cagliari is 704) and
      "IKEA Chieti" is the Pescara store (029). The store list is then
      refreshed from IKEA, which also brings the stores the old table did not
      know;
    - `telegram.chat_id` as a recipient;
    - `scan_interval` as the scan interval setting (at least 60 s);
    - the offers already notified (`legacy_scans`) as offers already
      announced: the first scan does not send them again.

Nothing is deleted or rewritten: `products.json`, `config.json` and the old
table stay where they are (remove them yourself once you are happy).

The Telegram token is never copied into the database. While
`TELEGRAM_BOT_TOKEN` is not set, the scanner uses `telegram.token` of
`config.json` and logs a warning at every start: set the variable.

## What changes for you

| | Old | New |
|---|---|---|
| Processes | one Flask app | scanner + GUI (two containers of one image) |
| GUI port | 5000 | 8081 |
| GUI login | none | `ADMIN_TOKEN` and/or OAuth, `SECRET_KEY` required |
| Telegram token | `config.json` | `TELEGRAM_BOT_TOKEN` (scanner only) |
| Products, stores, chat, interval | `products.json`, `config.json` | in the database, edited in the GUI |
| Image | `ghcr.io/lucaam/ikea_scraper:latest` (every push) | the same name, released versions only: `X.Y.Z`, `X.Y`, `X`, `latest` |
| User | root | uid 1000 |

## Docker Compose, step by step

The old `docker-compose.yaml` mounted a named volume (`ikea_data`) on
`/app/data` and `config.json` from the host. Keep the old volume:

1. Stop the old container: `docker compose down` in the old directory
   (never with `-v`: it would delete the volume).
2. Find the volume: `docker volume ls | grep ikea_data` (e.g.
   `ikea_scraper_ikea_data`, prefixed with the old project name).
3. The new containers run as uid 1000; the old one ran as root, so give the
   files to that user (a one-off container, nothing else changes):

    ```bash
    docker run --rm -v ikea_scraper_ikea_data:/app/data alpine chown -R 1000:1000 /app/data
    ```

4. If `config.json` was bind-mounted from the host, copy it into the volume
   once (the import reads it next to the database):

    ```bash
    docker run --rm -v ikea_scraper_ikea_data:/app/data -v "$DATA/ikea_scraper/config.json:/config.json:ro" \
      alpine sh -c 'cp /config.json /app/data/config.json && chown 1000:1000 /app/data/config.json'
    ```

5. Download the new `docker-compose.yml` and `.env` (see the README), and
   make the `data` volume point at the old one with a
   `docker-compose.override.yml`:

    ```yaml
    volumes:
      data:
        name: ikea_scraper_ikea_data
        external: true
    ```

6. Fill in `.env` (`SECRET_KEY`, `ADMIN_TOKEN`, `TELEGRAM_BOT_TOKEN`) and
   start: `docker compose up -d`. The log of the scanner shows the import
   (`docker compose logs scanner`), and *Attività* in the GUI lists it.
7. Open `http://127.0.0.1:8081/` (no longer port 5000 or 5166), check
   *Prodotti*, *Negozi* and *Notifiche*.

## Kubernetes

Copy the old `ikea_tracker.db`, `products.json` and `config.json` to the root
of the new data volume (the chart's `db.fileName` is `ikea_tracker.db`)
before the first start, or point `db.pvc.existingClaim` at the old claim.
The files must belong to uid 1000 (the chart sets `fsGroup: 1000`, which
gives the group write access on most volumes).
