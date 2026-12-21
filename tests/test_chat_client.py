"""The editor can authorize one verified, per-user tunnel client download."""

import hashlib
import io
from pathlib import Path
import shutil
import sys
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chat_serv.sharing import cloudflared
from chat_serv.sharing.provider import SharingError
from semagentic.home import project_root
from semagentic.root.chat.hosting import BuiltinChat
from semagentic.root.chat.sharing import sharing_provider
from semagentic.runtime.errors import EigenError
from test_session_lifetime import _Server, _close, _reply


@pytest.fixture
def host(tmp_path, monkeypatch):
    # Exclude both the developer's CLI and any cached download.
    monkeypatch.setenv("HOME", str(tmp_path))
    which = shutil.which

    def lookup(name, *args, **kwargs):
        if name == "cloudflared":
            return which(name, path=str(tmp_path / "tools"))
        return which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", lookup)
    monkeypatch.setattr(cloudflared, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "aarch64"))
    script = (f"#!{sys.executable}\nimport time\n"
              "print('https://example.trycloudflare.com', flush=True)\ntime.sleep(90)\n").encode()
    monkeypatch.setitem(cloudflared._BINARIES, "linux-arm64", hashlib.sha256(script).hexdigest())
    fetch = Mock(side_effect=lambda *a, **kw: io.BytesIO(script))
    monkeypatch.setattr(cloudflared, "urlopen", fetch)
    return SimpleNamespace(home=tmp_path, program=tmp_path / ".semagentic/bin/cloudflared", fetch=fetch, script=script)


def test_only_confirmed_install_fetches_a_client_and_only_publish_runs_it(host, monkeypatch):
    server = _Server(monkeypatch)
    try:
        tab = server.tab()
        count = 0

        def request(method, **params):
            nonlocal count
            count += 1
            tab.send_json({"id": count, "method": method, "params": {"channel": "chat_server", **params}})
            return _reply(tab, count)

        status = request("get_channel")["result"]["sharing"]
        assert status["install_version"] and not status["public_url"]
        offer = {"client": status["client"], "version": status["install_version"]}
        assert not request("publish_chat", mode="temporary")["ok"]
        assert not request("configure_chat", hostname="chat.example.com")["ok"]
        for bad in ({}, {"confirmed": "true"}, {"confirmed": True, "version": "other"},
                    {"confirmed": True, "client": "other"}):
            assert not request("install_chat_client", **(offer | bad))["ok"]
        host.fetch.assert_not_called()
        assert not host.program.exists()
        assert request("install_chat_client", **offer, confirmed=True)["ok"]
        offline = request("get_channel")["result"]["sharing"]
        assert not offline["install_version"] and not offline["public_url"] and not offline["port"]
        assert host.program.read_bytes() == host.script
        assert host.program.stat().st_mode & 0o777 == 0o700
        assert not list(project_root().rglob("cloudflared"))
        assert request("publish_chat", mode="temporary")["result"]["sharing"]["public_url"]
        assert request("unpublish_chat")["ok"]
        assert not sharing_provider().status().install_version
        host.fetch.assert_called_once()
        assert host.fetch.call_args.args[0] == (
            f"https://github.com/cloudflare/cloudflared/releases/download/{offer['version']}/cloudflared-linux-arm64")
        _close(tab)
    finally:
        server.stop()


@pytest.mark.parametrize("location", ["tools/cloudflared", "cloudflared"])
def test_existing_operator_installation_is_reused_without_downloading(host, location):
    program = host.home / location
    program.parent.mkdir(exist_ok=True)
    program.write_bytes(host.script)
    program.chmod(0o700)
    chat = BuiltinChat(sharing_provider())
    try:
        assert not chat.status()["install_version"]
        chat.publish("temporary")
        assert chat.public_url
        assert not host.program.exists()
        host.fetch.assert_not_called()
    finally:
        chat.close()


def test_bad_download_or_damaged_cache_never_runs_and_retry_is_possible(host, monkeypatch):
    provider = sharing_provider()
    provider.install_client()
    assert not provider.status().install_version
    monkeypatch.setattr(shutil, "which", lambda name: str(host.program))
    host.program.write_bytes(b"damaged")
    assert provider.status().install_version
    with pytest.raises(SharingError) as refused:
        provider.start(1234, "")
    assert refused.value.code == "supervisor.cloudflare.invalid_client"
    host.fetch.side_effect = lambda *a, **kw: io.BytesIO(b"unexpected")
    with pytest.raises(SharingError) as failed:
        provider.install_client()
    assert failed.value.code == "supervisor.cloudflare.checksum_failed"
    assert host.program.read_bytes() == b"damaged"
    host.fetch.side_effect = TimeoutError()
    with pytest.raises(SharingError) as failed:
        provider.install_client()
    assert failed.value.code == "supervisor.cloudflare.install_failed"
    assert provider.status().install_version
    host.fetch.side_effect = lambda *a, **kw: io.BytesIO(host.script)
    provider.install_client()
    assert Path(cloudflared.find()).read_bytes() == host.script


def test_unsupported_cpu_has_no_download_offer(host):
    cloudflared.platform.machine = lambda: "unsupported"
    provider = sharing_provider()
    assert not provider.status().install_version
    with pytest.raises(SharingError) as refused:
        provider.install_client()
    assert refused.value.code == "supervisor.cloudflare.unsupported_platform"
    host.fetch.assert_not_called()


def test_macos_installs_only_the_pinned_executable_from_a_verified_archive(host, monkeypatch):
    cloudflared.platform.system = lambda: "Darwin"
    cloudflared.platform.machine = lambda: "arm64"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name in ("cloudflared", "../unrelated"):
            entry = tarfile.TarInfo(name)
            entry.size = len(host.script)
            archive.addfile(entry, io.BytesIO(host.script))
    data = buf.getvalue()
    host.fetch.side_effect = lambda *a, **kw: io.BytesIO(data)
    monkeypatch.setitem(cloudflared._BINARIES, "darwin-arm64", hashlib.sha256(host.script).hexdigest())
    with pytest.raises(SharingError) as failed:
        sharing_provider().install_client()
    assert failed.value.code == "supervisor.cloudflare.checksum_failed"
    assert not host.program.exists()
    monkeypatch.setitem(cloudflared._ARCHIVES, "darwin-arm64", hashlib.sha256(data).hexdigest())
    sharing_provider().install_client()
    assert host.fetch.call_args.args[0].endswith("/cloudflared-darwin-arm64.tgz")
    assert host.program.read_bytes() == host.script and not list(host.home.rglob("unrelated"))


def test_installation_cannot_be_redirected_into_a_workflow(host):
    (host.home / ".semagentic").symlink_to(project_root())
    chat = BuiltinChat(sharing_provider())
    with pytest.raises(EigenError) as failed:
        chat.install_client("cloudflared", chat.status()["install_version"])
    assert failed.value.code == "root.chat.unsafe_directory"
    host.fetch.assert_not_called()
    assert not host.program.exists()
