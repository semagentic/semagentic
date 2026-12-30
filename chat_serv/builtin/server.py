"""The managed chat server. Separate sockets for preview, public chat and the relay."""

from __future__ import annotations

import json
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from ..core.app import (
    ChatServer, Config, HttpError, Identity, MAX_REPLY_BODY_BYTES, PROTOCOL_VERSION, VERSION_HEADER,
    _body, _cookie_value, _json, _MESSAGE_ID, protocol_major,
)
from ..core.store import Store, _hash
from ..viewer.assets import FILES, asset
from .content import ContentRequests
from .voice import Calls

SESSION_SECONDS = 86400


class BuiltinStore(Store):
    """Admin-issued sign-in links and independent browser sessions."""

    def __init__(self, path):
        super().__init__(path)
        self.activity = {}
        self._db().execute("""CREATE TABLE IF NOT EXISTS logins (
            digest TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, expires INTEGER NOT NULL)""")
        self._db().execute("CREATE INDEX IF NOT EXISTS messages_by_day ON messages (created_at) "
                           "WHERE direction='in' AND NOT ended")

    def set_activity(self, chat, message_id, text):
        """Keep a single snapshot per active chat, outside its saved messages."""
        with self.changed:
            if self.ended_since(chat, message_id):
                return
            if text:
                self.activity[chat] = (secrets.token_hex(8), text)
            else:
                self.activity.pop(chat, None)
            self.changed.notify_all()

    def end_chat(self, chat):
        with self.changed:
            self.activity.pop(chat, None)
            return super().end_chat(chat)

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

    def issue(self, account, code, *, remote=False, link_hours=24):
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE expires <= ? OR (kind != 'session' AND account=?)",
                       (time.time(), account))
            db.execute("INSERT INTO logins VALUES (?, ?, ?, ?)",
                       (_hash(code), account, "remote" if remote else "local", time.time() + link_hours * 3600))

    def redeem(self, code, *, remote=False):
        with self._write() as db:
            row = db.execute("SELECT account, kind FROM logins WHERE digest=? "
                             "AND kind IN ('link','reusable',?) AND expires>?",
                             (_hash(code), "remote" if remote else "local", time.time())).fetchone()
            if not row:
                raise HttpError(403, "This sign-in link is invalid or expired. Ask for a new link.", "invalid_signin")
            if row[1] == "link":  # A code issued for one use keeps that restriction.
                db.execute("DELETE FROM logins WHERE digest=?", (_hash(code),))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO logins VALUES (?, ?, 'session', ?)", (_hash(token), row[0], time.time() + SESSION_SECONDS))
            return token

    def account(self, token):
        row = self._db().execute("SELECT account FROM logins WHERE digest=? AND kind='session' AND expires>?",
                                 (_hash(token), time.time())).fetchone()
        return row[0] if row else ""

    def revoke(self, token):
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE digest=? AND kind='session'", (_hash(token),))

    def revoke_account(self, account):
        with self._write() as db:
            db.execute("DELETE FROM logins WHERE account=?", (account,))


