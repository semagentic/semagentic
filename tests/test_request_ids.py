"""The rid: one number per request that comes in from outside, never reused."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.root.request_ids import RequestIds  # noqa: E402


def test_rids_count_up_from_one(tmp_path):
    ids = RequestIds(tmp_path / "request_id")
    assert [ids.next(), ids.next(), ids.next()] == [1, 2, 3]


def test_a_restarted_server_carries_on_from_the_last_rid(tmp_path):
    """A conversation's log outlives the server, so a rid must not be handed out twice."""
    path = tmp_path / "request_id"
    first = RequestIds(path)
    first.next()
    first.next()

    assert RequestIds(path).next() == 3


def test_an_unreadable_file_starts_the_count_again(tmp_path):
    path = tmp_path / "request_id"
    path.write_text("not a number", encoding="utf-8")
    assert RequestIds(path).next() == 1


class _Connection:
    """Just enough of a transport to be bound, displaced and written to."""

    def __init__(self):
        self.sent = []
        self.stamp = None

    def send(self, payload):
        self.sent.append(payload)

    def interrupt(self):
        pass

    def close(self):
        pass


def _dispatcher():
    from types import SimpleNamespace

    from semagentic.supervisor.dispatcher import Dispatcher

    count = iter(range(100, 200))
    return Dispatcher(SimpleNamespace(gateway=None), mint_rid=lambda: next(count))


def test_a_reply_carries_the_id_of_the_request_it_answers():
    dispatcher = _dispatcher()
    page = _Connection()
    dispatcher._bind(page)
    request = {"id": 5, "method": "list_jobs"}
    page.stamp(request)

    dispatcher.send_result(request["rid"], {})

    assert request["rid"] == 100
    assert page.sent[-1]["id"] == 5 and page.sent[-1]["rid"] == 100


def test_a_new_connection_is_not_answered_under_the_last_ones_ids():
    """A reloaded page counts its ids from 1 again.

    A result still owed to the page that left would otherwise arrive under an
    id the new page has given to a different request.
    """
    dispatcher = _dispatcher()
    old = _Connection()
    dispatcher._bind(old)
    request = {"id": 1, "method": "run_turn"}
    old.stamp(request)

    reloaded = _Connection()
    dispatcher._bind(reloaded)
    dispatcher.send_result(request["rid"], {})

    assert "id" not in reloaded.sent[-1]
