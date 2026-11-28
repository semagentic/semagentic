"""A ready-made chat service for Semagentic's chat server channel.

A store runs it on its own website. It keeps visitors' messages and the
workflow's replies in one SQLite file, hands the messages to the Semagentic
relay, and shows each visitor their own chat. It uses Python's standard
library only, and imports nothing from Semagentic: the two meet only through
the protocol in ``docs/design/chat-server.md``.
"""
