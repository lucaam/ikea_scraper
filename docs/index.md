# IKEA Scraper

IKEA Scraper watches the second-hand offers of IKEA (the "Circular" corner,
*Angolo delle occasioni* in Italy: ex-display items, customer returns,
damaged boxes) in the stores you choose, and sends a Telegram message as soon
as a product you watch shows up, or gets cheaper.

```text
          ┌──────────── SQLite (one file, the only channel) ────────────┐
          │                                                             │
   scanner (python -m src.scanner)                       admin GUI (uvicorn src.gui:app)
   - searches IKEA every few minutes                     - products, stores, recipients, settings
   - records offers, prices, matches                     - offers, scans, notifications, activity
   - sends the Telegram notifications                    - token and/or OAuth login, live updates
   - /health, /metrics on :8080                          - :8081
```

- **One image, two processes.** The scanner holds the Telegram token, the GUI
  holds the login secrets; they share only the database.
- **Few requests.** One paginated request per watched product and scan, for
  all the enabled stores at once, with a pause between requests and backoff
  on errors.
- **Never the same message twice.** Each offer is announced once (and again
  only when its price drops); a failed delivery is retried by the next
  scans, and a restart does not resend anything.
- **History.** Every offer keeps its price history and the time it was first
  and last seen; offers that are sold are marked as gone.
- **Operations.** Prometheus metrics, health checks, a signed multi-arch image
  and a signed Helm chart with every release, Flux examples.

Start with the [quick start of the README](https://github.com/lucaam/ikea_scraper#quick-start),
then:

- [Using the GUI](usage.md): what each view does.
- [Configuration](configuration.md): every environment variable.
- [Deploy](deploy.md): Docker Compose, Helm, Flux, reverse proxy, security.
- [OAuth login](oauth.md): Authentik, Keycloak, Google, GitHub.
- [Upgrading from the Flask version](upgrading.md): what is migrated and how.
- [Local development and testing](local-testing.md).
- [Images, charts and releases](ghcr.md): tags, signatures, verification.
