"""Find or install the built-in chat provider's per-user tunnel client."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
import time
from http.client import HTTPException
from urllib.request import urlopen

from .provider import SharingError, client_directory
from .tunnel import CLOUDFLARED_RELEASES


# Pin both the download and the executable. Cloudflare publishes the unpacked
# macOS checksums in its release notes and GitHub lists the archive digests.
VERSION = "2026.12.2"
_BINARIES = {
    "linux-amd64": "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2",
    "linux-arm64": "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947",
    "darwin-amd64": "9baf2bba0c2d8e7cf4e78e7a452cd69a045d4c02d4b46e2267d2bb8e5230bbe7",
    "darwin-arm64": "fc141a98e7ea45a691b9c5b72fde614b1e5f17bf4ae3e499084a8da6d6595082",
}
_ARCHIVES = {
    "darwin-amd64": "f64432dc7b116f78f70853900cc2bb2fd8bc2d9b38acd704b23dcdce2cacfa97",
    "darwin-arm64": "9a01239dc2fbdb1af4b7ea7230db612069ae2e6a2ca4466ee70e18b04b7156e3",
}
_LIMIT = 64 * 1024 * 1024


def platform_key():
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    return f"{platform.system().lower()}-{arch}"


@lru_cache(maxsize=4)
def _verified(path, digest, inode, changed_ns):
    # Avoid hashing an unchanged executable on every channel refresh.
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(256 * 1024):
            checksum.update(chunk)
    return checksum.hexdigest() == digest


def find():
    path = client_directory() / "cloudflared"
    manual = shutil.which("cloudflared") or shutil.which(str(Path.home() / "cloudflared"))
    # A user can add the managed directory to PATH. That copy must still
    # pass verification before either kind of tunnel may execute it.
    if manual and Path(manual).resolve() != path.resolve():
        return manual
    try:
        info = path.stat()
        digest = _BINARIES.get(platform_key())
        if (digest and info.st_size <= _LIMIT and path.is_file() and not path.is_symlink()
                and os.access(path, os.X_OK) and _verified(path, digest, info.st_ino, info.st_ctime_ns)):
            return str(path)
    except FileNotFoundError:
        return ""
    except OSError:
        pass
    raise SharingError("Could not verify the saved cloudflared. Refresh chat settings and retry.",
                       code="supervisor.cloudflare.invalid_client")


def offered_version():
    if platform_key() not in _BINARIES:
        return ""
    try:
        if find():
            return ""
    except SharingError:
        # A fresh download, with consent, can replace a damaged or old copy.
        pass
    return VERSION


def _check(data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise SharingError("The cloudflared checksum did not match. Retry or install cloudflared manually.",
                           code="supervisor.cloudflare.checksum_failed")


def _download(key):
    archive = _ARCHIVES.get(key)
    name = f"cloudflared-{key}" + (".tgz" if archive else "")
    deadline = time.monotonic() + 120
    data = bytearray()
    with urlopen(f"{CLOUDFLARED_RELEASES}/download/{VERSION}/{name}", timeout=20) as response:
        while chunk := response.read(256 * 1024):
            data.extend(chunk)
            if len(data) > _LIMIT or time.monotonic() > deadline:
                raise SharingError("The cloudflared download exceeded its size or time limit. Retry or install manually.",
                                   code="supervisor.cloudflare.download_limit")
    if archive:
        _check(data, archive)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as package:
            member = package.getmember("cloudflared")
            if not member.isfile() or member.size > _LIMIT:
                raise SharingError("Invalid cloudflared archive. Install cloudflared manually.",
                                   code="supervisor.cloudflare.invalid_archive")
            data = package.extractfile(member).read()
    _check(data, _BINARIES[key])
    return data


def install():
    key = platform_key()
    if key not in _BINARIES:
        raise SharingError("Install cloudflared on PATH for this operating system and CPU.",
                           code="supervisor.cloudflare.unsupported_platform")
    try:
        if not offered_version():
            return
        directory = client_directory()
        target = directory / "cloudflared"
        if directory.is_symlink() or directory.parent.is_symlink() or target.is_symlink():
            raise SharingError("Use a local ~/.semagentic/bin directory without symbolic links.",
                               code="supervisor.cloudflare.unsafe_directory")
        data = _download(key)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            program = Path(staging) / "cloudflared"
            program.write_bytes(data)
            program.chmod(0o700)
            program.replace(target)
    except (OSError, HTTPException, tarfile.TarError, KeyError, EOFError) as error:
        raise SharingError("Could not install cloudflared. Check GitHub access and home folder permissions, "
                           "or install cloudflared on PATH.", code="supervisor.cloudflare.install_failed") from error
