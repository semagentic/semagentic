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

COPY semagentic/__init__.py \
     semagentic/config.py \
     semagentic/logger.py \
     semagentic/prompts.py \
     /app/semagentic/
COPY semagentic/runtime/ /app/semagentic/runtime/

# `prompts.py` opens this file at run time instead of importing it, so nothing
# that traces imports will report it as needed. Leaving it out builds a working
# image that fails with FileNotFoundError on the first session. It is the same
# file `[tool.setuptools.package-data]` has to name for the wheel.
COPY semagentic/default_prompts/ /app/semagentic/default_prompts/

# The directory the supervisor bind-mounts the user's folder onto. Created
# empty here so that an image run without that mount has an empty directory to
# work in rather than failing.
RUN mkdir -p /workspace

# Only a default, for anyone running this image by hand. The supervisor always
# passes --user with the uid that invoked it, so that files the agent writes
# into the mounted workspace stay owned by the user.
USER 10001:10001

# The supervisor runs this with `docker run -i` and speaks JSONL over stdin and
# stdout. It must not be given a TTY, which would rewrite the byte stream.
CMD ["python", "-m", "semagentic.runtime", "--stdio"]
