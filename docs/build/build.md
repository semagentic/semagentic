# Build, test, and release Semagentic

To test a change, build a bundle on one machine and install it on a test
machine. A bundle holds the wheel and both Docker images, so the test
machine needs no container registry. The two machines can be the same one.

A release is separate. You push a version tag, and GitHub builds and
publishes everything.

## Contents

- [Before you start](#before-you-start)
- [Test a change](#test-a-change)
  - [1. Build a bundle](#1-build-a-bundle)
  - [2. Install it on the test machine](#2-install-it-on-the-test-machine)
  - [3. Run it](#3-run-it)
- [How a release works](#how-a-release-works)
- [Set up releases once](#set-up-releases-once)
- [Release a version](#release-a-version)

## Before you start

Both machines need Docker and uv. Install them with steps 1 and 2 of the
user guide's [install section](../user/users.md#install) for your system.
Stop before installing Semagentic itself.

Run every command in this guide in Bash. On Windows, use a WSL 2 terminal.

Check both tools on each machine.

```bash
uv --version
docker version --format '{{.Server.Os}}/{{.Server.Arch}}'
```

The second command prints the machine's Docker platform: `linux/amd64` or
`linux/arm64`. Note the test machine's platform. You build for it next.

## Test a change

### 1. Build a bundle

The build script builds the current commit. It ignores uncommitted changes,
so commit what you want to test first.

From the root of your Semagentic checkout, build a bundle for the test
machine's platform. Replace `linux/amd64` if the test machine printed
`linux/arm64`.

```bash
bash sh/build/build.sh linux/amd64 --out-dir ~/semagentic-test
```

The output folder must be new or empty. Before the next build, delete it
or choose another name.

When the build finishes, the script prints `Test bundle:` and the folder.
The bundle contains:

- the wheel
- `images.tar`, with the runtime and proxy images
- `setup.sh`, which installs both
- `commit.txt` and `platform.txt`, which record what was built
- `image-tags.txt`, the local names of the two images

To build for both platforms at once, leave out the platform. The script
then writes a `linux-amd64` and a `linux-arm64` bundle inside the output
folder.

The script builds with its own Docker builder, `semagentic-cross`. It can
build either platform on any machine, because it emulates the other CPU.
The first build creates it and downloads its image. Building for the other
platform is slower, because of the emulation.
[Build script](../../sh/build/build.sh)

### 2. Install it on the test machine

Copy the whole bundle folder to the test machine, for example with
`scp -r`. Open Bash in the copied folder and run the installer.

```bash
bash ./setup.sh
```

The installer does three things:

1. It checks that the bundle matches this machine's Docker platform. If
   not, it stops and names the platform to build for.
2. It loads the two images into Docker.
3. It installs the wheel with uv.

It ends by printing the path to `semagentic`. By default this is
`~/.local/bin/semagentic`. If your shell can't find `semagentic`, run it by
that path. [Setup script](../../sh/build/setup.sh)

### 3. Run it

Create a project, then start it.

```bash
semagentic init ./project
semagentic serve ./project
```

Open the full URL that `serve` prints. The [user guide](../user/users.md#running)
covers the rest.

To remove the test install, run `uv tool uninstall semagentic`.

## How a release works

A release starts when a version tag such as `v0.2.0` reaches GitHub. The
[release workflow](../../.github/workflows/release.yml) then runs these
steps:

1. It checks that the tag matches the version in `pyproject.toml` and in
   `semagentic/__init__.py`.
2. It runs `sh/build/build.sh --release` on the tagged commit. The script
   builds the runtime and proxy images for both platforms and pushes them to
   GitHub Container Registry (GHCR). Then it builds a wheel that names those
   two images.
3. It uploads the wheel to PyPI.

This is the same script that builds a test bundle, and it runs the same
steps. A release differs in two ways:

- It pushes the images to GHCR instead of saving them into a bundle.
- The wheel names the images by their GHCR digest instead of by local tags.

Your test bundle itself is not uploaded.

A release can't be taken back. PyPI never accepts the same version twice.

## Set up releases once

Do this before the first release. Skip it if a release has already
succeeded.

### Create public image packages

Users download the release images without signing in. So both image
packages on GHCR must be public:

- `ghcr.io/semagentic/runtime`
- `ghcr.io/semagentic/proxy`

Look for them on the [organization's packages page](https://github.com/orgs/semagentic/packages).
If both exist, skip to the package settings below.

A package only exists once an image is pushed to it. If the release
workflow created it, the package would start private. The wheel uploaded a
minute later would then point at images users can't download. So create
each missing package yourself before the first release.

To create a package, push any image to it under the tag `bootstrap`. Your
test bundle has suitable images. Don't push a `v` tag. Those belong to the
release workflow.

Sign in to GHCR with your GitHub username. At the password prompt, paste a
classic personal access token with the `write:packages` scope. Your account
also needs permission to publish packages in the `semagentic` organization.
[GHCR sign-in](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry)

```bash
docker login ghcr.io --username YOUR_GITHUB_USERNAME
```

Load the bundle's images. `image-tags.txt` names them: the runtime image on
the first line, the proxy image on the second.

```bash
bundle=~/semagentic-test
docker image load --input "$bundle/images.tar"
runtime_image=$(head -n 1 "$bundle/image-tags.txt")
proxy_image=$(tail -n 1 "$bundle/image-tags.txt")
```

Push only the packages that are missing.

```bash
docker tag "$runtime_image" ghcr.io/semagentic/runtime:bootstrap
docker push ghcr.io/semagentic/runtime:bootstrap
```

```bash
docker tag "$proxy_image" ghcr.io/semagentic/proxy:bootstrap
docker push ghcr.io/semagentic/proxy:bootstrap
```

Then open **Package settings** for each package and change two things:

- Set the visibility to **Public**.
- Under **Manage Actions access**, give the `semagentic/semagentic`
  repository the **Write** role. The release workflow needs it to push to a
  package that you created.

[Package access and visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

### Add the PyPI trusted publisher

The workflow uploads to PyPI without a password or token. Instead, PyPI
trusts uploads from one named workflow. This is called a trusted publisher.

Before the first release, the `semagentic` project does not exist on PyPI.
Add a pending publisher on your account's **Publishing** page. Once the
project exists, the publisher is in its settings. Use these values.

| Field | Value |
| --- | --- |
| PyPI project name | `semagentic` |
| GitHub owner | `semagentic` |
| Repository | `semagentic` |
| Workflow filename | `release.yml` |
| Environment | Leave blank |

[First PyPI release](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) ·
[Existing PyPI project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)

## Release a version

Run these steps in one terminal, from your Semagentic checkout. Later steps
use the shell variables that step 2 sets.

### 1. Set the version

The version appears in two files: `version` in `pyproject.toml` and
`__version__` in `semagentic/__init__.py`. Both must hold the new version.
It must not be on [PyPI](https://pypi.org/project/semagentic/) yet.

If you change the version, commit it, then build and test again. You
release the exact commit you tested.

### 2. Check the commit and the version

Set the tested commit and the new version. The bundle's `commit.txt` holds
the commit. Change the path if your bundle is elsewhere.

```bash
commit=$(cat ~/semagentic-test/commit.txt)
version=0.2.0
```

Fetch from GitHub, then print what you are about to release.

```bash
git fetch origin
git remote get-url origin
git log -1 --oneline "$commit"
git branch -r --contains "$commit"
git show "$commit:pyproject.toml" | grep '^version'
git show "$commit:semagentic/__init__.py" | grep '^__version__'
git ls-remote --tags origin "v$version"
```

Check the output, line by line:

1. `origin` is the `semagentic/semagentic` repository on GitHub.
2. The commit is the one you tested.
3. The branch you release from, usually `origin/main`, contains the commit.
4. Both files show the new version.
5. The last command prints nothing. Any output means the tag already exists.

### 3. Push the tag

```bash
git tag -a "v$version" "$commit" -m "Semagentic $version"
git push --no-follow-tags origin "refs/tags/v$version"
```

The first command tags the tested commit. That may differ from the commit
you have checked out.

The second command pushes only this tag. `--no-follow-tags` keeps Git from
pushing other local tags with it. That matters because every `v` tag that
reaches GitHub starts a release.

### 4. Watch the workflow

On GitHub, open **Actions > Release** and select the run for your tag. The
release is done when every step passes, including the PyPI upload.

If the run fails, read its log.

- For a setup problem, such as package access or the PyPI publisher, fix
  the setup. Then select **Re-run jobs** on the same run.
- For a problem in the code, fix it in a new commit with a new version.
  Then test and release that commit.

Once PyPI has accepted a wheel, its version is used up. Any change needs a
new version.

### 5. Check the public install

Use a machine that isn't signed in to GHCR. A signed-in machine can download
private images, so it would hide a package that is still private.

Check that both images can be downloaded, and that each lists `linux/amd64`
and `linux/arm64`.

```bash
version=0.2.0
docker buildx imagetools inspect "ghcr.io/semagentic/runtime:v$version"
docker buildx imagetools inspect "ghcr.io/semagentic/proxy:v$version"
```

Install the release from PyPI into a temporary folder. This leaves any
Semagentic you already installed untouched.

```bash
check=$(mktemp -d)
UV_TOOL_DIR="$check/tools" UV_TOOL_BIN_DIR="$check/bin" \
  uv tool install --python 3.12 "semagentic==$version"
"$check/bin/semagentic" init "$check/project"
"$check/bin/semagentic" serve "$check/project"
```

`serve` downloads both images the first time. Open the full URL it prints.

Repeat this on each supported system: Linux x86-64, Linux ARM64, macOS on
Apple silicon, and Windows through WSL 2. They all install the same wheel.
