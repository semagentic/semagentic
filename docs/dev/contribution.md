# Contributing to Semagentic

## From a source checkout

Use this to work on Semagentic, or to run code that has not been released. First
install Docker and uv as described in the [installation instructions](../user/users.md#install).
Install Git as well. On macOS, run `xcode-select --install` to install Git.

```bash
git clone https://github.com/semagentic/semagentic.git
cd semagentic
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
docker build -t semagentic/runtime:dev .
docker build -f Dockerfile.proxy -t semagentic/proxy:dev .
```

The editable install provides the `semagentic` command while the environment is
active. Alternatively, `uv pip install -r requirements.txt` installs the runtime
dependencies without installing the package; run `python -m semagentic` from the
source tree. Continue at step 4, **Create a project**, under
[Linux](../user/users.md#linux) or [macOS](../user/users.md#macos). On Windows,
follow the Linux steps inside WSL 2.

A source checkout runs the two `:dev` images and never downloads them. A missing
image produces an error with the build command to run. The runtime image contains
the standard-library-only agent code, not the host's credential store.

Rebuild the runtime image after changing runtime, provider, or packaged graph
code. End affected chats or task tests and start new ones: existing containers
keep their original image. Rebuild the proxy image after changing its packaged
code or configuration template.
