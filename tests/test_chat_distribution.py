"""Exercise the website owner's download outside the repository, without site packages."""

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from zipfile import ZipFile

from semagentic import __version__


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-E", "-S", "-m", "chat_serv"]


@contextmanager
def website(site, database):
    # The OS chooses an unused port. A public URL prevents the demo opening a tunnel.
    log = site / "service.log"
    with log.open("wb") as output, subprocess.Popen(
        [*CLI, "serve", "--database", database, "--port", "0", "--demo", "--public-url", "https://shop.example"],
        cwd=site, stderr=output,
    ) as process:
        try:
            deadline = time.monotonic() + 10
            while process.poll() is None and time.monotonic() < deadline:
                match = re.search(rb"http://127\.0\.0\.1:(\d+)/", log.read_bytes())
                if match:
                    yield int(match[1])
                    return
                time.sleep(0.02)
            raise AssertionError(log.read_text(encoding="utf-8"))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def request(port, path, body=None, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers["Semagentic-Chat-Server"] = __version__
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        connection.request("GET" if body is None else "POST", "/chat/" + path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        assert response.status == 200, data
        cookie = (response.getheader("Set-Cookie") or "").split(";", 1)[0]
        return (json.loads(data) if path.startswith("api/") else data), cookie
    finally:
        connection.close()


def test_site_can_replace_only_the_download_and_resume_a_live_chat(tmp_path):
    subprocess.run([sys.executable, "-I", "-S", ROOT / "sh/build/chat_server.py", "--out-dir", tmp_path],
                   cwd=tmp_path, check=True, timeout=15)
    sites = [tmp_path / "first", tmp_path / "replacement"]
    with ZipFile(tmp_path / f"semagentic-chat-server-{__version__}.zip") as archive:
        header = f'"Semagentic-Chat-Server": "{__version__}"'.encode()
        assert header in archive.read("chat_serv/examples/custom-bubble.html")
        for name in archive.namelist():
            assert name.startswith("chat_serv/") and ".." not in Path(name).parts
            assert not set(Path(name).parts) & {"builtin", "viewer", "vendor", "__pycache__", "semagentic"}
            assert Path(name).suffix in {".py", ".js", ".html", ".md"} or name == "chat_serv/LICENSE"
            if name.startswith("chat_serv/sharing/"):
                assert name in {"chat_serv/sharing/__init__.py", "chat_serv/sharing/tunnel.py"}
        for site in sites:
            archive.extractall(site)
    database = tmp_path / "data" / "chats.sqlite3"
    token = subprocess.check_output([*CLI, "make-token", "--database", database], cwd=sites[0],
                                    text=True, timeout=10).strip()
    relay = {"Authorization": "Bearer " + token}
    with website(sites[0], database) as port:
        script = request(port, "semagentic-chat.js")[0]
        template = (ROOT / "chat_serv/shared/semagentic-chat.js").read_bytes()
        assert script == template.replace(b"__CHAT_PROTOCOL_VERSION__", __version__.encode())
        assert header in script
        assert b"semagentic-chat.js" in request(port, "demo")[0]
        cursor = request(port, "api/relay/messages", **relay)[0]["latest"]
        sent, cookie = request(port, "api/visitor/messages", {"text": "Can I collect today?"})
        assert cookie

    with website(sites[1], database) as port:
        batch, _ = request(port, f"api/relay/messages?after={cursor}&wait=0", **relay)
        [message] = batch["messages"]
        assert (message["id"], message["text"]) == (sent["id"], "Can I collect today?")
        request(port, "api/relay/replies", {"chat": message["chat"], "reply_id": "r_1", "text": "Yes."}, **relay)
        chat, _ = request(port, "api/visitor/chat", Cookie=cookie)
        assert [(item["from"], item["text"]) for item in chat["items"]] == [
            ("visitor", "Can I collect today?"), ("agent", "Yes."),
        ]
