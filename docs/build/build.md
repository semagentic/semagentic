# Build and test Semagentic

To test a change, build a bundle on one machine and install it on a test
machine. A bundle holds the wheel and both Docker images, so the test
machine needs no container registry. The two machines can be the same one.

The proxy image runs the managed egress proxy. The runtime image runs both
agent tasks and the [built-in chat server](../design/chat-server.md#built-in-hosting)
in separate containers. The wheel supplies the `chat_serv` package, which
Semagentic mounts read-only in the chat server container.

A release is separate. See [Release Semagentic](release.md).

## Contents

- [Build the website chat server](#build-the-website-chat-server)
- [Before you start](#before-you-start)
- [Test a change](#test-a-change)
  - [1. Build a bundle](#1-build-a-bundle)
  - [2. Install it on the test machine](#2-install-it-on-the-test-machine)
  - [3. Run it](#3-run-it)

## Build the website chat server

For [external hosting](../../chat_serv/README.md), use Python 3.10 or later
from the repository root. This separate build reads the working tree
and needs only the Python standard library.

```bash
python3 sh/build/chat_server.py
```

The command writes `dist/semagentic-chat-server-<version>.zip`. Use
`--out-dir DIR` to choose another directory. The archive expands into one
`chat_serv/` folder. The builder lists each file explicitly so the website
gets no project data, editor, managed viewer or permanent tunnel credentials.

To exercise a clean install and replacement of the code directory, run
`python -m pytest -q tests/test_chat_distribution.py` in the development
environment. The service under test runs with site packages disabled.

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

Create a project, then start it. Replace `PROJECT_FOLDER` with a new
folder. Running `init` on an existing project clears its contents. On macOS,
keep the folder in your home folder, which Docker Desktop shares with its
containers.

```bash
semagentic init PROJECT_FOLDER
semagentic serve PROJECT_FOLDER
```

Open the full URL that `serve` prints. The [user guide](../user/users.md#running)
covers the rest.

To remove the test install, run `uv tool uninstall semagentic`.
