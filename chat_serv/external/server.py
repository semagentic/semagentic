"""Run the chat server, or make its chat server token or identity secret.

    python -m chat_serv serve --database chats.sqlite3 --port 8080 --public-url https://shop.example
    python -m chat_serv serve --database chats.sqlite3 --port 8090 --demo
    python -m chat_serv make-token --database chats.sqlite3
    python -m chat_serv make-identity-secret --database chats.sqlite3

``serve`` listens on plain HTTP. Put it behind the site's web server, which
answers on HTTPS and passes ``/chat/`` on to it, and give that HTTPS address
as ``--public-url``. To try it on one's own machine, ``--demo`` alone starts a
Cloudflare quick tunnel instead, whose address the chat server uses. ``serve``
makes the chat server token the first time, and ``make-token`` makes a new one.
``make-identity-secret`` makes the secret the store's server signs its
sign-in notes with.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from ..core.app import MAX_WAIT_SECONDS, ChatServer, Config as ServerConfig, _Answer, _method, check_public_url
from ..core.store import Store
from ..sharing.tunnel import TunnelError, open_tunnel
from .demo import demo_page


@dataclass(frozen=True)
class Config(ServerConfig):
    # Whether ``demo`` serves a page with the bubble on it, for trying the chat server.
    demo: bool = False
    # The HTTPS address the chat server is reached at from outside, through the
    # site's web server or a tunnel, such as ``https://shop.example``. The
    # chat server listens behind it and cannot find it out. Empty when not given.
    public_url: str = ""


class ExternalServer(ChatServer):
    """The common protocol plus the site's browser script and optional test page."""

    def __init__(self, config: Config):
        super().__init__(config)
        # What a Semagentic install is given as the chat server address, or empty
        # until the public address is known.
        self.server_address = ""
        if config.public_url:
            self.set_public_url(config.public_url)

    def set_public_url(self, url: str) -> None:
        """Take the HTTPS address the chat server is reached at, once it is known: from the start, or from a tunnel."""
        self.server_address = check_public_url(url) + self.prefix + "/api"

    def _route(self, environ: dict) -> _Answer:
        path = environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", "")
        if path == self.prefix + "/semagentic-chat.js":
            _method(environ.get("REQUEST_METHOD", "GET"), "GET")
            body = (Path(__file__).resolve().parents[1] / "shared" / "semagentic-chat.js").read_bytes()
            mime = "text/javascript"
        elif self.config.demo and path == self.prefix + "/demo":
            _method(environ.get("REQUEST_METHOD", "GET"), "GET")
            body = demo_page(self.server_address)
            mime = "text/html"
        else:
            return super()._route(environ)
        return _Answer(200, body, mime + "; charset=utf-8", [("Cache-Control", "max-age=300")])


def make_app(config: Config) -> ExternalServer:
    """Create the WSGI application for a website."""
    return ExternalServer(config)


class _ThreadingServer(ThreadingMixIn, WSGIServer):
    """One thread per request, so a request held open does not hold up the others."""

    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    """Logs nothing per request: the relay and every open chat ask every few seconds."""

    def log_request(self, code="-", size="-") -> None:
        if str(code).startswith("5"):
            super().log_request(code, size)


