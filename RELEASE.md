# Release guide

Releases are **automatic**: every push to `main` (i.e. every pull request
merged with *squash*) goes through the *Release* workflow
(`.github/workflows/release.yml`), which decides from the Conventional
Commits whether and which version to publish. No bump pull requests, no
version commits, no personal tokens: everything uses `GITHUB_TOKEN`.

## How the version is computed

The tag `vX.Y.Z` is the only record of a release. In the repository the
versions are placeholders (`Chart.yaml`: `0.0.0`; the code: `0.0.0-dev`) and
the workflow injects the real one at build time: into the image with
`--build-arg VERSION=X.Y.Z` (`IKS_VERSION`, read by `src/__init__.py`), into
the chart with `helm package --version X.Y.Z --app-version X.Y.Z`.

The next version comes from the commits after the last `v*` tag reachable
from `main` (`scripts/release/version.py`, tested by
`tests/test_release_version.py`):

| Commit on `main` (= pull request title) | Release |
|---|---|
| `feat: ...` | minor |
| `fix: ...`, `perf: ...`, `revert: ...` / `Revert "..."`, `fix(deps): ...`, `build(deps): ...` | patch |
| `type!: ...` or a `BREAKING CHANGE: ...` footer | major; **minor** while the version is `0.y.z` |
| `chore`, `docs`, `ci`, `test`, `style`, `refactor`, `build` except `build(deps)` (also `chore(deps)`, `ci(deps)`) | none |

The highest level among the commits since the last tag wins. Pull requests
are squash-merged, so the **pull request title** counts: the `commitlint`
check lints it and its job summary says what merging releases. A breaking
change goes in the title (`feat(chart)!: ...`).

**The first release.** The repository had no release tag before the rewrite:
the first plan reads every commit since the first one. The old commits are
not Conventional Commits and release nothing by themselves; the rewrite is
merged as `feat!: ...`, a breaking change, so the first release is **1.0.0**
(without a breaking change it would be 0.1.0). The notes of that release list
the old commits under *Other changes*.

Local preview (needs the tags: `git fetch --tags`):

```bash
python scripts/release/version.py plan                  # next release and notes
python scripts/release/version.py check-title "fix(scanner): ..."
```

## The workflow

```text
gate (ci.yml) ──► version ──┬──► image (amd64, arm64) ──► index ──┬──► publish
                            └──► chart ───────────────────────────┘
```

1. **gate**: `ci.yml` called with `workflow_call`, i.e. the checks of the pull
   requests: tests, GUI browser tests, pre-commit, `check_docs.py`, Helm lint
   + helm-unittest + kubeconform, actionlint and zizmor, the documentation
   build, the image build and smoke test.