class BuiltinServer(ChatServer):
    permanent = False
    public = ""
    require_signin = False

    def __init__(self, config, store, *, interactive_maps=False, task_name="", voice=None, semagentic_version=""):
        super().__init__(config, store)
        self.interactive_maps = interactive_maps
        self.task_name = task_name
        self.semagentic_version = semagentic_version
        self.voice = voice
        self.calls = Calls(self) if voice else None
        self.content = ContentRequests()

    def _session(self, account, headers):
        return _json(200, {
            "account": account, "task_name": self.task_name, "semagentic_version": self.semagentic_version,
            "capabilities": {
                "images": True, "interactive_maps": self.interactive_maps,
                **({"voice": self.voice} if self.voice else {}),
            },
        }, headers)

    def _content_owner(self, environ, key):
        chat, _ = self._visitor_chat(environ, self._identity(environ))
        if not chat or not self.store.owns_content(chat, key):
            raise HttpError(404, "Map unavailable.", "not_found")
        return chat

    def _session_cookie(self, token):
        return ("Set-Cookie", f"semagentic_session={token}; Path={self.prefix}/; "
                f"Max-Age={SESSION_SECONDS if token else 0}; Secure; HttpOnly; SameSite=Strict")

    def _check_signin(self, account):
        if self.require_signin and not account:
            raise HttpError(403, "Open your visitor sign-in link to start this chat.", "signin_required")

    def _identity(self, environ):
        token = _cookie_value(environ.get("HTTP_COOKIE", ""), "semagentic_session")
        account = self.store.account(token) if token else ""
        self._check_signin(account)
        if token and not account:
            raise HttpError(403, "This session has ended. Reload the page.", "identity_expired")
        return Identity(account)

    def _get_chat(self, environ):
        answer = super()._get_chat(environ, activity=lambda chat: self.store.activity.get(chat, ("", "")))
        # A session can be revoked while the request waits for a reply.
        self._identity(environ)
        return answer

    def _visitor_image(self, environ, message_id):
        chat, _ = self._visitor_chat(environ, self._identity(environ))
        if not chat:
            raise HttpError(404, "nothing here", "not_found")
        return super()._visitor_image(environ, message_id)

    def _route(self, environ):
        path = environ["PATH_INFO"].removeprefix(self.prefix + "/api/")
        method = environ["REQUEST_METHOD"]
        if path == "relay/activity" and method == "POST" and environ.get("semagentic.private"):
            self._check_token(environ)
            body = _body(environ)
            chat, marker, text = body.get("chat"), body.get("in_reply_to"), body.get("text")
            if (not isinstance(chat, str) or not self.store.chat_exists(chat)
                    or not isinstance(marker, str) or not _MESSAGE_ID.fullmatch(marker)
                    or not isinstance(text, str)):
                raise HttpError(400, "Invalid chat activity.", "bad_activity")
            self.store.set_activity(chat, int(marker), text)
            return _json(200, {"version": PROTOCOL_VERSION})
        content = self.interactive_maps and (path == "relay/content" or path.startswith("visitor/content/"))
        call = self.calls and path == "visitor/call"
        if path == "visitor/session" or content or call:
            if protocol_major(environ.get(VERSION_HEADER, "")) != protocol_major(PROTOCOL_VERSION):
                raise HttpError(400, "Incompatible chat version.", "incompatible_version")
        if call and method == "POST":
            self.store.delete_old_now_and_then()
            chat, headers = self._prepare_message(environ)
            if chat in self.calls.active:
                raise HttpError(409, "This chat already has a call open.", "call_open")
            return _json(200, {}, headers)
        if content:
            if path == "relay/content":
                self._check_token(environ)
                if method == "GET":
                    return _json(200, self.content.take())
                if method == "POST":
                    self.content.complete(_body(environ, MAX_REPLY_BODY_BYTES))
                    return _json(200, {})
            route = re.fullmatch(r"visitor/content/(m_[0-9a-f]{32})"
                                 r"(?:/tiles/((?:streets|dark|satellite)/[0-9]{1,2}/[0-9]{1,7}/[0-9]{1,7}))?", path)
            if method != "GET" or not route:
                raise HttpError(404, "Map unavailable.", "not_found")
            key, tile = route.groups("")
            self.store.delete_old_now_and_then()
            owner = self._content_owner(environ, key)
            result = self.content.load(owner, key, tile=tile)
            # A chat can end, or its account be revoked, during a slow read.
            if self._content_owner(environ, key) != owner:
                raise HttpError(404, "Map unavailable.", "not_found")
            failure = result.get("failure")
            if failure == "access":
                raise HttpError(503, "Mapbox denied access. Ask the admin to check MAPBOX_API_KEY "
                                "and its map permissions.", "map_access")
            if failure == "limit":
                raise HttpError(429, "Mapbox request limit reached. Try again shortly.", "map_limit")
            if failure:
                raise HttpError(503, "Could not load the Mapbox data. Try again or ask for a static map.", "map_read")
            return _json(200, result)
        if environ["PATH_INFO"] == self.prefix + "/api/visitor/session" and environ.get(VERSION_HEADER):
            old = _cookie_value(environ.get("HTTP_COOKIE", ""), "semagentic_session")
            if environ["REQUEST_METHOD"] == "GET":
                account = self.store.account(old) if old else ""
                self._check_signin(account)
                return self._session(account, [self._session_cookie("")] if old and not account else [])
            if environ["REQUEST_METHOD"] == "POST":
                code = _body(environ, 512).get("code")
                if not isinstance(code, str):
                    raise HttpError(400, "A sign-in code is required.", "signin_code")
                token = self.store.redeem(code, remote=environ.get("semagentic.remote", False)) if code else ""
                if old:
                    self.store.revoke(old)
                # A change of account ends the old chat, including any outstanding memory binding.
                identity = Identity(self.store.account(token)) if token else Identity()
                _, headers = self._visitor_chat(environ, identity)
                headers.append(self._session_cookie(token))
                return self._session(identity.account, headers)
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
    def parse_request(self):
        if not super().parse_request():
            return False
        calls = getattr(self.server, "calls", None)
        if not calls or self.command != "GET" or self.headers.get("Upgrade", "").lower() != "websocket":
            return True
        try:
            if self.server.role == "relay":
                calls.attach(self)
            else:
                calls.visit(self, public=self.server.role == "public")
        except (HttpError, OSError):
            pass  # Refused or disconnected. Finish without entering WSGI.
        return False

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
    """The public tunnel exposes only the Chat viewer and visitor API."""
    prefix = app.prefix

    def visitor(env, respond):
        # WSGI may append Content-Length to the header list for this response.
        headers = [
            ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"),
            ("X-Content-Type-Options", "nosniff"),
        ]
        path = env["PATH_INFO"]
        origin = env.get("HTTP_ORIGIN")
        expected = app.public
        if not expected or "https://" + env.get("HTTP_HOST", "") != expected or (origin and origin != expected):
            respond("403 Forbidden", headers)
            return []
        if env["REQUEST_METHOD"] == "POST" and origin != expected:
            respond("403 Forbidden", headers)
            return []
        if env["REQUEST_METHOD"] == "GET" and path == "/" and app.permanent:
            respond("303 See Other", [*headers, ("Location", prefix + "/")])
            return []
        if env["REQUEST_METHOD"] == "GET" and path.startswith(prefix) and path[len(prefix):] in FILES:
            body, mime, policy = asset(path[len(prefix):])
            respond("200 OK", [("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                               ("Content-Type", mime), *policy])
            return [body]
        if not path.startswith(prefix + "/api/visitor/"):
            respond("404 Not Found", headers)
            return []
        # Only the public socket accepts remote sign-in codes.
        env["semagentic.remote"] = True
        # cloudflared sets the last hop.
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
        env["semagentic.private"] = True
        env["HTTP_AUTHORIZATION"] = "Bearer " + token
        return app(env, respond)

    return relay


def _login(store, command):
    if "revoke" in command:
        store.revoke_account(command["revoke"])
    else:
        store.issue(command["account"], command["code"], remote=command["remote"], link_hours=command["link_hours"])


def main():
    options = json.loads(sys.stdin.readline())
    store = BuiltinStore("/data/chats.sqlite3")
    if "login" in options:
        _login(store, options["login"])
        return
    app = BuiltinServer(Config(database=store.path, prefix=options["prefix"]), store,
                        interactive_maps=options.get("interactive_maps", False), task_name=options.get("task_name", ""),
                        voice=options.get("voice"), semagentic_version=options.get("semagentic_version", ""))
    app.require_signin = options["require_signin"]
    store.configure_memory(options.get("memory_revision", ""), options.get("consent_message", ""))
    with (_Server("/links/relay.sock", _Handler) as relay,
          _Server("/links/visitor.sock", _Handler) as visitor,
          _Server("/links/public.sock", _Handler) as public):
        relay.set_app(relay_app(app))
        visitor.set_app(preview_app(app))
        public.set_app(public_app(app))
        for server, role in ((relay, "relay"), (visitor, "visitor"), (public, "public")):
            server.calls, server.role = app.calls, role
            threading.Thread(target=server.serve_forever, daemon=True).start()
        print("ready", flush=True)
        # EOF also stops the container if the project exits unexpectedly.
        for line in sys.stdin:
            command = json.loads(line)
            if "origin" in command:
                app.permanent = command.get("permanent", False)
                app.public = command["origin"]
            else:
                _login(store, command)
            print("ready", flush=True)
