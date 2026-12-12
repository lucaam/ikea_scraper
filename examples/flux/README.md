# Flux examples

Flux (v2) manifests that install the chart published by every release on
GHCR (`oci://ghcr.io/lucaam/charts/ikea-scraper`).

Never store secrets in a Git repository in plain text: use SOPS, Sealed
Secrets, External Secrets, or Secrets created outside Git.

Files:

- `ocirepository.yaml`: an `OCIRepository` (`source.toolkit.fluxcd.io/v1`)
  that follows the 1.x releases (`semver`; pin one with `tag` and `digest`
  for reproducible deploys) and accepts only charts signed by the release
  workflow of this repository (`spec.verify`, cosign keyless; Flux 2.8 or
  later).
- `helmrelease.yaml`: a `HelmRelease` (`helm.toolkit.fluxcd.io/v2`) that uses
  the chart of the `OCIRepository` (`chartRef`), with the Telegram token in the
  Secret `ikea-scraper-telegram`, the GUI credentials in the Secret
  `ikea-scraper-gui`, the database on an NFS volume and the GUI behind a
  Gateway API `HTTPRoute`.

Do not use the Git repository as the source: the chart in `charts/` has the
placeholder version `0.0.0` (the release workflow sets the real ones) and an
image `0.0.0` that does not exist.

Usage:

1. Create the namespace `ikea-scraper` and the Secrets
   `ikea-scraper-telegram` (key `TELEGRAM_BOT_TOKEN`) and `ikea-scraper-gui`
   (keys `SECRET_KEY` and `ADMIN_TOKEN`, or `SECRET_KEY` and the `OAUTH_*`
   settings, see docs/oauth.md). With OAuth, register
   `https://ikea.example.com/auth` as the redirect URI and set
   `OAUTH_REDIRECT_URI` to it.
2. Apply the manifests (or add them to a repository managed by Flux):
   `kubectl apply -f examples/flux/`.
3. Check with `flux get sources oci -n ikea-scraper` and
   `flux get helmreleases -n ikea-scraper`.
4. Add the namespace to the `eventSources` of your Flux notification `Alert`
   if you want its events.

Every release's chart deploys the image of the same version: no `image.tag`
is needed in the `HelmRelease` unless you want another version.
