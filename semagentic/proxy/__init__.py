"""The egress proxy's side of the boundary: what squid asks, answered in Python.

Squid enforces; these modules decide. It knows how to authenticate a request and
how to refuse one, but nothing about sessions or allowlists, so it is configured
to ask two helpers — one for *who is this?*, one for *may this install reach
that host?* — and both answer out of a file the supervisor writes.

Keeping the decision here rather than in ``squid.conf`` is what lets a node run
register without a ``squid -k reconfigure``: the helpers re-read the file when
it changes.

Nothing here is imported by the supervisor or the gateway. The whole directory
is copied into the proxy image and run there.
"""
