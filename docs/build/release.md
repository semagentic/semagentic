# Release Semagentic

To update the version, change **only `__version__`** in
[`semagentic/__init__.py`](../../semagentic/__init__.py). Merge the change,
test the merged commit, then tag that same commit. For example, version
`0.1.0` uses the Git tag `v0.1.0`.

**Pushing the tag publishes the release.** GitHub Actions builds the Python
wheel for PyPI, the Docker images for GitHub Container Registry (GHCR) and
the standalone chat server ZIP for GitHub Releases. Release candidates
are public too.

| Where you are | Start here |
| --- | --- |
| Setting up publishing for the first time | [1. Prepare GitHub](#1-prepare-github) |
| Preparing a new version, including a candidate | [3. Prepare the version](#3-prepare-the-version) |
| `main` already contains the intended, unpublished version | [4. Build and test the merged commit](#4-build-and-test-the-merged-commit) |
| A published candidate passed testing | [9. Publish the stable release](#9-publish-the-stable-release) |

Run the commands in Bash from the checkout root, using WSL 2 on Windows.
Keep the same shell through tagging so `version` and `bundle` stay set.

## Contents

- [Set up releases once](#set-up-releases-once)
  - [1. Prepare GitHub](#1-prepare-github)
  - [2. Add the PyPI trusted publisher](#2-add-the-pypi-trusted-publisher)
- [Release a version](#release-a-version)
  - [3. Prepare the version](#3-prepare-the-version)
  - [4. Build and test the merged commit](#4-build-and-test-the-merged-commit)
  - [5. Push the tag](#5-push-the-tag)
  - [6. Watch the workflow](#6-watch-the-workflow)
  - [7. Make the image packages public](#7-make-the-image-packages-public)
  - [8. Check the public install](#8-check-the-public-install)
  - [9. Publish the stable release](#9-publish-the-stable-release)
  - [10. Finish the release notes](#10-finish-the-release-notes)
- [Which semagentic command am I running?](#which-semagentic-command-am-i-running)
- [Clean up after testing](#clean-up-after-testing)

## Set up releases once

### 1. Prepare GitHub

Check that [Actions > Release](https://github.com/semagentic/semagentic/actions/workflows/release.yml)
is enabled. The [workflow](../../.github/workflows/release.yml) uses GitHub's
built-in token to publish the images and attach the ZIP.

Check that readers can open the repository's documentation and download
release assets while signed out. A private repository keeps those files
private even when its container images are public. Before
[changing repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility),
review the Git history and Actions logs for secrets and private data.

PyPI uses the text-only [project description](pypi.md) selected by
[`pyproject.toml`](../../pyproject.toml). Keep the installation and first
chat instructions in sync with [README.md](../../README.md). Keep images
and repository-relative links in the GitHub README. PyPI
[cannot serve files from the checkout](https://packaging.python.org/en/latest/guides/making-a-pypi-friendly-readme/#adding-images).

### 2. Add the PyPI trusted publisher

Before the first upload, sign in to PyPI and open
[Account settings > Publishing](https://pypi.org/manage/account/publishing/).
Under **Add a new pending publisher**, choose **GitHub**.

| Field | Value |
| --- | --- |
| PyPI project name | `semagentic` |
| GitHub owner | `semagentic` |
| Repository | `semagentic` |
| Workflow filename | `release.yml` |
| Environment | Leave blank |

Select **Add**. The workflow uses [Trusted Publishing](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).
The first upload creates the project and converts the pending publisher
to a regular one. You don't need a PyPI API token for subsequent releases.

## Release a version

### 3. Prepare the version

Check [PyPI history](https://pypi.org/project/semagentic/#history) and
[GitHub tags](https://github.com/semagentic/semagentic/tags). Choose an
unused version. Here are examples of the version and tag formats.

| Release | `__version__` | Git tag |
| --- | --- | --- |
| Candidate | `0.1.0rc2` | `v0.1.0rc2` |
| Stable | `0.1.0` | `v0.1.0` |
| Patch | `0.1.1` | `v0.1.1` |

Start with a clean checkout. Update `main` and check the current version.

```bash
git status --short
git switch main
git pull --ff-only
python3 -c 'import semagentic; print(semagentic.__version__)'
```

If the printed version already matches your target, go to
[step 4](#4-build-and-test-the-merged-commit). Otherwise, substitute your
chosen version below, without the leading `v`, and create a branch.

```bash
version=0.1.0
git switch -c "release/$version"
```

In [`semagentic/__init__.py`](../../semagentic/__init__.py), set
`__version__` to the same value. Leave `CHAT_PROTOCOL_VERSION` as shown.

```python
__version__ = "0.1.0"
CHAT_PROTOCOL_VERSION = __version__
```

[Setuptools](../../pyproject.toml) and the [documentation builder](../site/build.py)
read `__version__` directly. Workflow and project writers also stamp this
full version into their YAML. The relay and chat server use
`CHAT_PROTOCOL_VERSION`. The [ZIP builder](../../sh/build/chat_server.py)
embeds it in the standalone server, which supplies it to the browser.
When the major number changes, update both version fields in each bundled
playbook and test the imports on the new release. Include those playbooks
in the release change. Otherwise they can keep their original headers.

Review the version change, commit it and push the branch.

```bash
git add semagentic/__init__.py
git diff --cached
git commit -m "Prepare Semagentic $version"
git push --no-follow-tags -u origin "release/$version"
```

Open a pull request and merge it into `main`. Include any changes to the
[PyPI description](pypi.md) before building. Merging the version change
triggers the separate [documentation workflow](../../.github/workflows/docs.yml).
Package publication waits for the tag in step 5.

### 4. Build and test the merged commit

#### Confirm the version on main

Read the version from the merged code and check the proposed tag.

```bash
git switch main
git pull --ff-only
git status --short
version=$(python3 -c 'import semagentic; print(semagentic.__version__)')
echo "Testing Semagentic $version for tag v$version"
```

Check that `git status --short` printed nothing and the version is the one
you intend to publish. The [bundle builder](../../sh/build/build.sh) exports
`HEAD` and ignores uncommitted changes.

#### Run the tests

Follow the [test setup](../../README.md#running-tests), including Chromium
and the development Docker images. Run the Python and JavaScript suites
with the project's virtual environment and Node.js.

```bash
.venv/bin/python -m pytest -rs
node --test tests/*.js
```

Resolve failures and review skipped tests before continuing.

#### Build a local test bundle

Check [Docker and uv](build.md#before-you-start) on the build and test
machines. The commands below use the local Docker platform and create a
fresh output folder for each build.

```bash
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
echo "$platform"
output=$(mktemp -d "$HOME/semagentic-test-$version.XXXXXX")
```

**Choose one build.** To test locally, build for the platform printed
above. To test on another machine, set `platform` to that machine's
Docker platform (`linux/arm64` or `linux/amd64`) first.

```bash
bash sh/build/build.sh "$platform" --out-dir "$output" && bundle="$output"
```

For both platforms, build once. Select the subfolder matching the local
Docker platform, either `linux-arm64` or `linux-amd64`.

```bash
bash sh/build/build.sh --all-platforms --out-dir "$output" &&
bundle="$output/${platform/\//-}"
```

Both subfolders contain the same wheel and `commit.txt`. Each has its own
`images.tar`. The [build script](../../sh/build/build.sh) builds the runtime
and proxy images first, then writes their local tags into the wheel's
`semagentic/images.json`.

#### Install and check the bundle

Keep bundles on your own machines. To let others test, publish a candidate
so they can also get the [Debian source](../../NOTICE.md#source-of-the-debian-packages).
For another test machine, [copy the whole bundle](build.md#2-install-it-on-the-test-machine)
and set `bundle` to its path there.

Run `uv tool list`. If it lists Semagentic, remove the previous tool with
`uv tool uninstall semagentic` before installing the bundle. The installer
checks the platform, loads the two images and installs the wheel.

**Use a fresh folder for each test. Running `init` on an existing project
clears its contents.** The examples create a new folder under your home
directory so Docker Desktop can share it on macOS.

```bash
bash "$bundle/setup.sh"
cli="$(uv tool dir --bin)/semagentic"
project=$(mktemp -d "$HOME/semagentic-local.XXXXXX")
"$cli" init "$project" && "$cli" serve "$project"
```

Open the full URL printed by `serve` and check the installed version.

1. Under [System > Settings](../user/users.md#system-settings), confirm
   **Semagentic version** matches `$version`.
2. [Create a task and start a chat](../user/users.md#start-your-first-chat).
   Check that the model replies. In the Chat viewer, click the sliders icon
   to open [Chat settings](../user/users.md#using-the-chat-viewer). Confirm
   **About** shows the same server version.
3. Stop with Ctrl-C. Run `"$cli" serve "$project"` again and check that
   the task is still there.
4. Stop the server and run `uv tool uninstall semagentic`. Keep the tested
   bundle for step 5.

### 5. Push the tag

On the build machine, use the `bundle` from step 4. If you opened another
shell, set `bundle` to the folder containing the tested wheel and
`commit.txt`, and set `version` to the tested version without `v`.
Check the commit and version before tagging.

```bash
commit=$(cat "$bundle/commit.txt")
git log -1 --oneline "$commit"
git show "$commit:semagentic/__init__.py" | grep '^__version__ = '
echo "v$version"
```

For `__version__ = "0.1.0"`, the tag must be `v0.1.0`. Check the wheel and
confirm the tested commit is on `origin/main`, then create the tag locally.
**Stop if any command fails**, including if the tag already exists.

```bash
test -f "$bundle/semagentic-$version-py3-none-any.whl" &&
git fetch origin main &&
git merge-base --is-ancestor "$commit" origin/main &&
git tag -a "v$version" "$commit" -m "Semagentic $version"
```

**The next command starts publication.** Push only the tag you just created.

```bash
git push --no-follow-tags origin "refs/tags/v$version"
```

### 6. Watch the workflow

Open [Actions > Release](https://github.com/semagentic/semagentic/actions/workflows/release.yml)
and select the run for your tag. Wait for both jobs to pass.

1. **`release`** checks the tag against `semagentic.__version__`, builds and checks
   the [website ZIP](build.md#build-the-website-chat-server), then runs
   `bash sh/build/build.sh --release "$VERSION" --out-dir dist`.
   GitHub rebuilds both `linux/amd64` and `linux/arm64` even if you tested
   only one locally. It pushes the images to GHCR, pins the runtime and
   proxy by digest in the wheel, checks the installed CLI and uploads
   only the wheel to PyPI. Your local bundle stays on your machine.
2. **`website-chat`** attaches `semagentic-chat-server-<version>.zip` to the
   GitHub Release. If it creates the release, it marks any tag outside
   the `vMAJOR.MINOR.PATCH` format as a pre-release.

If the run fails, read the failing step's log.

- If only `website-chat` failed, [re-run the failed job](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs#re-running-failed-jobs).
  The wheel is already on PyPI.
- If setup failed before PyPI accepted the wheel, correct the configuration
  and re-run the failed jobs on the same tag.
- If a base image added packages, review their licenses and update
  [debian-packages.txt](../../sh/build/debian-packages.txt) as described there.
  For this or any other code change, use a new commit and version, then
  repeat steps 3–6. [PyPI won't accept a reused wheel filename](https://docs.pypi.org/publishing/troubleshooting/).

### 7. Make the image packages public

Skip to [step 8](#8-check-the-public-install) if all three packages are
already public. On the [organization's Packages page](https://github.com/orgs/semagentic/packages),
open **Package settings > Danger Zone > Change visibility** for each
package that still needs public access.

| Package | Purpose |
| --- | --- |
| `gpl-source` | Debian source distributed alongside the images. Semagentic never runs it. |
| `runtime` | Agent tasks and the built-in chat server, in separate containers. |
| `proxy` | The managed egress proxy. |

If **Public** says “Setting is disabled by organization administrators”,
an organization owner can open [Organization settings > Packages](https://github.com/organizations/semagentic/settings/packages)
and enable **Public** under **Package Creation**. Save and refresh the
package page. This permits public packages across the organization.
Each existing package still needs its own visibility change.

Select **Public**, type the package name and confirm. GitHub makes this
[change permanent](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#configuring-visibility-of-packages-for-an-organization).
The existing tags become accessible without rebuilding or republishing.

### 8. Check the public install

Use a machine signed out of GHCR. Set `version` to the version you just
published, for example `version=0.1.0`. Check all three image indexes.

```bash
for image in runtime proxy gpl-source; do
    docker buildx imagetools inspect "ghcr.io/semagentic/$image:v$version"
done
```

Each index should list `linux/amd64` and `linux/arm64`. Extra
`unknown/unknown` entries marked `vnd.docker.reference.type: attestation-manifest`
are [build metadata](https://docs.docker.com/build/metadata/attestations/attestation-storage/).
Their reference digests point to the corresponding platform images.
If anonymous access fails, check step 7.

On a clean machine, or after removing the test tool with
`uv tool uninstall semagentic`, install the exact version from PyPI.
Using the full path works with an active `.venv`.

```bash
uv tool install --python 3.12 "semagentic==$version"
uv tool list
cli="$(uv tool dir --bin)/semagentic"
project=$(mktemp -d "$HOME/semagentic-public.XXXXXX")
"$cli" init "$project" && "$cli" serve "$project"
```

Confirm the version in `uv tool list`. With the default proxy, `serve`
downloads the runtime and proxy images if Docker doesn't already have
them. Repeat the [version, chat and restart checks](#install-and-check-the-bundle)
on Linux x86-64, Linux ARM64, macOS on Apple silicon and Windows through WSL 2.

Check the [PyPI description](https://pypi.org/project/semagentic/) and its
links. Download the website ZIP for your tag from
[GitHub Releases](https://github.com/semagentic/semagentic/releases).
In the download folder, extract it into a fresh directory and run the
standalone command with site packages disabled.

```bash
site=$(mktemp -d)
python3 -m zipfile -e "semagentic-chat-server-$version.zip" "$site" &&
(cd "$site" && python3 -E -S -m chat_serv serve --help)
```

### 9. Publish the stable release

If you just published a stable version, go to [step 10](#10-finish-the-release-notes).

After a candidate passes, repeat [steps 3–8](#3-prepare-the-version) with
the stable version. For example, change `__version__` from `"0.1.0rc2"` to
`"0.1.0"`, merge, build and test a fresh bundle, then tag its commit as
`v0.1.0`. Leave the candidate's tag in place.

If the candidate needs a fix, test another candidate such as `0.1.0rc3`
before releasing `0.1.0`. After `0.1.0` is published, release a fix as
`0.1.1`.

### 10. Finish the release notes

Edit the generated [GitHub Release](https://github.com/semagentic/semagentic/releases).
Summarize the changes, supported platforms, known limitations and where
to report issues. Link to the [quickstart](../user/quickstart.md) and
check that the ZIP is attached and the stable release is marked as final.
Verify the advertised install command on a clean machine.

```bash
uv tool install --python 3.12 semagentic
```

## Which semagentic command am I running?

If a traceback starts in `.venv/bin/semagentic` or reports
`ModuleNotFoundError: No module named 'semagentic.cli'`, check the launcher.

```bash
hash -r
type -a semagentic
uv tool list
"$(uv tool dir --bin)/semagentic" --help
```

Bash picks the first executable on `PATH`. An active `.venv` can put a
development launcher ahead of the [isolated uv tool](https://docs.astral.sh/uv/concepts/tools/).
Use the full path from step 8 or run `deactivate` before testing.

The VS Code project launchers run `python -m semagentic`, which loads
[`__main__.py`](../../semagentic/__main__.py) directly. This can work even
when an old launcher imports a removed module. To refresh the development
launcher after [editable install metadata changes](https://pip.pypa.io/en/stable/topics/local-project-installs/#editable-installs),
run the following from the checkout.

```bash
uv pip install --python .venv/bin/python --reinstall-package semagentic -e '.[test]'
```

## Clean up after testing

Stop `serve` with Ctrl-C. To uninstall the tool installed from a bundle or PyPI,
run `uv tool uninstall semagentic`. This removes the command and its
isolated Python environment. It leaves your development `.venv`, projects,
[shared keychain](../user/users.md#where-secrets-are-stored) and Docker
images in place.

**Keeping the images is fine.** To reclaim space or test a fresh download,
list the local images and compare their digests with the top-level digests
in step 8. Images pulled by digest can show `<none>` under **TAG**.

```bash
docker image ls --all --digests 'ghcr.io/semagentic/*'
```

For each selected image, use [docker image rm](https://docs.docker.com/reference/cli/docker/image/rm/)
with the repository and digest, for example
`docker image rm ghcr.io/semagentic/runtime@sha256:<digest>`. Replace
`<digest>` with the matching hexadecimal value. Leave images used by
other installs in place. The test bundle's
`image-tags.txt` lists its separate local images. Delete only test project
and bundle folders you no longer need.
