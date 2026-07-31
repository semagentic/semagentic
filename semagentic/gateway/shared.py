"""Shared gateway process state across gateway clients and provider proxies."""

from __future__ import annotations

import subprocess
from typing import Optional

GATEWAY_WORKER_PROC: Optional[subprocess.Popen] = None
