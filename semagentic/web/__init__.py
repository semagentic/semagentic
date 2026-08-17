"""The browser dashboard: the page, and the table that serves it.

``index.html``, ``app.css`` and ``app.js`` are the client the supervisor serves
on its own port, and :mod:`~semagentic.web.dashboard` is what turns a request
path into one of them. They live together because the route table is a list of
exactly these files and nothing else.

No build step, and no dependency: the page is plain HTML, CSS and JavaScript,
for the same reason the supervisor that serves it has no third-party
dependency of its own.
"""
