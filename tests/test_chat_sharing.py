"""Remote chat grants, using a local CLI stand-in with no Cloudflare account."""

from __future__ import annotations

import http.client
import json
import os
import shutil
from pathlib import Path
import sys
import time
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from chat_serv.sharing.provider import SharingError, SharingStatus
from semagentic.home import project_root, set_project
from semagentic.root.chat.hosting import BuiltinChat
from semagentic.root.chat.sharing import sharing_provider
from semagentic.runtime.errors import EigenError
from test_session_lifetime import _Server, _close


@pytest.fixture
def operator(tmp_path, monkeypatch):
    program = tmp_path / "cloudflared"
    program.write_bytes((f"#!{sys.executable}\n" + r'''
import json, os, sys, time
from pathlib import Path

operator = Path(__file__).parent
home = Path.home()
args = sys.argv[1:]
assert home != operator and "TUNNEL_TOKEN" not in os.environ and "TUNNEL_FORCE_PROVISIONING_DNS" not in os.environ
config = json.loads(Path(args[args.index("--config") + 1]).read_text())
uid = "62740b00-0000-4694-bc1e-378b0ea0db91"
folder = home / ".cloudflared"
if "login" in args:
    folder.mkdir()
    (operator / "workspace").write_text(str(home))
    print("https://dash.cloudflare.com/argotunnel?callback=private", flush=True)
    while not (operator / "authorized").exists():
        time.sleep(.01)
    (folder / "cert.pem").write_text("account-authority")
elif "run" in args:
    assert Path(config["credentials-file"]).read_text() == "tunnel-secret"
    assert args[-1] == config["tunnel"] == uid
    (operator / "ingress").write_text(json.dumps(config["ingress"]))
    if (operator / "offline").exists():
        sys.exit("tunnel-secret")
    print("Registered tunnel connection", flush=True)
    time.sleep(180)
else:
    assert Path(args[args.index("--origincert") + 1]).read_text() == "account-authority"
    if "create" in args:
        (folder / (uid + ".json")).write_text("tunnel-secret")
    elif "route" in args:
        assert args[-4:] == ["route", "dns", uid, "chat.example.com"]
        if (operator / "conflict").exists():
            sys.exit("account-authority")
        print("Added CNAME chat.example.com which will route to this tunnel")
    elif "delete" in args:
        assert args[-1] == uid
        (operator / "rolled-back").touch()
    else:
        sys.exit(1)
''').encode())
    program.chmod(0o700)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("TUNNEL_TOKEN", "unrelated")
    monkeypatch.setenv("TUNNEL_FORCE_PROVISIONING_DNS", "true")
    return tmp_path


def finish(complete):
    for _ in range(100):
        try:
            return complete()
        except (EigenError, SharingError) as error:
            if error.code != "supervisor.cloudflare.authorization_pending":
                raise
            time.sleep(0.02)
    pytest.fail("Cloudflare authorization did not finish")


def test_editor_authorization_is_private_and_does_not_publish(operator, monkeypatch):
    srv = _Server(monkeypatch)
    try:
        tab = srv.tab()

        def request(method, **params):
            tab.send_json({"id": 1, "method": method, "unlogged": True, "params": {"channel": "chat_server", **params}})
            return tab.read_json()

        setup = request("configure_chat", hostname="https://Chat.Example.com/")
        assert setup["ok"] and setup["unlogged"]
        assert setup["result"]["url"] == "https://dash.cloudflare.com/argotunnel?callback=private"
        setup_id = setup["result"]["setup_id"]
        pending = request("get_channel")
        assert "callback" not in str(pending) and setup_id not in str(pending)
        assert request("finish_chat_setup", setup_id="stale")["code"] == "supervisor.cloudflare.setup_expired"
        assert request("finish_chat_setup", setup_id=setup_id)["code"] == "supervisor.cloudflare.authorization_pending"
        (operator / "authorized").touch()

        def complete():
            reply = request("finish_chat_setup", setup_id=setup_id)
            if not reply["ok"]:
                raise EigenError(reply["error"], code=reply["code"])
            return reply["result"]["sharing"]

        sharing = finish(complete)
        assert sharing["hostname"] == "chat.example.com" and not sharing["public_url"] and not sharing["port"]
        assert not Path((operator / "workspace").read_text()).exists()
        assert not list(project_root().rglob("*.pem"))
        assert "tunnel-secret" not in str(sharing) and "account-authority" not in str(sharing)
        assert not request("publish_chat", mode="permanent", hostname="elsewhere.example.com")["ok"]
        active = request("publish_chat", mode="permanent", hostname=sharing["hostname"])["result"]["sharing"]
        assert active["public_url"].startswith("https://chat.example.com/")
        assert not active["temporary"] and active["expires_at"] is None
        assert not request("disconnect_chat", hostname=sharing["hostname"])["ok"]
        assert not request("publish_chat", mode="temporary")["ok"]
        assert request("unpublish_chat")["result"]["sharing"] == sharing
        _close(tab)
    finally:
        srv.stop()


