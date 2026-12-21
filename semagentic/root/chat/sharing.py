"""Select the visitor sharing provider and scope its credentials to this project."""

import hashlib
from contextlib import contextmanager
from pathlib import Path

from chat_serv.sharing.cloudflare import Cloudflare
from chat_serv.sharing.provider import SharingError, SharingProvider

from ...home import instance_id, project_root
from ...runtime.errors import EigenError, reply_code


def _cloudflare_directory() -> Path:
    # A copied project must not inherit the operator's tunnel.
    key = f"{project_root()}\0{instance_id()}"
    directory = Path.home() / ".cloudflared" / "semagentic" / hashlib.sha256(key.encode()).hexdigest()
    if directory.resolve().is_relative_to(project_root()):
        raise SharingError("Use a project folder that does not contain your Cloudflare credentials.",
                           code="supervisor.cloudflare.unsafe_directory")
    return directory


def sharing_provider() -> SharingProvider:
    return Cloudflare(_cloudflare_directory)


@contextmanager
def provider_errors():
    """Preserve provider codes when reporting setup failures to the editor."""
    try:
        yield
    except SharingError as error:
        raise EigenError(str(error), code=reply_code(error.as_reply())) from error
