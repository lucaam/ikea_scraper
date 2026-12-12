# Images, charts and releases

Every release `vX.Y.Z` publishes to GitHub Container Registry, with the same
version:

```text
ghcr.io/lucaam/ikea_scraper:X.Y.Z               # image (linux/amd64, linux/arm64)
ghcr.io/lucaam/ikea_scraper:latest              # the latest release
oci://ghcr.io/lucaam/charts/ikea-scraper X.Y.Z  # Helm chart
```

- Image tags: `X.Y.Z`, `X.Y`, `X` (from 1.0.0 on), `latest` and
  `sha-<commit>`. `X.Y`, `X` and `latest` move only to the highest release.
  Before the rewrite every push to `main` overwrote `latest` and added a
  `v<timestamp>` tag: those old tags stay, no new ones are made.
- OCI labels and annotations (version, commit, build date, source), and
  BuildKit's SBOM and SLSA provenance (`mode=max`) inside the image.
- Image and chart are signed with cosign (keyless, Sigstore) and have a
  GitHub provenance attestation; the chart `.tgz` is attached to the GitHub
  release.
- The version is written into the image at build time (`--build-arg
  VERSION=X.Y.Z` → `IKS_VERSION`): it shows in the startup logs, in the GUI,
  in `/metrics` (`iks_build_info`) and in `/health` with `HEALTH_DEBUG=true`.

## Release flow

Automatic, on every push to `main` (workflow *Release*,
`.github/workflows/release.yml`; details in
[RELEASE.md](https://github.com/lucaam/ikea_scraper/blob/main/RELEASE.md)):

1. **gate**: the checks of the pull requests (`ci.yml`).
2. **version**: the next version from the Conventional Commits since the last
   tag (`feat` → minor; `fix`, `perf`, `revert`, `fix(deps)`, `build(deps)` →
   patch; breaking → major, minor while the version is `0.y.z`; the other
   types release nothing). The first release is `1.0.0` when its commits
   contain a breaking change (the rewrite), `0.1.0` otherwise. Without
   releasable commits the workflow stops: there are no `edge` or development
   images.
3. **image**: one build per platform on its native runner (amd64 and arm64),
   without cache, pushed by digest only, then the smoke test of the pulled
   image.
4. **index**: the index of both platforms, untagged as well, attested and
   signed.
5. **chart** (next to the image): packaged with the release version, the
   `.tgz` attested.
6. **publish**, only when everything else succeeded: the image tags, which
   point to the signed index, then the OCI chart (attested and signed), last
   the tag `vX.Y.Z` and the GitHub release with notes grouped by type. Before
   this job nothing is public but untagged digests.

In the repository the versions stay placeholders (`Chart.yaml` `0.0.0`, code
`0.0.0-dev`): the tag is the only source of the version, no bump commits.

## Verifying signatures and provenance

Signatures (cosign 3 or later):

```bash
IDENTITY=https://github.com/lucaam/ikea_scraper/.github/workflows/release.yml@refs/heads/main
ISSUER=https://token.actions.githubusercontent.com

cosign verify ghcr.io/lucaam/ikea_scraper:X.Y.Z \
  --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER"
cosign verify ghcr.io/lucaam/charts/ikea-scraper:X.Y.Z \
  --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER"
```

Provenance attestations (GitHub CLI):

```bash
gh attestation verify oci://ghcr.io/lucaam/ikea_scraper:X.Y.Z \
  --repo lucaam/ikea_scraper \
  --signer-workflow lucaam/ikea_scraper/.github/workflows/release.yml
gh attestation verify oci://ghcr.io/lucaam/charts/ikea-scraper:X.Y.Z \
  --repo lucaam/ikea_scraper
gh release download vX.Y.Z --repo lucaam/ikea_scraper --pattern '*.tgz'
gh attestation verify ikea-scraper-X.Y.Z.tgz --repo lucaam/ikea_scraper
```

BuildKit's SBOM and provenance:

```bash
docker buildx imagetools inspect ghcr.io/lucaam/ikea_scraper:X.Y.Z --format '{{ json .SBOM }}'
docker buildx imagetools inspect ghcr.io/lucaam/ikea_scraper:X.Y.Z --format '{{ json .Provenance }}'
```

With Flux the chart signature is verified by the `OCIRepository`
(`spec.verify`): see `examples/flux/` and [Deploy](deploy.md#flux).

## Workflows

| Workflow | When | What |
|---|---|---|
| `ci.yml` | pull requests; called by `release.yml` | tests, browser tests of the GUI, linters, chart (lint, unit tests, kubeconform, package), docs, image build and smoke test; on pull requests also the release dry run (plan, chart, amd64 and arm64 images, pushed to a throwaway local registry) |
| `pr-title.yml` | pull requests | the title is a Conventional Commits header; the job summary says what merging releases |
| `release.yml` | push to `main`; manual run | version, image, signed index, chart; then one job publishes the image tags, the chart, the tag and the release |
| `docs-deploy.yml` | push to `main` touching the docs | the site on GitHub Pages |

Every workflow uses only `GITHUB_TOKEN`, with minimal permissions per job,
and actions pinned by commit SHA (updated by Renovate).

## Local build

```bash
docker build -t iks:dev --build-arg VERSION=0.0.0-dev .
scripts/smoke_test_image.sh iks:dev 0.0.0-dev   # the checks of CI
```

Without `--build-arg VERSION` the image reports the version `0.0.0-dev`.
