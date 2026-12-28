"""A ready-made chat server for Semagentic's chat server channel.

Semagentic manages it in a container or a store runs it on its website.
The website ZIP embeds the protocol version here so it can run with
Python's standard library alone.
"""

from semagentic import CHAT_PROTOCOL_VERSION as PROTOCOL_VERSION

__all__ = ["PROTOCOL_VERSION"]