2. **version**: computes the version, and once for every job the tags, labels
   and OCI annotations of the image. Without releasable commits the workflow
   ends here: no `edge` or development images, only releases. It also stops
   without publishing anything when the commit is already part of a newer
   release (an old run re-run) or when a release tag outside the history of
   the commit equals or exceeds the next version (see
   [Troubleshooting](#troubleshooting)).
3. **image**: one build per platform, each on its native runner
   (`ubuntu-24.04` for `linux/amd64`, `ubuntu-24.04-arm` for `linux/arm64`, no
   emulation), **from scratch**: no build cache, which other runs (even of a
   pull request) could have written. BuildKit and the SBOM generator are
   pinned by digest; BuildKit's SBOM and provenance (`mode=max`). Pushed to
   GHCR **by digest only**, then the smoke test of the pulled image on its own
   architecture.
4. **index**: the index of both platforms, also pushed by digest only, with a
   GitHub provenance attestation and a cosign keyless signature.
5. **chart** (next to the image): `helm package` with the version, and an
   attestation of the `.tgz`.
6. **publish**, the only job that makes anything public, and only when all
   the others succeeded: the tags `X.Y.Z`, `X.Y`, `X` (from 1.0.0), `latest`
   and `sha-<commit>` on the signed index (the workflow checks that they name
   that very digest); then the chart on
   `oci://ghcr.io/lucaam/charts/ikea-scraper`, attested and signed (after the
   image, so a published chart always has its image); last the tag `vX.Y.Z`
   on the commit and the GitHub release with notes grouped by type, the
   artifacts with their digests and the chart `.tgz` attached.

If something fails before *publish* only untagged digests remain (with their
signatures and attestations): no image tag, no chart, no Git tag. The tag is
created last, so after a failure *Re-run failed jobs* on the same run
publishes that version again, or the next push releases it with its own
commits.

Every job that pushes (*image*, *index*, *publish*) starts with the same
guard: it reads the `v*` tags from the GitHub API and stops if that fails, if
the planned tag exists already or if a higher release tag exists (when
republishing: only if it would move `latest`); `tests/test_release_workflow.py`
runs that guard and keeps it equal in the three jobs. *Re-run failed jobs*
reuses the plan of the first attempt: an old run re-run after an equal or
newer release publishes nothing and never moves `latest` back. *Re-run all
jobs* recomputes the plan, which then stops in *version*.

Releases never run in parallel (`concurrency: release`, never cancelling the
one in progress). Events created with `GITHUB_TOKEN` start no other workflow:
that is why image, chart and release are in the same run. Each job has only
the permissions it needs.

How to verify signatures and attestations: [docs/ghcr.md](docs/ghcr.md).

## Manual runs

*Actions → Release → Run workflow*, always on `main`:

- `bump`: minimum level (`patch`, `minor`, `major`), also without releasable
  commits; `major` on `0.y.z` releases `1.0.0`.
- `tag`: publish the image and chart of an existing tag again (e.g. `v1.0.0`),
  without a new tag or release; `latest`, `X.Y` and `X` move only if it is
  the highest release of `main`. The gate is skipped (that commit passed it),
  so the tag must be in the history of `main`.

```bash
gh workflow run release.yml --ref main -f bump=patch
gh workflow run release.yml --ref main -f tag=v1.0.0
```

A republished image and chart are rebuilt from the tag's commit: they get new
digests (signed and attested again), and the `X.Y.Z` tags move to them.

## Dependencies (Renovate)

- `requirements.txt` (minor and patch updates) and the base image of the
  `Dockerfile` (pinned by digest): one pull request a week, on Monday between
  0 and 5, `fix(deps): update runtime dependencies`. Merging it releases a
  patch with the new image, so dependencies make at most one release a week.
- Major updates (a library to a new major, a new Python): one pull request
  each, to try on its own; merging it releases a patch.
- Development and CI tools: `chore(deps)` / `ci(deps)`, no release, grouped
  in weekly pull requests. BuildKit and the SBOM generator of the builds are
  among them (pinned by digest in the `env` of `ci.yml` and `release.yml`,
  with the same value). The actions of the publishing jobs are tried before
  the merge by the *Release dry run* of `ci.yml`.

### Several merges in one release

Every releasable merge to `main` starts a release. To ship several pull
requests in one version, add `[skip ci]` to the description of the squash
commit (the field under the title) of all but the last one: GitHub starts no
workflow for those pushes, and the release of the last merge contains every
commit since the last tag.

```bash
gh pr merge <number> --squash --body "[skip ci]"   # all but the last one
gh pr merge <number> --squash                      # the last one: the release starts
```

## One-time GitHub settings

1. *Settings → General → Pull Requests*: allow only **squash merging**, with
   *Pull request title* as the default commit message; enable *Allow
   auto-merge* (Renovate).
2. *Settings → Rules → Rulesets → main*: require the checks `build`, `Python
   linters`, `Helm chart lint`, `GitHub Actions linter (actionlint)`, `Build
   Docker image (test)`, `Determine changed areas`, `GUI browser tests`,
   `Docs build (mkdocs --strict)`, `Release dry run` and `commitlint`; allow
   only the `squash` merge method. `Release dry run` sums up the release
   rehearsal (plan, chart, both images) and passes when it is skipped (pull
   requests that touch neither the image nor the release), so it never stays
   pending; do not require the per-platform `Release dry run (...)` checks. The
   skipped jobs of the areas a pull request does not touch count as passed.
3. *Packages* (after the first release): make the packages `ikea_scraper` and
   `charts/ikea-scraper` public (*Package settings → Change visibility*); both
   must list this repository in *Manage Actions access* with the *Write* role
   (automatic for packages created by the workflow). The image package
   `ikea_scraper` already exists from the old workflow: check that this
   repository has *Write* access to it, or the first release fails in *image*.
4. *Settings → Pages*: source *GitHub Actions* (the documentation site).
5. *Settings → Rules → Rulesets → New tag ruleset* (recommended): name
   `release tags`, active, target `v*`, rules *Restrict updates*, *Restrict
   deletions* and *Block force pushes*. Nobody can then move or delete the tag
   of a release, which the publishing guard relies on.
6. Optional: *Settings → General → Releases → Enable release immutability*
   (compatible with the workflow, which uploads the `.tgz` to a draft before
   publishing it).

## Troubleshooting

- *No release after the merge*: the pull request title was not releasable
  (`chore`, `docs`, ...: see the summary of the *Version* job) or the gate
  failed. To force one: a manual run with `bump`.
- *Image, Image index or Chart failed*: nothing was published, there are only
  untagged digests. *Re-run failed jobs* retries with the same version;
  otherwise the next push computes it again.
- *Publish failed halfway*: the image tags (and maybe the chart) can be
  public already, the Git tag not. *Re-run failed jobs* runs *publish* again
  from the start: every step can be repeated.
- *`vX.Y.Z exists already (released by another run)`*, *`vA.B.C is a higher
  release than vX.Y.Z`* or *`... is already in the release vA.B.C, tagged on a
  later commit`*: an old run was re-run after a release that contains its
  commits. Nothing to do or delete.
- *`... already exists as a tag outside the history of ...`* or *`... is
  higher than ... but outside the history of ...`*: a `v*` tag equal to or
  higher than the next version is not in the history of the commit. On a
  branch behind `main`, rebase it. On `main`, the tag was created outside the
  workflow: check it (`git branch -r --contains vX.Y.Z`); if it has no
  published release, delete it and run the workflow again. **Never delete the
  tag of a published release.**
- *`cannot read the tags of ...`*: the GitHub API did not answer and the guard
  stopped the job, to be safe. *Re-run failed jobs* later.
- *`denied: permission_denied` when pushing the image*: see point 3 of the
  settings.
