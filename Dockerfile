# The agent runtime, and only the agent runtime.
#
# The image contains the agent loop, the provider adapters and the workspace
# tools. It deliberately leaves out the gateway, the supervisor, the client and
# `secrets.py`, because `secrets.py` and the gateway are what read the user's
# keychain, and this image is the thing the model gets to run code inside
# (architecture §1.2). That is why the COPY lines below name individual files
# instead of copying the whole `semagentic/` package.
#
# The runtime imports nothing outside the standard library, so there is no pip
# install step: the image is a Python plus these source files.

FROM python:3.12-slim

# Bytecode writing is off because the container runs with a read-only root
# filesystem (§7.3), so Python cannot create .pyc files anyway. Buffering is off
# because the supervisor reads this process's stdout one line at a time and
# would otherwise wait on output still sitting in a pipe buffer.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY LICENSE NOTICE.md /usr/share/semagentic/

# The top-level modules a runtime process loads, and nothing else: `config` for
# the session's knobs, `logger` for the entries it streams to its parent,
# `constants` for what this build is fixed at, `home` for where this install
# keeps things, and `__init__` for the package itself.
#
# `system_settings` is deliberately absent. It reads the install's settings
# file, which a sandbox has no business seeing; the logger imports it inside the
# one function that needs it, and that function is never called here.
COPY semagentic/__init__.py \
     semagentic/config.py \
     semagentic/constants.py \
     semagentic/home.py \
     semagentic/logger.py \
     /app/semagentic/

# What a node is, what travels an edge, and where it sits in a workspace. Shared
# with the supervisor, which is why it is its own package rather than part of
# either side.
COPY semagentic/graph/ /app/semagentic/graph/

COPY semagentic/runtime/ /app/semagentic/runtime/

# The invoking uid needs to read the copied code. Create an empty workspace
# for runs that omit the supervisor's bind mount.
RUN chmod -R a+rX /app/semagentic \
 && mkdir -p /workspace

# Only a default, for anyone running this image by hand. The supervisor always
# passes --user with the uid that invoked it, so that files the agent writes
# into the mounted workspace stay owned by the user.
USER 10001:10001

# The supervisor runs this with `docker run -i` and speaks JSONL over stdin and
# stdout. It must not be given a TTY, which would rewrite the byte stream.
CMD ["python", "-m", "semagentic.runtime", "--stdio"]
