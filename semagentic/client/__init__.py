"""Client package: talking to a supervisor over whichever transport.

There is no terminal here. The client this project drives is the browser
dashboard the supervisor serves, and what it needs from Python is the protocol
below — which is also what a test, or any other program, needs to drive a
supervisor.
"""

from .client import SupervisorClient

__all__ = ["SupervisorClient"]
