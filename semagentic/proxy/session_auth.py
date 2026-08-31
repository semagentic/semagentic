"""Squid basic-auth helper: is this login a live session?

Squid writes one ``username password`` line per request and reads back ``OK``
or ``ERR``. The username is a session id and the password is that session's
proxy token — a credential minted per node run and distinct from the gateway
session token, so a sandbox that reads its own ``HTTPS_PROXY`` learns nothing it
can spend on the gateway.

This answers only *who is this?*. What that session may reach is the other
helper's question, asked separately on every request, which is what makes a
revoked session stop passing even while squid still has its credentials cached.
"""

from __future__ import annotations

import sys
from urllib.parse import unquote

from semagentic.proxy.sessions import DEFAULT_PATH, SessionFile


def answer(line: str, sessions: SessionFile) -> str:
    fields = line.split()
    if len(fields) < 2:
        return "ERR"
    session_id, token = unquote(fields[0]), unquote(fields[1])
    return "OK" if sessions.authenticate(session_id, token) else "ERR"


def main(path: str = DEFAULT_PATH) -> int:
    sessions = SessionFile(path)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        sys.stdout.write(answer(line, sessions) + "\n")
        # Squid blocks on this answer, so an unflushed line is a stalled proxy.
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PATH))
