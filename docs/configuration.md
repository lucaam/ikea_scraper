# Configuration

Deployment settings are environment variables, read once at startup by
`src/config.py` (the GUI credentials by `src/gui_auth.py`). An invalid value
never stops a process: the default is used, and the problem is logged at
startup and listed in the GUI (*Sistema*).

- **Docker / Docker Compose**: variables of the containers (`environment:` or
  the `.env` file, see `examples/docker-compose.env.example`).
- **Helm**: the `env` map of `values.yaml`, rendered for both the scanner and
  the GUI, and `gui.env` for the GUI only. Numbers, booleans and lists are
  rendered as strings (`600`, `true`, `123,456`); `null` means "the
  application default". The chart sets `PORT` and `DB_PATH` itself and takes
  the secrets (`TELEGRAM_BOT_TOKEN`, `SECRET_KEY`, `ADMIN_TOKEN`,
  `OAUTH_CLIENT_SECRET`) from Secrets: see [Deploy](deploy.md#helm).

## Settings edited in the GUI

These live in the database, not in the environment:

| Setting | Where | Notes |
|---|---|---|
| Watched products | *Prodotti* | query, match mode, maximum price, stores, enabled, note |
| Enabled stores | *Negozi* | the list comes from IKEA (`IKEA_STORES_URL`), refreshed every `STORES_REFRESH_HOURS` |
| Telegram recipients | *Notifiche* | added in the GUI; the ones of `TELEGRAM_CHAT_IDS` are shown read-only |
| Scan interval | *Impostazioni* | 60-86400 s; `SCAN_INTERVAL_SECONDS` is its default |
| Pause the scheduled scans | *Impostazioni* | "scan now" still works |
| New offers / price drops / photos | *Impostazioni* | what the notifications contain |

When notifications are off (or there is no token or recipient) the offers
found meanwhile are marked as announced: turning them on later does not
flood the chat with old offers.

## Environment variables

<!-- readme-section: configuration -->
