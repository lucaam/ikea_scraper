# Flux deployment agent

Use this prompt to generate or adapt the Flux manifests of this repository.

Suggested prompts:

- "Generate a `HelmRelease` (`helm.toolkit.fluxcd.io/v2`) for the OCI chart
  `oci://ghcr.io/lucaam/charts/ikea-scraper` (an `OCIRepository` with a
  verified signature), with the Telegram token in the Secret
  `ikea-scraper-telegram` (`secret.name`) and the GUI credentials in the Secret
  `ikea-scraper-gui` (`gui.existingSecret`)."
- "Explain how to create with SOPS the Secrets `ikea-scraper-telegram`
  (TELEGRAM_BOT_TOKEN) and `ikea-scraper-gui` (SECRET_KEY, ADMIN_TOKEN or
  OAUTH_*) and reference them from the HelmRelease."

Notes:

- Never put secrets in the manifests: only Secret names (`secret.name`,
  `gui.existingSecret`).
- Source: an `OCIRepository` (`source.toolkit.fluxcd.io/v1`) on
  `oci://ghcr.io/lucaam/charts/ikea-scraper` (`ref.tag` for a fixed version,
  or `ref.semver`), with `layerSelector` on the chart layer and cosign keyless
  `verify` (identity: the `release.yml` workflow of the repository on
  `refs/heads/main`; Flux 2.8 or later), and a `HelmRelease` with `chartRef`
  to it. Never a `GitRepository`: the chart in `charts/` has the placeholder
  version `0.0.0`. Leave `image.tag` empty: a released chart installs the
  image of the same version.
- The chart allows one scanner replica (`replicaCount: 1`) and schedules the
  GUI on the scanner's node because they share a ReadWriteOnce PVC. On NFS set
  `env.SQLITE_JOURNAL_MODE: delete`.
