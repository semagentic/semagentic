# Build, test, and release Semagentic

Use the first section to build and install a test wheel on your machine. It
keeps the wheel and both Docker images local. Once that test passes, use the
second section to publish a release.

## Build and test a wheel locally

Use Bash from the root of your Semagentic checkout. On Windows, use a WSL 2
terminal. Run one command block at a time in the same terminal. Stop and fix
any error before moving on.

### 1. Check Docker and uv

```bash
uv --version
docker info --format '{{.OSType}}/{{.Architecture}}'
```

The second command should print a Linux platform. If either command fails,
follow the setup steps for your OS. [Install Semagentic](user/users.md#install)

### 2. Copy the commit you want to test

These commands copy the current commit into a fresh folder. If the changes
you want to test are still uncommitted, commit them first.

```bash
wheel_test_commit="$(git rev-parse HEAD)" &&
wheel_test_dir="$(mktemp -d "${TMPDIR:-/tmp}/semagentic-wheel-test.XXXXXX")" &&
mkdir "$wheel_test_dir/source" &&
(
  set -o pipefail
  git archive "$wheel_test_commit" | tar -x -C "$wheel_test_dir/source"
) &&
printf 'Testing commit %s in %s\n' "$wheel_test_commit" "$wheel_test_dir"
```

### 3. Build the images and the wheel

The images get unique local tags so the test runs with the images from this
build. The wheel stores those tags in `semagentic/images.json`.

```bash
wheel_test_runtime="semagentic/runtime:wheel-test-${wheel_test_dir##*.}"
wheel_test_proxy="semagentic/proxy:wheel-test-${wheel_test_dir##*.}"

docker build --tag "$wheel_test_runtime" "$wheel_test_dir/source" &&
docker build --tag "$wheel_test_proxy" \
  --file "$wheel_test_dir/source/Dockerfile.proxy" "$wheel_test_dir/source" &&
printf '{"runtime":"%s","proxy":"%s"}\n' "$wheel_test_runtime" "$wheel_test_proxy" \
  > "$wheel_test_dir/source/semagentic/images.json" &&
uv build --python 3.12 --wheel --out-dir "$wheel_test_dir/dist" "$wheel_test_dir/source"
```

Expect one file such as `semagentic-0.1.0-py3-none-any.whl` in the test
folder's `dist/`. This wheel is for local testing. GitHub Actions builds
the release wheel with downloadable image references.

### 4. Install the wheel and start a project

The tool environment and executable go into the test folder, keeping any
regular Semagentic installation separate.

```bash
wheel_test_wheels=("$wheel_test_dir"/dist/semagentic-*-py3-none-any.whl)
wheel_test_wheel="${wheel_test_wheels[0]}"

test "${#wheel_test_wheels[@]}" -eq 1 &&
test -f "$wheel_test_wheel" &&
UV_TOOL_DIR="$wheel_test_dir/tools" UV_TOOL_BIN_DIR="$wheel_test_dir/bin" \
  uv tool install --python 3.12 "$wheel_test_wheel" &&
"$wheel_test_dir/bin/semagentic" --help &&
"$wheel_test_dir/bin/semagentic" init "$wheel_test_dir/project" &&
"$wheel_test_dir/bin/semagentic" serve "$wheel_test_dir/project"
```

1. Open the full URL printed in the terminal. Confirm the editor loads.
   Unlock the keychain if asked.
2. Select **Add task**. On **Agent**, choose a model you can use and enter
   `Reply with the word Ready.` as the system prompt.
3. Press **Start server**, choose **Begin chat**, and send a message.
   Confirm that the task replies. Loading the editor checks the install
   and proxy startup. Getting a reply also checks the task runtime.
4. Press **Ctrl+C** in the terminal to stop the test. Keep the terminal
   open if you're releasing this commit.

See the user guide if you need to configure a model or store its key.
[Choosing a model](user/users.md#choosing-a-model) · [Secrets](user/users.md#secrets)

## Release the wheel to PyPI

**Pushing a `v*` tag to GitHub starts a public release.** Do that only after
the local test passes and the one-time setup below is complete. GitHub
Actions builds each image for `linux/amd64` and `linux/arm64`, pushes both
images to GitHub Container Registry (GHCR), and uploads one wheel to PyPI.
[Release workflow](../.github/workflows/release.yml)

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
docker login ghcr.io --username "$release_github_username"
```

Run each block only if its package is missing.

```bash
docker tag "$wheel_test_runtime" ghcr.io/semagentic/runtime:bootstrap &&
docker push ghcr.io/semagentic/runtime:bootstrap
```

```bash
docker tag "$wheel_test_proxy" ghcr.io/semagentic/proxy:bootstrap &&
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
and repeat the local test. The commands below use the version and commit
from your test build.

```bash
release_version="${wheel_test_wheel##*/semagentic-}"
release_version="${release_version%-py3-none-any.whl}"
release_tag="v$release_version"

grep -Fx "version = \"$release_version\"" "$wheel_test_dir/source/pyproject.toml" &&
grep -Fx "__version__ = \"$release_version\"" "$wheel_test_dir/source/semagentic/__init__.py" &&
git remote get-url origin &&
git log -1 --oneline "$wheel_test_commit" &&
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
test -n "$wheel_test_commit" &&
git tag -a "$release_tag" "$wheel_test_commit" -m "Semagentic $release_version" &&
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
editor and repeat the chat check from the local test. Verify on Linux
x86-64, Linux ARM64, Apple silicon macOS, and Windows through WSL 2.
Each uses the same wheel.
