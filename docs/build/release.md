# Release Semagentic

You push a version tag, and GitHub builds and publishes everything. You
release a commit you have already tested with a bundle, as described in
[Build and test Semagentic](build.md).

## Contents

- [How a release works](#how-a-release-works)
- [Set up releases once](#set-up-releases-once)
- [Release a version](#release-a-version)

## How a release works

A release starts when a version tag such as `v0.2.0` reaches GitHub. The
[release workflow](../../.github/workflows/release.yml) then runs these
steps:

1. It checks that the tag matches the version in `pyproject.toml`, in
   `semagentic/__init__.py`, and in the chat server's `chat_serv/core/app.py` and
   `chat_serv/shared/semagentic-chat.js`.
2. It builds the [website chat server](build.md#build-the-website-chat-server),
   extracts the ZIP in a clean folder and checks the standalone command with
   site packages disabled. The ZIP stays outside the PyPI upload directory.
3. It runs `sh/build/build.sh --release` on the tagged commit. The script
   builds the runtime and proxy images for both platforms and pushes them to
   GitHub Container Registry (GHCR). The built-in chat server uses the runtime
   image in a separate container and loads `chat_serv` from the wheel.
   The script also publishes a source-only image, `ghcr.io/semagentic/gpl-source`.
   Semagentic never runs it. It holds the source of the Debian
   packages whose licenses require it to be published beside the images.
   [NOTICE.md](../../NOTICE.md) describes it. Then the script builds a wheel
   that names the runtime and proxy images.
4. It uploads the wheel to PyPI.
5. The `website-chat` job attaches `semagentic-chat-server-<version>.zip`
   to the tag's GitHub Release. It creates the release if necessary and marks
   preview versions as pre-releases. Only this job needs `contents: write`.

The wheel and image build uses the same script as a test bundle. Its
release mode makes three changes.

- It pushes the images to GHCR instead of saving them into a bundle.
- The wheel names the images by their GHCR digest instead of by local tags.
- It publishes the source image. A test bundle doesn't need one, because it
  stays on your own machines.

Your test bundle itself is not uploaded. Don't give a test bundle to anyone
else. To let someone else test, release a pre-release such as `0.1.0rc2`,
which publishes the source with it.

A release can't be taken back. PyPI never accepts the same version twice.

## Set up releases once

Do this before the first release. Skip it if a release has already
succeeded.

### 1. Add the PyPI trusted publisher

The workflow uploads to PyPI without a password or token. Instead, PyPI
trusts uploads from one named workflow. This is called a trusted publisher.

Before the first release, the `semagentic` project does not exist on PyPI.
Add a pending publisher on your account's **Publishing** page. Use these
values.

| Field | Value |
| --- | --- |
| PyPI project name | `semagentic` |
| GitHub owner | `semagentic` |
| Repository | `semagentic` |
| Workflow filename | `release.yml` |
| Environment | Leave blank |

[First PyPI release](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)

### 2. Release a pre-release

Release version `0.1.0rc1` by following [Release a version](#release-a-version).
The `rc1` makes it a pre-release. Once a normal version exists,
`uv tool install semagentic` skips pre-releases.

Its run creates three image packages on GHCR: `ghcr.io/semagentic/runtime`,
`ghcr.io/semagentic/proxy` and `ghcr.io/semagentic/gpl-source`. They start
private.

### 3. Make the image packages public

Users download the images without signing in, and the source image must be
open to anyone who gets the images. On the
[organization's packages page](https://github.com/orgs/semagentic/packages),
open each package's **Package settings** and set its visibility to
**Public**.
[Package visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

### 4. Check the pre-release

Follow [Check the public install](#4-check-the-public-install) with
`version=0.1.0rc1`. If something fails, fix it and release `0.1.0rc2`.

## Release a version

Run these steps from your Semagentic checkout.

### 1. Set the version

The version appears in four files: `version` in `pyproject.toml`,
`__version__` in `semagentic/__init__.py`, and `PROTOCOL_VERSION` in
`chat_serv/core/app.py` and in `chat_serv/shared/semagentic-chat.js`. All four must hold the
new version. The last two are the chat server protocol version the chat
service speaks, which follows Semagentic's version.
It must not be on [PyPI](https://pypi.org/project/semagentic/) yet.

If you change the version, commit it, then build and test again. You
release the exact commit you tested.

### 2. Push the tag

Merge the tested commit into `main` first. Then tag it and push the tag.
The bundle's `commit.txt` holds the commit.

```bash
version=0.2.0
commit=$(cat ~/semagentic-test/commit.txt)
git tag -a "v$version" "$commit" -m "Semagentic $version"
git push --no-follow-tags origin "refs/tags/v$version"
```

`--no-follow-tags` pushes only this tag. Every `v` tag that reaches GitHub
starts a release.

### 3. Watch the workflow

On GitHub, open **Actions > Release** and select the run for your tag. The
release is done when both jobs pass. If only the website upload fails,
re-run that failed job so the accepted wheel stays untouched.

If the run fails, read its log.

- For a setup problem, such as the PyPI publisher, fix the setup. Then
  select **Re-run jobs** on the same run.
- For a problem in the code, fix it in a new commit with a new version.
  Then test and release that commit.
- If the run stops on Debian packages that `sh/build/debian-packages.txt`
  does not list, a base image gained packages.
  Review each one's license as that file describes, and add it. The list is
  part of the code, so this also needs a new version.

Once PyPI has accepted a wheel, its version is used up. Any change needs a
new version.

### 4. Check the public install

Open the tag under [GitHub Releases](https://github.com/semagentic/semagentic/releases)
and download the website ZIP. Extract it into a clean directory. From that
directory, run `python3 -E -S -m chat_serv serve --help`.

Use a machine that isn't signed in to GHCR. A signed-in machine can download
private images, so it would hide a package that is still private.

Check that all three images can be downloaded, and that each lists
`linux/amd64` and `linux/arm64`.

```bash
version=0.2.0
docker buildx imagetools inspect "ghcr.io/semagentic/runtime:v$version"
docker buildx imagetools inspect "ghcr.io/semagentic/proxy:v$version"
docker buildx imagetools inspect "ghcr.io/semagentic/gpl-source:v$version"
```

Uninstall any Semagentic already on the machine, then install the release
from PyPI. If the first command says Semagentic is not installed, go on.
Replace `PROJECT_FOLDER` with a new folder for the project. On macOS, keep
it in your home folder, which Docker Desktop shares with its containers.

```bash
uv tool uninstall semagentic
uv tool install --python 3.12 "semagentic==$version"
semagentic init PROJECT_FOLDER
semagentic serve PROJECT_FOLDER
```

`serve` downloads both images the first time. Open the full URL it prints.

Repeat this on each supported system: Linux x86-64, Linux ARM64, macOS on
Apple silicon, and Windows through WSL 2. They all install the same wheel.
