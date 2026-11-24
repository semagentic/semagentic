# Build, test, and release Semagentic

Build a test bundle with the wheel and both Docker images, then run it on
the test machine. You can transfer the bundle between machines without a
container registry. Once the test passes, use the second section to publish
a release.

## Contents

- [Build and test a wheel](#build-and-test-a-wheel)
  - [1. Check Docker and uv](#1-check-docker-and-uv)
  - [2. Build the images and the wheel](#2-build-the-images-and-the-wheel)
  - [3. Install the wheel and start a project](#3-install-the-wheel-and-start-a-project)
- [Release the wheel to PyPI](#release-the-wheel-to-pypi)
  - [1. Set up GitHub Packages and PyPI once](#1-set-up-github-packages-and-pypi-once)
  - [2. Verify the version and commit](#2-verify-the-version-and-commit)
  - [3. Publish](#3-publish)
  - [4. Verify the public install](#4-verify-the-public-install)

## Build and test a wheel

Use Bash. On Windows, use a WSL 2 terminal. Check Docker and uv on both
machines before proceeding. Run one command block at a time and stop to
fix any error before moving on.

### 1. Check Docker and uv

Check whether uv is installed.

```bash
uv --version
```

If the command prints a version, continue to the Docker check. If the
terminal says `uv: command not found`, install uv in your Bash terminal
with the standalone installer. [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/#standalone-installer)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

After installing uv, open a new Bash terminal and run `uv --version` again.

Check that Docker is running and accessible on both machines.

```bash
docker version --format '{{.Server.Os}}/{{.Server.Arch}}'
```

If you see `docker: command not found` on an Ubuntu or Debian development
machine, install Docker Engine. This requires `sudo`.

```bash
curl -fsSL https://get.docker.com | sudo sh
```

On WSL 2, the installer may print `WSL DETECTED` and pause for 20 seconds
to recommend Docker Desktop. The Docker Engine install continues after
the pause. [WSL 2 Docker setup](../user/users.md#windows)

If the Docker check reports `permission denied` for `/var/run/docker.sock`,
add your account to the `docker` group. This grants root-level access to
the Docker host.

```bash
sudo usermod -aG docker "$USER"
```

Sign out and back in to apply the group change. In WSL 2, type `exit` and
reopen your WSL terminal. Over SSH, type `exit` and reconnect. Run `id -nG`
in the new shell and confirm it lists `docker`.

For other platforms or Docker errors, follow the setup for your OS.
[Install Semagentic](../user/users.md#install)

After setup, rerun the Docker check without `sudo`. It should print `linux/amd64` or
`linux/arm64`. Keep the test machine's result for step 2.

### 2. Build the images and the wheel

On the build machine, run this from the root of the Semagentic checkout to
build for both `linux/amd64` and `linux/arm64`. The script builds from the
current commit. Commit any changes you want to include first. [Build script](../../sh/build/build.sh)

```bash
bash sh/build/build.sh
```

This creates a `linux-amd64` and a `linux-arm64` bundle. Each contains the
same wheel and its own platform's Docker images.

If the default builder fails on the other platform with `exec format error`,
use a builder that supports both platforms. Buildx is Docker's command-line
plugin for setting up builders and sending them image builds.

#### Create the builder once

Run `docker buildx ls` on the build machine. If `semagentic-cross` is missing,
create it.

```bash
docker buildx create --name semagentic-cross --driver docker-container --bootstrap
```

- `docker buildx create` saves a new builder configuration.
- `--name semagentic-cross` gives it the name you'll use in the next command.
- `--driver docker-container` runs BuildKit, the engine that executes the
  Dockerfile, in a dedicated Docker container.
- `--bootstrap` starts that container now and waits until it's ready.

Check `docker buildx ls` again. For the two-platform build below,
`semagentic-cross` must list both `linux/amd64` and `linux/arm64` under
**Platforms**. [Buildx create](https://docs.docker.com/reference/cli/docker/buildx/create/) ·
[Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/)

#### Reuse the builder for each build

Creating `semagentic-cross` leaves Docker's current builder selected.
A plain `bash sh/build/build.sh` uses that current builder. If it is
`default`, the script will still build with `default`.

Run this from the Semagentic checkout. Choose a new or empty output folder.

```bash
BUILDX_BUILDER=semagentic-cross bash sh/build/build.sh --out-dir "$HOME/semagentic-test"
```

- `BUILDX_BUILDER` is the setting Docker Buildx reads to choose a builder.
  Bash passes `semagentic-cross` to the `docker buildx build` commands
  inside the script for this run.
- `bash sh/build/build.sh` runs the Semagentic script. It builds one wheel
  and uses the selected builder for the runtime and proxy Docker images.
- `--out-dir "$HOME/semagentic-test"` tells the script where to save the
  bundles. `$HOME` expands to your home folder. The script creates a
  `linux-amd64` and a `linux-arm64` folder inside `semagentic-test`.

Run this second command each time you want a new build. [Selecting a Buildx builder](https://docs.docker.com/build/builders/#selected-builder)

To build a single bundle, pass the test machine's Docker platform from
step 1. For example, this builds an ARM64 bundle.

```bash
bash sh/build/build.sh linux/arm64
```

To choose where the output goes, pass `--out-dir` with a new or empty
folder. For a two-platform build, the `linux-amd64` and `linux-arm64`
bundle folders go inside the output folder.

```bash
bash sh/build/build.sh --out-dir "$HOME/semagentic-test"
```

When the build succeeds, the script prints the path to each `Test bundle:`.
Copy the **entire bundle folder** for the test machine's Docker platform.
It contains the wheel, both Docker images in `images.tar`, the install
script, and the commit and target platform. With `--out-dir`, the wheel
goes directly inside each bundle folder. The default layout keeps it under
`dist/`. Keep the original bundle if you plan to release that commit.
[Docker image save](https://docs.docker.com/reference/cli/docker/image/save/)

### 3. Install the wheel and start a project

On the test machine, open a Bash terminal in the copied test bundle folder
that contains `setup.sh` and `images.tar`. Run the installer.

```bash
bash ./setup.sh
```

The script loads the Docker images and installs the wheel as a uv tool for
your user account. It prints the executable path, usually
`~/.local/bin/semagentic`.
[Setup script](../../sh/build/setup.sh) · [Docker image load](https://docs.docker.com/reference/cli/docker/image/load/)

For a new test project, initialize it once in the bundle folder. Use the
path printed by setup if your shell needs the full executable path.

```bash
semagentic init ./project
```

Start the project from the same folder.

```bash
semagentic serve ./project
```

1. Open the full URL printed in the terminal. Confirm the editor loads.
   Unlock the keychain if asked.
2. Select **Add task**. On **Agent**, choose a model you can use and enter
   `Reply with the word Ready.` as the system prompt.
3. Press **Start server**, choose **Begin chat**, and send a message.
   Confirm that the task replies. Loading the editor checks the install
   and proxy startup. Getting a reply also checks the task runtime.
4. Press **Ctrl+C** in the terminal to stop the test.

To uninstall Semagentic, run `uv tool uninstall semagentic`.

See the user guide if you need to configure a model or store its key.
[Choosing a model](../user/users.md#choosing-a-model) · [Secrets](../user/users.md#secrets)

## Release the wheel to PyPI

**Pushing a `v*` tag to GitHub starts a public release.** Do that only after
the test passes and the one-time setup below is complete. GitHub
Actions builds each image for `linux/amd64` and `linux/arm64`, pushes both
images to GitHub Container Registry (GHCR), and uploads one wheel to PyPI.
[Release workflow](../../.github/workflows/release.yml)

From the Semagentic checkout on the release machine, enter the full path
to the tested bundle. The bundle records which commit you tested.

```bash
read -r -p "Path to the tested bundle folder: " release_bundle
test -n "$release_bundle" &&
release_commit="$(cat "$release_bundle/commit.txt")" &&
release_commit="$(git rev-parse --verify --end-of-options "$release_commit^{commit}")"
```

### 1. Set up GitHub Packages and PyPI once

The release's public image packages are `ghcr.io/semagentic/runtime` and
`ghcr.io/semagentic/proxy`. If both exist, go straight to their settings
below. If either is missing, create the missing package by pushing your
tested local image under the `bootstrap` tag. The version tag is reserved
for the release workflow.

For this one-time push, sign in to GHCR with your GitHub username. At the
password prompt, use a classic personal access token with `write:packages`
and permission to publish to the `semagentic` organization.
[GHCR command-line authentication](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry)

```bash
read -r -p "GitHub username: " release_github_username
docker login ghcr.io --username "$release_github_username" &&
docker image load --input "$release_bundle/images.tar" &&
release_runtime="$(sed -n '1p' "$release_bundle/image-tags.txt")" &&
release_proxy="$(sed -n '2p' "$release_bundle/image-tags.txt")"
```

Run each block only if its package is missing.

```bash
docker tag "$release_runtime" ghcr.io/semagentic/runtime:bootstrap &&
docker push ghcr.io/semagentic/runtime:bootstrap
```

```bash
docker tag "$release_proxy" ghcr.io/semagentic/proxy:bootstrap &&
docker push ghcr.io/semagentic/proxy:bootstrap
```

Open **Package settings** for each image. Set its visibility to **Public**
so users can pull images without signing in. Under **Manage Actions access**,
give the `semagentic/semagentic` repository **Write** access if it does not
already have it. Confirm this for both packages before pushing a release tag.
[Semagentic packages](https://github.com/orgs/semagentic/packages) ·
[GitHub package settings](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

On PyPI, configure a GitHub Trusted Publisher with these values. For the first
release, add a pending publisher under your account's **Publishing** page.
If the project already exists, add the publisher in its project settings.

| Field | Value |
| --- | --- |
| PyPI project name | `semagentic` |
| GitHub owner | `semagentic` |
| Repository | `semagentic` |
| Workflow filename | `release.yml` |
| Environment | Leave blank for the current workflow. |

[First PyPI release](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) ·
[Existing PyPI project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)

### 2. Verify the version and commit

The version in `pyproject.toml` must match `__version__` in
`semagentic/__init__.py`. If you need to change either, commit both changes
and repeat the test. The commands below use the version and commit
from your test build.

```bash
release_wheels=("$release_bundle"/semagentic-*-py3-none-any.whl)
if [[ ! -f "${release_wheels[0]:-}" ]]; then
    release_wheels=("$release_bundle"/dist/semagentic-*-py3-none-any.whl)
fi
release_wheel="${release_wheels[0]}"
release_version="${release_wheel##*/semagentic-}"
release_version="${release_version%-py3-none-any.whl}"
release_tag="v$release_version"

test "${#release_wheels[@]}" -eq 1 &&
test -f "$release_wheel" &&
git show "$release_commit:pyproject.toml" | grep -Fx "version = \"$release_version\"" &&
git show "$release_commit:semagentic/__init__.py" | grep -Fx "__version__ = \"$release_version\"" &&
git remote get-url origin &&
git log -1 --oneline "$release_commit" &&
printf 'Release tag: %s\n' "$release_tag"
```

Before continuing, check all three.

1. `origin` is the official `semagentic/semagentic` repository.
2. The printed commit is the one you tested and is on the intended branch
   on GitHub.
3. The version is new on [PyPI](https://pypi.org/project/semagentic/) and
   the tag is unused. Both commands below should return no matching tag.

```bash
git tag --list "$release_tag"
git ls-remote --tags origin "refs/tags/$release_tag"
```

### 3. Publish

This creates an annotated tag on the tested commit and pushes only that tag.
Run it when you're ready to make the release public.

```bash
test -n "$release_version" &&
test -n "$release_commit" &&
git tag -a "$release_tag" "$release_commit" -m "Semagentic $release_version" &&
git push --no-follow-tags origin "refs/tags/$release_tag"
```

In GitHub, open **Actions > Release** and select the run for the tag. Wait
for the two image uploads, wheel build, and PyPI upload to succeed. If the
run fails before PyPI accepts the wheel, check the log. For a setup problem,
fix the setup and select **Re-run jobs** on the same run. For a code fix,
test and release a new commit with a fresh version. Use a new version for
any change to a wheel already published on PyPI.

### 4. Verify the public install

Confirm that the new version is on PyPI. Use a machine without a GHCR login
or cached copies of the new images to check that a new user can start it.
Check that both image tags can be read and that each lists `linux/amd64`
and `linux/arm64`.

```bash
read -r -p "Published version (for example 0.1.0): " release_version
test -n "$release_version" &&
docker buildx imagetools inspect "ghcr.io/semagentic/runtime:v$release_version" &&
docker buildx imagetools inspect "ghcr.io/semagentic/proxy:v$release_version"
```

Then create a fresh tool installation and project.

```bash
release_check_dir="$(mktemp -d)" &&
UV_TOOL_DIR="$release_check_dir/tools" UV_TOOL_BIN_DIR="$release_check_dir/bin" \
  uv tool install --python 3.12 "semagentic==$release_version" &&
"$release_check_dir/bin/semagentic" init "$release_check_dir/project" &&
"$release_check_dir/bin/semagentic" serve "$release_check_dir/project"
```

On a fresh Docker daemon, `serve` downloads both release images. Open the
editor and repeat the chat check from the test install. Verify on Linux
x86-64, Linux ARM64, Apple silicon macOS, and Windows through WSL 2.
Each uses the same wheel.
