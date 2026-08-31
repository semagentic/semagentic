"""The egress proxy: what it decides, and what it hands squid to decide with.

The proxy answers *may this leave?* for every socket a sandbox opens, which is
the half the tool gateway cannot see (architecture §1.3). Squid enforces it;
the two helpers here decide it, out of a file the supervisor writes. These tests
cover that decision and the file's lifecycle. The parts that need a running
container are in ``test_egress_container.py``.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.egress import (  # noqa: E402
    host_allowed,
    host_matches,
    install_allowlist,
)
from semagentic.proxy import session_acl, session_auth  # noqa: E402
from semagentic.proxy.sessions import SessionFile  # noqa: E402


# -- the matcher the managed proxy uses -------------------------------------


def test_a_glob_covers_subdomains_and_not_the_domain_itself():
    """Worth pinning: a domain and its subdomains are two entries, not one."""
    assert host_matches("foo.example.com", "*.example.com")
    assert not host_matches("example.com", "*.example.com")


def test_matching_ignores_case_and_surrounding_space():
    assert host_matches("API.Example.COM", "  api.example.com  ")


def test_an_empty_allowlist_allows_everything():
    """The install default. Naming nothing narrows nothing."""
    assert host_allowed("anywhere.example", [])
    assert host_allowed("anywhere.example", None)


def test_a_non_empty_allowlist_refuses_what_it_does_not_name():
    assert host_allowed("api.anthropic.com", ["api.anthropic.com"])
    assert not host_allowed("evil.example", ["api.anthropic.com"])


# -- install allowlist -------------------------------------------------------


def test_install_allowlist_comes_from_the_proxy_setting(monkeypatch):
    monkeypatch.setenv("EGRESS_PROXY_ALLOWLIST", "API.Example.com, *.wikipedia.org")

    assert install_allowlist() == ["api.example.com", "*.wikipedia.org"]


# -- the file squid's helpers read ------------------------------------------


@pytest.fixture
def sessions(tmp_path):
    path = tmp_path / "sessions.json"

    def write(obj):
        tmp = path.with_suffix(".json.tmp")
        io.open(tmp, "w", encoding="utf-8", newline="\n").write(json.dumps(obj))
        os.replace(tmp, path)  # atomic, as the supervisor writes it

    write({
        "allow": ["api.example.com", "*.wikipedia.org"],
        "sessions": {"sid": {"token": "tok", "node": "researcher"}},
    })
    return SessionFile(str(path)), write


def test_a_live_session_presenting_its_own_token_authenticates(sessions):
    reader, _ = sessions
    assert session_auth.answer("sid tok", reader) == "OK"


def test_a_wrong_token_and_an_unknown_session_are_refused_alike(sessions):
    reader, _ = sessions
    assert session_auth.answer("sid wrong", reader) == "ERR"
    assert session_auth.answer("other tok", reader) == "ERR"


def test_a_malformed_helper_line_is_refused_rather_than_crashing(sessions):
    """A helper that dies takes the proxy's ability to answer with it."""
    reader, _ = sessions
    assert session_auth.answer("sid", reader) == "ERR"
    assert session_acl.answer("", reader) == "ERR"


def test_the_acl_answers_from_the_registered_allowlist(sessions):
    reader, _ = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"
    assert session_acl.answer("sid en.wikipedia.org", reader) == "OK"
    assert session_acl.answer("sid evil.example", reader) == "ERR"


def test_a_session_not_in_the_file_may_reach_nothing(sessions):
    """Ended or never registered are the same answer: nothing leaves for it."""
    reader, _ = sessions
    assert session_acl.answer("ghost api.example.com", reader) == "ERR"


def test_squids_url_encoding_is_decoded(sessions):
    reader, _ = sessions
    assert session_acl.answer("sid api%2Eexample%2Ecom", reader) == "OK"


def test_revocation_takes_effect_without_restarting_squid(sessions):
    """The property the whole arrangement rests on.

    A node run registers and revokes, and a graph run does that per node. If the
    helpers did not notice the file changing, every one of those would need a
    `squid -k reconfigure` in the middle of scheduling.
    """
    reader, write = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"

    write({"allow": ["api.example.com", "*.wikipedia.org"], "sessions": {}})

    assert session_acl.answer("sid api.example.com", reader) == "ERR"
    assert session_auth.answer("sid tok", reader) == "ERR"


def test_an_empty_registered_allowlist_may_reach_anything(sessions):
    """An empty list is the install default reaching the file unchanged."""
    reader, write = sessions
    write({"allow": [], "sessions": {"sid": {"token": "tok"}}})
    assert session_acl.answer("sid anywhere.example", reader) == "OK"


def test_a_missing_file_refuses_everything(tmp_path):
    """Before the supervisor has written one, no session exists to let out."""
    reader = SessionFile(str(tmp_path / "absent.json"))
    assert session_auth.answer("sid tok", reader) == "ERR"
    assert session_acl.answer("sid api.example.com", reader) == "ERR"


def test_an_unreadable_file_leaves_the_last_good_answer_standing(sessions):
    """Answering from a copy one moment old beats refusing every live session."""
    reader, _ = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"

    path = Path(reader.path)
    io.open(path, "w", encoding="utf-8", newline="\n").write("{not json")

    assert session_acl.answer("sid api.example.com", reader) == "OK"
