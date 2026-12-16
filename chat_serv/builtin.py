"""The managed chat server. Separate sockets for preview, public chat and the relay."""

from __future__ import annotations

import json
import secrets
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from .app import ChatServer, Config, HttpError, Identity, VERSION_HEADER, _body, _cookie_value, _json
from .store import Store, _hash


class BuiltinStore(Store):
    """Single-use sign-in links and opaque browser sessions, issued only by the operator."""

    def __init__(self, path):
        super().__init__(path)
        self._db().execute("""CREATE TABLE IF NOT EXISTS logins (
            digest TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, expires INTEGER NOT NULL)""")
        self._db().execute("CREATE INDEX IF NOT EXISTS messages_by_day ON messages (created_at) "
                           "WHERE direction='in' AND NOT ended")

    def _db(self):
        if getattr(self._local, "db", None) is None:
            db = super()._db()
            # Bound the main SQLite file to 1 GiB. WAL and temporary files are separate.
            pages = (1 << 30) // db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages}")
        return self._local.db

    def delete_old(self):
        super().delete_old()
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE expires<=?", (time.time(),))

    def issue(self, account, code):
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE expires <= ? OR (kind='link' AND account=?)",
                       (time.time(), account))
            db.execute("INSERT INTO logins VALUES (?, ?, 'link', ?)", (_hash(code), account, time.time() + 900))

    def redeem(self, code):
        with self._write() as db:
            row = db.execute("SELECT account FROM logins WHERE digest=? AND kind='link' AND expires>?",
                             (_hash(code), time.time())).fetchone()
            if not row:
                raise HttpError(403, "This sign-in link has expired or was already used.", "invalid_signin")
            db.execute("DELETE FROM logins WHERE digest=?", (_hash(code),))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO logins VALUES (?, ?, 'session', ?)", (_hash(token), row[0], time.time() + 86400))
            return token

    def account(self, token):
        row = self._db().execute("SELECT account FROM logins WHERE digest=? AND kind='session' AND expires>?",
                                 (_hash(token), time.time())).fetchone()
        return row[0] if row else ""

    def revoke(self, token):
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE digest=?", (_hash(token),))


class BuiltinServer(ChatServer):
    public = ""

    def _identity(self, environ):
        token = _cookie_value(environ.get("HTTP_COOKIE", ""), "semagentic_session")
        return Identity(self.store.account(token)) if token else Identity()

    def _visitor_image(self, environ, message_id):
        chat, _ = self._visitor_chat(environ, self._identity(environ))
        if not chat:
            raise HttpError(404, "nothing here", "not_found")
        return super()._visitor_image(environ, message_id)

    def _route(self, environ):
        if environ["PATH_INFO"] == self.prefix + "/api/visitor/session" and environ.get(VERSION_HEADER):
            if environ["REQUEST_METHOD"] == "GET":
                return _json(200, {"account": self._identity(environ).account})
            if environ["REQUEST_METHOD"] == "POST":
                code = _body(environ, 512).get("code")
                if not isinstance(code, str):
                    raise HttpError(400, "A sign-in code is required.", "signin_code")
                token = self.store.redeem(code) if code else ""
                old = _cookie_value(environ.get("HTTP_COOKIE", ""), "semagentic_session")
                if old:
                    self.store.revoke(old)
                # A change of account ends the old chat, including any outstanding memory binding.
                identity = Identity(self.store.account(token)) if token else Identity()
                _, headers = self._visitor_chat(environ, identity)
                headers.append(("Set-Cookie", f"semagentic_session={token}; Path={self.prefix}/; "
                                f"Max-Age={86400 if token else 0}; Secure; HttpOnly; SameSite=Strict"))
                return _json(200, {"account": identity.account}, headers)
        return super()._route(environ)


class _Server(socketserver.ThreadingMixIn, WSGIServer):
    address_family = socket.AF_UNIX
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 0
        self.setup_environ()

    def get_request(self):
        connection, _ = super().get_request()
        connection.settimeout(40)
        return connection, ("127.0.0.1", 0)


class _Handler(WSGIRequestHandler):
    def log_message(self, *args):
        # The launch address contains a capability.
        pass


def preview_app(app: BuiltinServer):
    """The editor authenticates the launch and serves its own trusted files."""
    def preview(env, respond):
        if not env["PATH_INFO"].startswith(app.prefix + "/api/visitor/"):
            respond("404 Not Found", [])
            return []
        return app(env, respond)

    return preview


def public_app(app: BuiltinServer):
    """The optional HTTPS site exposes only the visitor page and API."""
    prefix = app.prefix
    page = Path(__file__).with_name("static").joinpath("chat.html").read_bytes()
    headers = [
        ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"),
        ("X-Content-Type-Options", "nosniff"),
    ]

    def visitor(env, respond):
        path = env["PATH_INFO"]
        origin = env.get("HTTP_ORIGIN")
        expected = app.public
        if not expected or "https://" + env.get("HTTP_HOST", "") != expected or (origin and origin != expected):
            respond("403 Forbidden", headers)
            return []
        if env["REQUEST_METHOD"] == "POST" and origin != expected:
            respond("403 Forbidden", headers)
            return []
        if env["REQUEST_METHOD"] == "GET" and path == prefix + "/":
            respond("200 OK", headers + [("Content-Type", "text/html; charset=utf-8")])
            return [page]
        if path != prefix + "/semagentic-chat.js" and not path.startswith(prefix + "/api/visitor/"):
            respond("404 Not Found", headers)
            return []
        # cloudflared or the operator's reverse proxy sets the last hop.
        address = env.get("HTTP_X_FORWARDED_FOR", "").split(",")[-1].strip()
        if address:
            env["REMOTE_ADDR"] = address[:64]
        return app(env, respond)

    return visitor


def relay_app(app: ChatServer):
    """Only the private socket holds authority to read the queue and reply."""
    token = app.store.make_token()

    def relay(env, respond):
        if not env["PATH_INFO"].startswith("/relay/"):
            respond("404 Not Found", [])
            return []
        env["PATH_INFO"] = app.prefix + "/api" + env["PATH_INFO"]
        env["HTTP_AUTHORIZATION"] = "Bearer " + token
        return app(env, respond)

    return relay


def main():
    options = json.loads(sys.stdin.readline())
    store = BuiltinStore("/data/chats.sqlite3")
    app = BuiltinServer(Config(database=store.path, prefix=options["prefix"]), store)
    with (_Server("/links/relay.sock", _Handler) as relay,
          _Server("/links/visitor.sock", _Handler) as visitor,
          _Server("/links/public.sock", _Handler) as public):
        relay.set_app(relay_app(app))
        visitor.set_app(preview_app(app))
        public.set_app(public_app(app))
        for server in (relay, visitor, public):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        print("ready", flush=True)
        # EOF also stops the container if the project exits unexpectedly.
        for line in sys.stdin:
            command = json.loads(line)
            if "account" in command:
                store.issue(command["account"], command["code"])
            else:
                app.public = command["origin"]
            print("ready", flush=True)


if __name__ == "__main__":
    main()
