"""Search indexes over a task's source folders.

A task's sources are ``sources/<task>/``, mounted read-only in its sandbox. An
author may turn one folder under it into an index, which the task then searches
with the ``DocumentSearch`` tool. The index is one SQLite file per folder, kept in
the project's state folder and never mounted: the gateway answers the search.

Three processes use this package and none of them is a sandbox. Root splits the
files into chunks and writes the index (:mod:`.chunk`, :mod:`.store`). The
gateway searches it for a task (:mod:`.store`), and makes every embedding
request, for a build and for a search, because that spends the user's key
(:mod:`.embed`).
"""