def _say_server_address(public: str, prefix: str) -> None:
    """Print the chat server address a Semagentic install is given, or what is missing to make it."""
    if public:
        path = "/" + prefix.strip("/") if prefix.strip("/") else ""
        print(f"Enter {public}{path}/api as the chat server address in Workflow > Channels > Chat server.",
              file=sys.stderr)
    else:
        print("No chat server address yet: give --public-url, the HTTPS address the chat server is reached at.",
              file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m chat_serv", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    token = commands.add_parser("make-token", help="make a new chat server token; the old one stops working")
    token.add_argument("--database", required=True, help="the SQLite file that holds the chats")
    token.add_argument("--prefix", default="/chat",
                       help="where the chat server is on the site, as serve is told (default /chat)")
    token.add_argument("--public-url", default="",
                       help="the HTTPS address the chat server is reached at, as serve is told")

    identity = commands.add_parser(
        "make-identity-secret",
        help="make a new secret for the store's sign-in notes; notes signed with the old one are refused")
    identity.add_argument("--database", required=True, help="the SQLite file that holds the chats")

    serve = commands.add_parser("serve", help="run the chat server")
    serve.add_argument("--database", required=True, help="the SQLite file that holds the chats")
    serve.add_argument("--host", default="127.0.0.1", help="the address to listen on (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8080, help="the port to listen on (default 8080)")
    serve.add_argument("--prefix", default="/chat", help="where the chat server is on the site (default /chat)")
    serve.add_argument("--max-wait", type=int, default=MAX_WAIT_SECONDS,
                       help=f"longest a request for new messages is held open, 0 to {MAX_WAIT_SECONDS} seconds")
    serve.add_argument("--retention-days", type=int, default=30, help="how many days chats are kept (default 30)")
    serve.add_argument("--messages-per-minute", type=int, default=10,
                       help="how many messages one visitor may send in a minute (default 10)")
    serve.add_argument("--trust-forwarded-for", action="store_true",
                       help="take a visitor's address from X-Forwarded-For, as a reverse proxy in front writes it")
    serve.add_argument("--demo", action="store_true",
                       help="serve a page with the bubble on it, at PREFIX/demo; without --public-url, also start "
                            "a Cloudflare quick tunnel and use its address")
    serve.add_argument("--public-url", default="",
                       help="the HTTPS address the chat server is reached at, through the site's web server, "
                            "such as https://shop.example; the chat server address is made from it")
    serve.add_argument("--cloudflared", default="",
                       help="the cloudflared program --demo runs for its tunnel (default: the one on PATH)")
    args = parser.parse_args(argv)

    if args.command == "make-identity-secret":
        print(Store(args.database).make_identity_secret())
        print("Give this to the store's server, which signs its sign-in notes with it.", file=sys.stderr)
        return 0

    try:
        public = check_public_url(args.public_url) if args.public_url else ""
    except ValueError as e:
        parser.error(f"--public-url: {e}")

    if args.command == "make-token":
        print(Store(args.database).make_token())
        print("Enter this as CHAT_SERVER_TOKEN in Semagentic's Manage secrets. It is not shown again.", file=sys.stderr)
        _say_server_address(public, args.prefix)
        return 0

    if not 0 <= args.max_wait <= MAX_WAIT_SECONDS:
        parser.error(f"--max-wait must be from 0 to {MAX_WAIT_SECONDS}")
    if args.retention_days < 1 or args.messages_per_minute < 1:
        parser.error("--retention-days and --messages-per-minute must be at least 1")
    app = make_app(Config(
        database=args.database,
        prefix=args.prefix,
        max_wait=args.max_wait,
        retention_days=args.retention_days,
        messages_per_minute=args.messages_per_minute,
        trust_forwarded_for=args.trust_forwarded_for,
        demo=args.demo,
        public_url=public,
    ))
    with make_server(args.host, args.port, app, server_class=_ThreadingServer, handler_class=_QuietHandler) as server:
        tunnel = None
        try:
            if args.demo and not public:
                print("starting a Cloudflare quick tunnel to this chat server...", file=sys.stderr)
                tunnel = open_tunnel(server.server_address[1], args.cloudflared)
                public = check_public_url(tunnel.url)
                app.set_public_url(public)
        except TunnelError as e:
            print(f"could not start the tunnel: {e}", file=sys.stderr)
            return 1
        # Made here when there is none, so trying the chat server is one command.
        # It is stored hashed and so shown only now, which is why it is made
        # only once nothing else can stop the start; make-token makes a new one.
        token = None if app.store.has_token() else app.store.make_token()
        try:
            print(f"chat server listening on http://{args.host}:{server.server_address[1]}{app.prefix}/", file=sys.stderr)
            if token:
                print(f"chat server token: {token}", file=sys.stderr)
                print("  Enter it as CHAT_SERVER_TOKEN in Semagentic's Manage secrets. It is not shown again.",
                      file=sys.stderr)
            else:
                print("chat server token: made before, and not shown again; make-token makes a new one",
                      file=sys.stderr)
            _say_server_address(public, app.prefix)
            if args.demo:
                print(f"demo page: {public}{app.prefix}/demo", file=sys.stderr)
            if tunnel:
                print("  The tunnel's address changes each time the chat server starts. While it runs, anyone "
                      "with the address can reach the demo page and chat.", file=sys.stderr)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if tunnel:
                tunnel.close()
    return 0
