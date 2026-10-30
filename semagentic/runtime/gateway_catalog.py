"""Descriptors for the credentialed tools the gateway serves.

The runtime has to advertise credentialed tools to the model and gate them
under ``ask`` mode, but it must never execute one: those tools read the user's
secrets, and the architecture puts that read in the gateway process alone
(architecture §1.2, §4.2).

So the runtime holds *descriptors* rather than ``Tool`` instances -- a name, a
description, a JSON schema, and two flags. A descriptor has no ``call`` to
reach by accident, and this module gives ``semagentic.runtime`` no import path
to ``semagentic.secrets``. The gateway worker is the authority on the catalog
and serves it over the same JSON-lines protocol that carries tool invocations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from .errors import EigenError, GatewayCatalogError, SecretStoreError
from .types import ToolDef


@dataclass(frozen=True)
class GatewayToolDescriptor:
    """One credentialed tool, as data the runtime can safely hold."""

    name: str
    description: str
    input_schema: Dict[str, Any] = field(default_factory=dict)
    requires_approval: bool = False
    parallelizable: bool = False
    # Whether the operator approved this tool before any session was offered
    # it, so ``ask`` mode runs it without asking again. ``plan`` mode still
    # refuses it when ``requires_approval`` is set: the approval was to use the
    # tool, not to let it change things while nothing may change.
    preapproved: bool = False

    @staticmethod
    def from_wire(row: Any) -> "GatewayToolDescriptor":
        if not isinstance(row, dict):
            raise GatewayCatalogError(
                f"gateway tool descriptor must be an object, got {type(row).__name__}", code="runtime.gateway_catalog.gateway_tool_descriptor_must"
            )

        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise GatewayCatalogError("gateway tool descriptor is missing a name", code="runtime.gateway_catalog.gateway_tool_descriptor_missing")

        description = row.get("description")
        if not isinstance(description, str) or not description:
            raise GatewayCatalogError(f"gateway tool {name!r} is missing a description", code="runtime.gateway_catalog.gateway_tool_missing_description")

        input_schema = row.get("input_schema")
        if not isinstance(input_schema, dict):
            raise GatewayCatalogError(f"gateway tool {name!r} is missing an input schema", code="runtime.gateway_catalog.gateway_tool_missing_input")

        return GatewayToolDescriptor(
            name=name,
            description=description,
            input_schema=input_schema,
            requires_approval=bool(row.get("requires_approval", False)),
            parallelizable=bool(row.get("parallelizable", False)),
            preapproved=bool(row.get("preapproved", False)),
        )

    def to_def(self) -> ToolDef:
        return ToolDef(name=self.name, description=self.description, input_schema=self.input_schema)


class GatewayToolCatalog:
    """The credentialed tools a session may call.

    Mirrors the slice of ``ToolRegistry`` the agent loop actually uses for
    gateway tools -- ``names``, ``defs``, and the approval predicate -- and
    deliberately stops there. There is no ``call``/``call_multimodal``, because
    in this process there is nothing to call.
    """

    def __init__(self, descriptors: Iterable[GatewayToolDescriptor]):
        tools: Dict[str, GatewayToolDescriptor] = {}
        for descriptor in descriptors:
            tools[descriptor.name] = descriptor
        if not tools:
            raise GatewayCatalogError(
                "the gateway offered no credentialed tools; an empty catalog is "
                "not a valid session state", code="runtime.gateway_catalog.gateway_offered_no_credentialed"
            )
        self._tools = tools

    @staticmethod
    def from_wire(rows: Any) -> "GatewayToolCatalog":
        if not isinstance(rows, list):
            raise GatewayCatalogError(
                f"gateway tool catalog must be a list, got {type(rows).__name__}", code="runtime.gateway_catalog.gateway_tool_catalog_must"
            )
        return GatewayToolCatalog(GatewayToolDescriptor.from_wire(row) for row in rows)

    @staticmethod
    def fetch(link: Any, rid: int) -> "GatewayToolCatalog":
        """Ask the gateway which credentialed tools it serves.

        ``link`` is anything exposing ``describe()`` -- a
        :class:`~semagentic.runtime.gateway_link.GatewayLink` in production, a
        stub in tests. Every failure path ends in an exception: there is no
        empty-catalog fallback, by design.
        """
        try:
            rows = link.describe(rid)
        except SecretStoreError:
            # Carries its own fatal wire code and its own actionable message
            # ("your keychain is unreachable"); wrapping it would bury both.
            # Deliberately narrow: a GatewayClientError is a transport failure
            # and *should* be wrapped as a catalog failure below.
            raise
        except EigenError as e:
            # A known transport failure means the session cannot start, which
            # GatewayCatalogError already says. An *unknown* error is not
            # translated — it propagates to the fatal boundary as itself.
            raise GatewayCatalogError(f"cannot reach the tool gateway: {e}", code="runtime.gateway_catalog.cannot_reach_tool_gateway") from e
        return GatewayToolCatalog.from_wire(rows)

    def has(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Optional[GatewayToolDescriptor]:
        return self._tools.get(name)

    def names(
        self, allowed: Optional[List[str]] = None, disallowed: Optional[List[str]] = None
    ) -> List[str]:
        """The credentialed tools a caller under these grants has.

        Derived from :meth:`defs` for the reason the registry's is: the list a
        node is told it has is the list it is given.
        """
        return [d.name for d in self.defs(allowed, disallowed)]

    def defs(
        self,
        allowed: Optional[List[str]] = None,
        disallowed: Optional[List[str]] = None,
    ) -> List[ToolDef]:
        out = []
        for name, descriptor in self._tools.items():
            if allowed is not None and name not in allowed:
                continue
            if disallowed is not None and name in disallowed:
                continue
            out.append(descriptor.to_def())
        return out

    def preapproved(self, name: str) -> bool:
        """Whether ``name`` was approved before the session, so ``ask`` mode does not ask."""
        descriptor = self._tools.get(name)
        return bool(descriptor is not None and descriptor.preapproved)

    def requires_approval(self, name: str, input: dict) -> bool:
        """Whether ``name`` needs user approval under ``ask`` mode.

        Descriptors carry a static flag where ``Tool.requires_approval`` is
        input-dependent. Deciding per-input needs the tool's own logic, which
        lives in the gateway; a credentialed tool that needs that belongs
        behind the gateway's approval round-trip (architecture §7.5) rather
        than behind a predicate re-implemented here. ``input`` is accepted so
        the call shape matches the workspace-tool path.
        """
        descriptor = self._tools.get(name)
        return bool(descriptor is not None and descriptor.requires_approval)