def test_reopen_uses_only_saved_tunnel_and_new_visitor_port(operator):
    chat = BuiltinChat(sharing_provider())
    (operator / "authorized").touch()
    try:
        setup = chat.configure("chat.example.com")
        finish(lambda: chat.finish_setup(setup["setup_id"]))
        chat.publish("permanent", hostname="chat.example.com")
        url = chat.public_url
        chat.close()
        (operator / "authorized").unlink()
        chat = BuiltinChat(sharing_provider())
        assert not chat.status()["public_url"]
        chat.publish("permanent", hostname=chat.status()["hostname"])
        assert chat.public_url == url
        ingress = json.loads((operator / "ingress").read_text())
        assert ingress == [{"hostname": urlsplit(url).hostname, "service": f"http://127.0.0.1:{chat.remote.port}"},
                           {"service": "http_status:404"}]
        client = http.client.HTTPConnection("127.0.0.1", chat.remote.port, timeout=3)
        client.request("GET", "/")
        assert client.getresponse().status == 503
        client.close()
        chat.unpublish()
        (operator / "offline").touch()
        with pytest.raises(EigenError) as failed:
            chat.publish("permanent", hostname="chat.example.com")
        assert "tunnel-secret" not in str(failed.value)
        assert chat.remote is None and not chat.status()["public_url"]
        chat.disconnect("chat.example.com")
        assert not BuiltinChat(sharing_provider()).status()["hostname"]
        assert not list((operator / ".cloudflared").rglob("*.json"))
    finally:
        chat.close()


def test_copying_a_project_does_not_grant_its_permanent_address(operator):
    original = project_root()
    provider = sharing_provider()
    (operator / "authorized").touch()
    setup = provider.configure("chat.example.com")
    finish(lambda: provider.finish(setup["setup_id"]))
    copy = shutil.copytree(original, operator / "copy")
    try:
        set_project(copy)
        copied = BuiltinChat(sharing_provider())
        assert not copied.status()["hostname"]
        with pytest.raises(EigenError):
            copied.publish("permanent", hostname="chat.example.com")
        assert not (operator / "ingress").exists()
    finally:
        set_project(original)
    assert sharing_provider().status().hostname == "chat.example.com"


def test_project_cannot_contain_the_providers_credentials(operator, monkeypatch):
    monkeypatch.setenv("HOME", str(project_root()))
    with pytest.raises(EigenError) as rejected:
        BuiltinChat(sharing_provider()).configure("chat.example.com")
    assert rejected.value.code == "supervisor.cloudflare.unsafe_directory"
    assert not (operator / "workspace").exists()
    assert not (project_root() / ".cloudflared").exists()


def test_cancel_and_dns_conflict_leave_no_credentials_or_public_grant(operator):
    provider = sharing_provider()
    try:
        setup = provider.configure("https://example.com/")
        assert setup["hostname"] == "example.com"
        provider.cancel(setup["setup_id"])
        assert not Path((operator / "workspace").read_text()).exists()
        (operator / "authorized").touch()
        (operator / "conflict").touch()
        setup = provider.configure("chat.example.com")
        with pytest.raises(SharingError) as failed:
            finish(lambda: provider.finish(setup["setup_id"]))
        assert failed.value.code == "supervisor.cloudflare.route_failed"
        assert "account-authority" not in str(failed.value)
        assert (operator / "rolled-back").exists()
        assert not Path((operator / "workspace").read_text()).exists()
        assert not provider.status().hostname and not provider.status().active
    finally:
        provider.cancel()


@pytest.mark.parametrize("bad", [None, "localhost", "127.0.0.1", "foo.localhost", "u@chat.example.com",
                                  "https://chat.example.com/a", "chat.example.com:8080", "*.example.com",
                                  "--config", "test.trycloudflare.com", "chat.example.com?admin"])
def test_invalid_hostname_never_starts_authorization(operator, bad):
    with pytest.raises(SharingError) as rejected:
        sharing_provider().configure(bad)
    assert rejected.value.code == "supervisor.cloudflare.invalid_hostname"
    assert not (operator / "workspace").exists()


def test_provider_cannot_substitute_a_different_origin():
    provider = Mock()
    provider.status.return_value = SharingStatus("Alternate", "chat.example.com", False)
    provider.start.return_value = "https://other.example.com"
    chat = BuiltinChat(provider)
    with pytest.raises(EigenError):
        chat.publish("permanent", hostname="chat.example.com")
    provider.stop.assert_called_once()
    assert chat.remote is None and not chat.public_url


def test_provider_exit_releases_the_listener_without_editor_polling():
    provider = Mock()
    provider.status.return_value = SharingStatus("Alternate", "chat.example.com", True)
    provider.start.return_value = "https://chat.example.com"
    chat = BuiltinChat(provider)
    try:
        chat.publish("permanent", hostname="chat.example.com")
        provider.status.return_value = SharingStatus("Alternate", "chat.example.com", False)
        for _ in range(100):
            if chat.remote is None:
                break
            time.sleep(0.02)
        assert chat.remote is None
        provider.stop.assert_called_once()
        assert not chat.status()["public_url"]
    finally:
        chat.close()
