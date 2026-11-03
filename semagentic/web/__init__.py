"""The browser client: the workflow editor, and the table that serves it.

``index.html`` and ``app.css`` are the page, and its scripts are the whole of
its behaviour — among them ``icons.js`` is the icon sprite, ``markdown.js``
renders a model's answer, ``messages.js`` says what is wrong in the editor's
own terms, ``voice.js`` and ``voice-worklet.js`` are the microphone and speaker of a voice
call, ``workflow.js`` is the workflow being authored and every panel that
draws it, and ``app.js`` is the connection to the supervisor and the one tab
that uses it. :mod:`~semagentic.web.dashboard` is what turns a request path
into one of them. They live together because the route table is a list of
exactly these files and nothing else.

No build step, and no dependency at run time: the page is plain HTML, CSS and
JavaScript, for the same reason the supervisor that serves it has no
third-party dependency of its own. The two font files and the icon sprite are
vendored here for that reason as well — a page served from loopback that
fetches its own typeface from a CDN needs the internet to finish drawing itself,
and tells that CDN whenever this tool is opened.
"""
