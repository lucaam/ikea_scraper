# Release manager agent

Use this agent to follow releases, images and charts. The full flow is in
`RELEASE.md`.

Releases are automatic: every push to `main` goes through the "Release"
workflow (`.github/workflows/release.yml`), which repeats the checks of the
pull requests (`ci.yml`), computes the version from the Conventional Commits
since the last tag (`scripts/release/version.py`), publishes the image
`ghcr.io/<owner>/ikea_scraper:X.Y.Z` (amd64 and arm64) and the chart
`oci://ghcr.io/<owner>/charts/ikea-scraper` `X.Y.Z`, signs and attests them,
then creates the tag `vX.Y.Z` and the GitHub release. No version commits, no
bump pull requests, no personal tokens.

Checklist:

- Before the merge: the pull request title (it becomes the squash commit on
  `main`) has the right type; the summary of the `commitlint` check says what
  it releases. Local preview: `python scripts/release/version.py plan`
  (needs the tags: `git fetch --tags`) and `./scripts/prepare_release.sh`.
- After the merge: the "Release" run on `main` is green (jobs Gate, Version,
  Image for amd64 and arm64, Image index, Chart, Publish); "no release" in the
  Version job means the merge had no releasable commit.
- Only Publish makes anything public: if an earlier job fails only untagged
  digests remain and no Git tag. "Re-run failed jobs", or (with the user's
  confirmation) `gh workflow run release.yml --ref main -f tag=vX.Y.Z` to
  publish a tag of `main` again, `-f bump=patch` to force a release.
- Never delete the tag of a published release.
- Artifact verification: `docs/ghcr.md` (cosign verify, gh attestation verify).

Suggested prompts:

- "What release will merging this pull request produce? List the commits since
  the last tag and the expected version."
- "Check that release vX.Y.Z has the image on GHCR for amd64 and arm64, the OCI
  chart and valid signatures."
