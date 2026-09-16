"""The session file, as the squid helpers read it.

The supervisor writes ``sessions.json`` when it starts a node run and rewrites
it when the run ends; this reads it back. The two are deliberately joined by a
file and not by a socket: a helper is a short-lived process squid may restart at
any time, and a file is the one thing that survives that without either side
holding a connection open.

Re-reading on mtime is what keeps ``squid -k reconfigure`` out of the node
start path. A graph run registers a session per node, so a reconfigure per node
would put a proxy restart in the middle of every scheduling decision.
"""

from __future__ import annotations

import hmac
import json
import os
from typing import Dict, List, Optional

from semagentic.egress import host_allowed

DEFAULT_PATH = "/etc/squid/sessions.json"


class SessionFile:
    """A view of ``sessions.json`` that notices when it changes."""

    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        self._allow: List[str] = []
        self._sessions: Dict[str, dict] = {}
        self._stamp: Optional[tuple] = None

    # -- reading -----------------------------------------------------------

    def _stat(self) -> Optional[tuple]:
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def refresh(self) -> None:
        """Re-read if the file has changed since the last look.

        A file that cannot be read leaves the previous contents standing and
        does not record a stamp, so the next call tries again. The supervisor
        writes this atomically, so a parse failure means a file that is wrong
        rather than one caught half-written — but a helper that emptied its own
        session table on a transient error would refuse every live session,
        which is a worse failure than answering from a copy one moment old.
        """
        stamp = self._stat()
        if stamp is None:
            self._allow = []
            self._sessions = {}
            self._stamp = None
            return
        if stamp == self._stamp:
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        allow = data.get("allow") if isinstance(data, dict) else None
        sessions = data.get("sessions") if isinstance(data, dict) else None
        self._allow = [str(a) for a in allow] if isinstance(allow, list) else []
        self._sessions = sessions if isinstance(sessions, dict) else {}
        self._stamp = stamp

    # -- the two questions squid asks --------------------------------------

    def authenticate(self, session_id: str, token: str) -> bool:
        """Whether this login is a live session presenting its own token."""
        self.refresh()
        entry = self._sessions.get(session_id)
        if not isinstance(entry, dict):
            return False
        known = entry.get("token")
        if not isinstance(known, str) or not known or not token:
            return False
        # Constant-time, so how long the refusal takes does not report how much
        # of the token was right.
        return hmac.compare_digest(known, token)

    def allows(self, session_id: str, host: str) -> bool:
        """Whether this live session may reach ``host`` under its allowlist.

        A session that is not in the file is refused rather than allowed: it has
        either ended or never existed, and both are cases where nothing should
        be leaving on its behalf.
        """
        self.refresh()
        entry = self._sessions.get(session_id)
        if not isinstance(entry, dict):
            return False
        own_allow = entry.get("allow")
        allow = [str(a) for a in own_allow] if isinstance(own_allow, list) else self._allow
        return host_allowed(host, allow)
