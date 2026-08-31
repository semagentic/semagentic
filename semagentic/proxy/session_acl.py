"""Squid external ACL helper: may this session reach this host?

Squid writes one ``login host`` line per request — ``%LOGIN %>rd``, the
authenticated session id and the destination taken from the request without a
DNS lookup — and reads back ``OK`` or ``ERR``. For a ``CONNECT`` this is the
host in the CONNECT line, which is all a proxy that does not terminate TLS ever
sees, and all the allowlist is written against.

Asked on every request, with squid's own caching turned off in the config, so a
session whose run has ended stops passing as soon as the supervisor rewrites the
file. That is the revocation path: there is no reconfigure and no restart.
"""

from __future__ import annotations

import sys
from urllib.parse import unquote

from semagentic.proxy.sessions import DEFAULT_PATH, SessionFile


def answer(line: str, sessions: SessionFile) -> str:
    fields = line.split()
    if len(fields) < 2:
        return "ERR"
    session_id, host = unquote(fields[0]), unquote(fields[1])
    return "OK" if sessions.allows(session_id, host) else "ERR"


def main(path: str = DEFAULT_PATH) -> int:
    sessions = SessionFile(path)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        sys.stdout.write(answer(line, sessions) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PATH))
