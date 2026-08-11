"""The runtime's link to the tool gateway.

The runtime advertises credentialed tools and calls them, but must never be
able to *run* one: those tools read the user's secrets, and the architecture
puts that read in the gateway process alone (architecture §1.2, §4.2). This
module is the entire vocabulary the runtime has for the gateway -- an interface
and a process-wide binding -- and it deliberately contains no way to reach the
gateway's implementation.

Three properties here are load-bearing:

* **``semagentic.runtime`` imports nothing from ``semagentic.gateway``.** The
  runtime package is what ships inside the sandbox image once it is
  containerized; an import edge would put the gateway's code, and the keychain
  reads inside it, in there with it. The concrete link lives on the other side
  of the boundary and is handed in.

* **:class:`GatewayLink` has no ``close``.** The runtime does not own the
  gateway's lifetime. The supervisor starts it, holds it across sessions, and
  stops it. A runtime that could close the gateway would be a runtime that
  could deny every later session its credentialed tools.

* **The binding is process-wide.** A runtime process talks to exactly one
  gateway, so a single binding is a faithful model of the deployment rather
  than a convenience. It exists because provider modules are module-level
  singletons with no constructor to inject into; everything that *has* a
  constructor -- :class:`~semagentic.runtime.agent.Agent` above all -- takes
  the link as an argument instead, so its dependency stays visible.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

from .errors import GatewayLinkError
from .types import ToolResultContent


class GatewayLink(ABC):
    """How the runtime reaches the tool gateway.

    Exactly three capabilities, because the runtime needs exactly three things
    from the gateway: the catalog to show the model, a way to invoke one
    credentialed tool, and a way to make an outbound HTTP request without
    holding the key that authorizes it.
    """

    @abstractmethod
    def describe(self, rid: int) -> List[dict]:
        """Wire rows describing the credentialed tools the gateway serves.

        Descriptions cross the boundary; the implementations that read the
        keychain do not. See
        :class:`~semagentic.runtime.gateway_catalog.GatewayToolCatalog`.

        ``rid`` is the turn this call belongs to and is always given. A default
        would put an arbitrary turn on every entry that forgot to pass one,
        which is worse than no turn at all: the log would read as if the work
        happened somewhere it did not.
        """
        raise NotImplementedError

    @abstractmethod
    def invoke(self, rid: int, tool_name: str, input_dict: dict) -> ToolResultContent:
        """Run one credentialed tool, in the gateway's process."""
        raise NotImplementedError

    @abstractmethod
    def http_request(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[dict] = None,
        timeout: float = 60.0,
        rid: int,
    ) -> Tuple[Dict[str, str], str]:
        """Make one outbound HTTP request through the gateway's egress policy.

        Returns ``(response_headers, response_body)``. The provider API key is
        injected on the far side (architecture §4.4), so it never exists in
        this process.
        """
        raise NotImplementedError


# -- the process-wide binding ----------------------------------------------

_BOUND: Optional[GatewayLink] = None


def bind(link: GatewayLink) -> None:
    """Name the gateway this runtime process talks to.

    Called once, by whoever starts the runtime -- never by the agent loop, a
    provider, or a tool. Rebinding replaces the link rather than failing, so a
    session that ends and another that begins do not need process restarts.
    """
    global _BOUND
    _BOUND = link


def unbind() -> None:
    """Forget the bound gateway.

    Called when a session ends. It does not stop the gateway: this end never
    owned it.
    """
    global _BOUND
    _BOUND = None


def current() -> GatewayLink:
    """The bound gateway, or raise.

    Unbound is unrecoverable rather than a fallback. A runtime that cannot
    reach its gateway has no credentialed tools and no route to the model, so
    "carry on without one" is not a degraded mode -- it is a session that looks
    healthy while being unable to do anything.
    """
    if _BOUND is None:
        raise GatewayLinkError(
            "this runtime process has no gateway link bound; it was started "
            "without being told where its tool gateway is"
        )
    return _BOUND
