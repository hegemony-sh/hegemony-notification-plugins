<!--
SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Contributing

This repository holds the notification SDK and plugin wheels of
[Hegemony](https://github.com/hegemony-sh/hegemony). The
[README](README.md) says what is in it and how to write a notification plugin.
Keep contributions small, tested, and tied to a concrete issue.

## Code of Conduct and security

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

Report vulnerabilities privately through the process in
[SECURITY.md](SECURITY.md). Do **not** open public issues for vulnerabilities,
leaked secrets, exploit details, or suspected compromise.

## Licensing and DCO

The [Code of Conduct](CODE_OF_CONDUCT.md) is adapted third-party documentation
under CC-BY-4.0; preserve its attribution and license when editing it. The
source-code licensing and contribution rules below continue to apply to code.

This repository is part of the Hegemony project. Its source is licensed under
`AGPL-3.0-or-later`. See [LICENSE](LICENSE) and [LICENSING.md](LICENSING.md).
Your contribution is licensed under the same terms, and
contributing it transfers no copyright to the project. There is no Contributor
License Agreement.

The project's own files name Rexonix s.r.o. as the copyright holder, and those
with an SPDX header also name Jakub Trávník as the author (see
[LICENSING.md](LICENSING.md)). If you do not write on behalf of Rexonix s.r.o.,
you keep the copyright in your contribution and may add your own
`SPDX-FileCopyrightText` line to the header of a file you change, as REUSE
recommends.

Every commit must be signed off under the
[Developer Certificate of Origin](https://developercertificate.org/) (DCO),
version 1.1. A `Signed-off-by:` line certifies that you wrote the change, or
otherwise have the right to submit it under the project licence. Sign off with
`git commit -s`. The DCO GitHub App checks every commit in a pull request: the
sign-off's name and email must match the commit's author. Merge
commits and commits by GitHub bot accounts are skipped. To add a missing
sign-off to every commit on your branch, run
`git rebase --signoff origin/main` and force-push the branch.

A commit written by an AI coding agent is signed off by the person who directs
the agent and submits the work, as its author; the agent is credited in a
`Co-authored-by:` trailer and never signs off in its own name. See the
platform's
[CONTRIBUTING.md](https://github.com/hegemony-sh/hegemony/blob/main/CONTRIBUTING.md#licensing-and-dco).

Licensing questions: [contact@hegemony.sh](mailto:contact@hegemony.sh).

## Setting up and checking a change

Install the workspace and the git hooks with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --all-packages
uv run pre-commit install --install-hooks
```

Before you open a pull request, run what CI runs. `task ci` runs the same list
when [Task](https://taskfile.dev/) is installed:

```bash
uv run ruff check packages plugins tests scripts fuzz
uv run ruff format --check packages plugins tests scripts fuzz
uv run reuse lint
uv run ty check
uv run pytest -m "not integration"
uv run python scripts/build_wheels.py
uv run python scripts/smoke_install_wheels.py
```

`uv run pre-commit run --all-files` runs every hook, which adds the typo check,
the workflow scan (zizmor), the secret scan (gitleaks) and commitlint. CI runs
the last three on every pull request as well.

Every first-party code file carries an SPDX header: a copyright line and the
licence identifier `AGPL-3.0-or-later`. `reuse lint` fails without one. Copy the header
of a neighbouring file. A file that cannot hold a comment is annotated in
`REUSE.toml`.

A first-party file with an SPDX header names Rexonix s.r.o. as the copyright
holder and Jakub Trávník as the author, in the file's own comment syntax:

<!-- REUSE-IgnoreStart -->

```python
# SPDX-FileCopyrightText: 2025-2026 Rexonix s.r.o.
# SPDX-FileContributor: Jakub Trávník <jakub.travnik@gmail.com>
#
# SPDX-License-Identifier: AGPL-3.0-or-later
```

<!-- REUSE-IgnoreEnd -->

## Integration tests

The integration tests in `tests/integration/` send notifications through the
real transports to real services and read each one back from the service's
own API, so a transport that drops the title, mangles a non-ASCII body or
retries a delivered message fails. A plain `uv run pytest` skips them. To run
them you need Docker: `scripts/run_integration.py` starts the target's servers
on loopback ports, runs its tests and removes the containers again.

```bash
uv run python scripts/run_integration.py email --image axllent/mailpit:v1.35.0
uv run python scripts/run_integration.py webhook
uv run python scripts/install_shoutrrr.py   # once; needs Go
uv run python scripts/run_integration.py shoutrrr
uv run python scripts/run_integration.py ntfy --image binwiederhier/ntfy:v2.38.4
uv run python scripts/run_integration.py gotify --image gotify/server:3.2.0
uv run python scripts/run_integration.py mattermost --image mattermost/mattermost-preview:12.2.0
```

`task test:integration:<target>` runs the same (`IMAGE=` picks the version);
the shoutrrr-based tasks build the binary first. Extra arguments after `--`
go to pytest, for example `-- -k starttls`.

| Target | What runs | Service |
|---|---|---|
| `email` | the `email` transport over plain SMTP, STARTTLS with SMTP AUTH, and implicit TLS with SMTP AUTH; the plain-text and escaped HTML parts; a wrong password, a refused clear-text send, an untrusted certificate, and a private CA from the transport's CA setting | three [Mailpit](https://mailpit.axllent.org/) servers, read back through Mailpit's API |
| `webhook` | the `outgoing_webhook` transport (methods, headers, bearer/basic/custom-header auth, HMAC signing, payload templates, retries on 5xx, timeouts and 429 (after its `Retry-After`), no retry on other 4xx, redirects not followed, TLS with a custom CA) and the Teams and Webex presets | a recording HTTP(S) receiver the tests run ([`receiver.py`](tests/integration/receiver.py)) |
| `shoutrrr` | the `shoutrrr` transport through the real binary's `generic` service, and every Shoutrrr preset's URL through `shoutrrr verify` | the same receiver |
| `ntfy`, `gotify`, `mattermost` | the `shoutrrr` transport through the binary's `ntfy://`, `gotify://` and `mattermost://` services: title, body, priority, tags, a refused credential | the server in Docker, read back through its API |

Every run makes a throwaway CA and a certificate for `localhost` signed by it.
The email tests run with `SSL_CERT_FILE` pointing at the run's CA, as a
deployment that adds a private mail server's CA to the default trust store
would; the tests of the transport's own CA setting (`smtp_ca_bundle_ref`)
trust public roots only. The shoutrrr-based targets need
the `shoutrrr` CLI the worker image ships: `scripts/install_shoutrrr.py` builds
the same pinned release with `go install` into `.bin/`, which the runner puts
first on `PATH`; keep its version equal to the worker's.

Every target runs the same shared suite,
[`tests/integration/contract.py`](tests/integration/contract.py). Its
`PluginHost` loads the installed plugins from their entry points, rewrites a
preset onto its base transport and sends with services that behave like the
worker's (secret references, message templates), as the platform does. The
suite sends a title and body, one with characters that break naive escaping,
two messages that must arrive once each, a refused credential, and a missing
secret, and compares what the service shows with what the target declares it
should show. A new transport or self-hosted service subclasses
`NotificationTargetContract` in its own integration module and adds tests
only for what is unique to it. Cloud-only services (Slack, Teams, Discord,
Telegram, Webex, Pushover) are not called: their presets are checked against
the receiver or with `shoutrrr verify`.

The [Integration workflow](.github/workflows/integration.yml) runs every
supported server version on each push to `main` and nightly, and each
server's `latest` image nightly; when you change which versions are
supported, change its matrix. None of the jobs needs a secret, so a pull
request, a fork's included, runs the targets it can affect: the transport or
preset it changes, or all of them when it changes shared code such as the SDK
or the contract. [`scripts/integration_scope.py`](scripts/integration_scope.py)
holds the path lists (`task test:integration:scope` shows what your branch
would run); add a new target there when you add its integration job.

## Pull requests and commit messages

Open pull requests against `main`. Commit messages follow
[Conventional Commits](https://www.conventionalcommits.org/), and commitlint
(`commitlint.config.mjs`) checks every commit of a pull request. The scope is
optional: lower-case letters, digits and single dashes, at most 20 characters,
for example `fix(core-transports): ...` or `docs: ...`.

Commits decide releases: at the next release, a `fix`, `perf` or `feat`
commit, or a revert, publishes a new version of each package whose directory
it touches, and the other types publish nothing. So choose the type for what
the change does to the published wheels; the table under
[Releasing](#releasing) lists the rules. A revert counts only when its message
carries the `This reverts commit <sha>.` line that `git revert` writes; a bare
`revert:` header releases nothing. A change to a plugin's behaviour
is `fix` or `feat`. Documentation, CI and test changes are `docs`, `ci` and
`test`, and release nothing.

Notification transports handle SMTP, webhook and Shoutrrr URLs. Tests and
documentation use example hosts (`example.com`, `example.org`, or a subdomain
of them) and synthetic credentials, never a real address, hostname, token or
webhook URL, even one that no longer works.

## Releasing

A maintainer starts a release with `task release:run` (the `Release` workflow
on `main`); merges collect on `main` until then. `task release:scope` shows
beforehand what a release would bump.

The workflow first lists the packages to release (`scripts/release_scope.py`):
those with a releasable commit (see the table below) that touches the
package's directory since the last tag, plus every plugin when the SDK is one
of them, because each plugin pins the SDK's exact version. No plugin depends on
another plugin: the presets name the core transports' `shoutrrr` and
`outgoing_webhook` transports by type, which the platform resolves at send
time, so a core transports release does not release the presets. The paths
decide, not the scope: a commit that changes only files outside the package
directories, such as a `fix(ci)` touching only workflows, releases nothing.
When no package qualifies the run stops there. Otherwise it calls the shared
[`plugin-release.yml`](https://github.com/hegemony-sh/hegemony-github-workflows)
workflow, which runs [semantic-release](https://semantic-release.gitbook.io/):
it reads the Conventional Commits since the last tag, derives the next
version from them, sets it on the packages to release and moves every plugin's
SDK pin to the SDK's version (`scripts/set_version.py --since`), refreshes
`uv.lock`, prepends each released package's own `CHANGELOG.md`
(`scripts/package_changelog.py`) and the repository's, builds a wheel and an
sdist of every package and smoke-installs the wheels together, keeps only the
released packages' wheels and sdists (`scripts/prune_dist.py`), commits
`chore(release): X.Y.Z [skip ci]`, tags `vX.Y.Z` and publishes those files and
`SHA256SUMS` as the GitHub Release. The release notes end with a table of
every package and its version at the tag, marking the ones the release
publishes (`scripts/release_scope.py --notes`): the tag names a snapshot of the
repository, and each package's version is the tag that last published it. A
package left out keeps its version, so versions can skip numbers (a plugin can
go from 0.3.5 to 0.5.0); the tag names the release, which the Hegemony
platform pins. Once the Release is published, the `pypi` job of `release.yml`
uploads the same wheels and sdists to PyPI with trusted publishing and PEP 740
attestations; it runs in the `pypi` environment, so a required reviewer
approves it. Do not bump versions or push `v*` tags by hand.

| Commits since the last tag (touching a package) | Release |
|---|---|
| `fix`, `perf`, a revert with its `This reverts commit <sha>.` line | patch |
| `feat` | minor |
| breaking change (any type with `!`, such as `feat!:` or `refactor!:`, or a `BREAKING CHANGE:` footer) | **minor, while the major is 0** |
| `chore`, `docs`, `ci`, `test`, `refactor`, `build`, `style` | none |

The 0.x rule is the `"breaking": true` entry in `.releaserc.json`'s
`releaseRules`; once the packages reach 1.0, change its `release` to
`major`. Deleting it is not enough: the analyzer applies every matching
rule and keeps the largest, so a breaking `feat` would still release a minor
through the `feat` rule. The list has no `"release": false` rules, because a
matching one overrides all the others: a breaking `refactor!:` would release
nothing.

Releases are immutable. The pipeline refuses to run when a GitHub Release for
the next tag already exists and never replaces published assets: fix forward
with a new commit, which becomes the next release. The shared workflow creates
a build-provenance attestation for the wheels, sdists and `SHA256SUMS` only
while the repository is public, because GitHub attestations need a public
repository (or an Enterprise plan), so a release cut while the repository was
private ships checksums only.

If the `pypi` job fails after the GitHub Release is published, re-run that
job: it uploads with `skip-existing`, so files already on PyPI are left as
they are. It downloads the files from the published GitHub Release and checks
them against `SHA256SUMS` and their attestations, so a re-run works for as
long as GitHub re-runs the run (30 days); after that, upload by hand as
described below. PyPI never accepts a file name twice, even after a delete.

One failure a re-run cannot repair: semantic-release pushes the release
commit and the `vX.Y.Z` tag before it publishes the GitHub Release, so if
publication fails after that push the tag exists without a Release, and the
next run reads the tag as the last release. Publish that tag's assets by hand
from a checkout of the tag, as the shared workflow's
[README](https://github.com/hegemony-sh/hegemony-github-workflows#recovering-a-tag-without-a-release)
describes (`gh release create vX.Y.Z --verify-tag ... dist/*.whl
dist/*.tar.gz dist/SHA256SUMS` after rebuilding the wheels and sdists at that
tag and keeping only that release's packages with
`uv run python scripts/prune_dist.py X.Y.Z`, with `SHA256SUMS` covering
`*.whl *.tar.gz`). The `pypi` job does not
run for such a tag.

When the `pypi` job cannot do the upload, a maintainer uploads that Release's
files to PyPI by hand. This covers a tag recovered by hand (the job does not
run for it), a Release cut while the repository was private (it has no
attestations, and the job refuses files without one), and a failed `pypi` job
whose run is older than 30 days (GitHub no longer re-runs it):

```bash
(
  set -euo pipefail
  mkdir pypi-upload
  cd pypi-upload
  gh release download vX.Y.Z --repo hegemony-sh/hegemony-notification-plugins \
    --pattern '*.whl' --pattern '*.tar.gz' --pattern SHA256SUMS
  sha256sum --check --strict SHA256SUMS
  shopt -s nullglob
  files=(*.whl *.tar.gz)
  for file in "${files[@]}"; do
    awk -v f="$file" '$2 == f {found = 1} END {exit !found}' SHA256SUMS || { echo "${file} is not in SHA256SUMS" >&2; exit 1; }
  done
  TWINE_USERNAME=__token__ uvx twine upload --skip-existing "${files[@]}"
)
```

The subshell stops at the first failed step, so nothing is uploaded unless
every file downloaded, matched `SHA256SUMS` and is listed there.

Check the files with `gh attestation verify` first when the Release has
attestations. A PyPI token scoped to one project can upload only that
project, and the command above uploads every project in the Release. So
either create a short-lived account-wide token, paste it when twine asks for
the password and delete it right after, or keep project tokens and run the
upload once per project with only that project's files. A hand upload
carries no PEP 740 attestations.

After the upload, the release workflow's `pypi-verify` job checks what PyPI
serves, with `pypi-verify.yml` from hegemony-github-workflows: every wheel and
sdist in the Release's `SHA256SUMS` must be on PyPI under its project and
version with the same sha256, or the job fails. A file without PEP 740
provenance is a warning. After a hand upload, run the same check from a
checkout of
[hegemony-github-workflows](https://github.com/hegemony-sh/hegemony-github-workflows):

```bash
gh release download vX.Y.Z --repo hegemony-sh/hegemony-notification-plugins \
  --pattern SHA256SUMS --dir /tmp/vX.Y.Z
python3 pypi-check/verify_pypi_release.py /tmp/vX.Y.Z/SHA256SUMS
```

The shared workflow is pinned by commit in `.github/workflows/release.yml`;
a change merged to it reaches this repository through a pull request that
bumps that SHA.

### Maintenance branches

Fixes are released from `main`. A maintenance branch, named `X.Y.x` (`0.4.x`
for the 0.4 releases), is created only when it is needed: a Hegemony
long-term-support line needs a security fix, and it cannot move to the newest
release of this repository. The platform's
[security policy](https://github.com/hegemony-sh/hegemony/blob/main/SECURITY.md#supported-versions)
says which lines are supported.

A maintenance branch takes the security fix, what the fix needs to work, and
repairs that keep the branch buildable. It releases patch versions only:
semantic-release refuses a `feat` or a breaking change there, because the
version would leave the `X.Y` range.

1. Check that `main` has already released a newer minor version. Until it has,
   semantic-release refuses to release from the branch, and the fix belongs on
   `main`.
2. Create the branch from the last tag of that minor version (`v0.4.0` here):

   ```bash
   git fetch origin --tags
   git push origin 'refs/tags/v0.4.0^{commit}:refs/heads/0.4.x'
   ```

3. A repository admin protects the branch with the same rules and required
   checks as `main`, keeps the release GitHub App as a bypass actor, and
   allows the branch in the `pypi` environment. Rules for the pattern `*.*.x`
   cover every later branch too.
4. Open a pull request into the branch with the fix, cherry-picked with
   `git cherry-pick -x`. When the tag is older than this section, first
   cherry-pick the commit that added it: the workflows and `.releaserc.json`
   run as they are on the branch.
5. Start the release on the branch:

   ```bash
   gh workflow run release.yml --ref 0.4.x
   ```

6. Check that the newest release still has GitHub's "Latest" mark, and set it
   back if it moved: `gh release edit <newest tag> --latest`.
7. Move the plugin pin on the platform's `N.x` branch to the new tag.

## Fuzzing

Atheris targets in `fuzz/` feed attacker-shaped input to the code that handles it:
`webhook_url_fuzzer` checks webhook URL validation and redaction, and that httpx,
which parses an accepted URL again to send it, finds an http or https scheme and no
userinfo whenever it can parse the URL; `webhook_send_fuzzer` runs the outgoing webhook
transport and its Webex/Teams presets end to end with untrusted titles, bodies,
templated URLs and endpoint responses (authorization, payload escaping, signatures,
retries, redacted diagnostics); `email_message_fuzzer` checks that untrusted subjects
and bodies cannot inject email headers and round-trip through SMTP flattening.
Each target combines malformed raw inputs with generated valid cases and
checks semantic properties. Targets use only synthetic data and perform no
network requests, secret lookups or notification delivery.

```bash
uv sync --frozen --all-packages --group fuzz
uv run --frozen --group fuzz python fuzz/run_campaign.py --seconds 60
```

On Python 3.14 the `fuzz` group installs Atheris 3.1.0, which publishes wheels
for Linux x86-64 only and no source archive. Below 3.14 it installs Atheris
3.0.0, which builds from source where no wheel fits (that needs Clang with
libFuzzer).

On macOS, or on Linux on another processor, fuzz with Python 3.13 instead, with
Clang and libFuzzer installed (Apple's Clang does not include libFuzzer).
Atheris does not support Windows.

```bash
export UV_PYTHON=3.13
uv sync --frozen --all-packages --group fuzz
uv run --frozen --group fuzz python fuzz/run_campaign.py --seconds 60
```

`--seconds 0` replays all corpus inputs, reports each failing filename and
fails after completing replay. CI replays the deterministic seed corpus on
every change. A PR that changes `fuzz/`, `.clusterfuzzlite/`, `.dockerignore` or the workflow
also runs ClusterFuzzLite, for one minute shared by all targets.
`fuzz/seed_corpus.py` generates readable UTF-8 seeds, including boundary cases.
When fixing a discovered bug, add both a seed and a unit regression.

The default-branch nightly workflow spends ten minutes per target, minimizes
the accumulated corpus and caches successful results. PR builds restore it
read-only and add it to their seed archives. No extra credentials or storage
repository are needed. Cache eviction is safe: seed recipes remain in git.
The schedule becomes active after merge.

Nightly `fuzz-results` artifacts contain crash reproducers and Python branch
coverage reports. Local reports are in `build/fuzz-coverage/html/index.html`.
They cover the target modules, including functions outside the fuzzed entry
points; use missing branches to guide target improvements, not as a whole
project coverage claim. Replay a crash with
`uv run --group fuzz python fuzz/<target>_fuzzer.py <crash-file>`.
Bump the workflow corpus cache prefix if changing the input encoding.

To verify the packaged targets used by ClusterFuzzLite:

```bash
docker build -t cflite -f .clusterfuzzlite/Dockerfile .
docker run --rm -e SANITIZER=address -e FUZZING_LANGUAGE=python \
  -v "$PWD/build/fuzz:/out" cflite compile
```
