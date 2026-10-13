"""MCP servers: the configuration, the client, and what a session may call.

An MCP server is a third party's tool server, reached over HTTP. The modules
here run in different processes, and each process imports only the ones that
are its own::

    spec.py     what a server's configuration may say, tool naming, and the
                tool-list fingerprint. Root, the supervisors and the gateway.
    client.py   the protocol client. The gateway.
    tools.py    one session's grant, and MCP calls made under it. The gateway.
    store.py    each server's configuration and approved tools, on disk. Root.
    admin.py    a client's requests: configure, review, approve. Root.

This file imports none of them. Importing the package must not bring the
gateway's modules into root, or root's into the gateway.
"""
