"""Per-user memory for the Chat server channel (docs/design/memory.md).

Each user's memory is a folder of Markdown files under the project's
``.semagentic/memory/``: a profile, one file per fact, and an index
built during compaction. Root and the gateway read and write it. It is never
mounted in a container, and this package is not in the runtime image.
"""
