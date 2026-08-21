"""The model ids this install has run, and the picker they are offered in.

A model id is typed, not picked: a client is built knowing a handful, and the
ones that matter most on a machine running its own server are exactly the ones
it cannot know. So the supervisor records what it was asked to run and hands the
list to whichever client connects next — the ids belong to the machine the
models run on, not to the tab that named one.

Noticed rather than authored, which is what keeps it out of
``memory/supervisor.json``: nothing reads it to decide anything, and losing it
costs a user one retyped id.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.supervisor.models import (  # noqa: E402
    LIMIT,
    forget_model,
    models_path,
    recent_models,
    remember_model,
)

from semagentic.supervisor.server import Supervisor  # noqa: E402

from support import declare_one_node  # noqa: E402
from test_supervisor_transport import (  # noqa: E402
    FakeBackend,
    FakeGateway,
    ScriptedTransport,
)


def _through_supervisor(*requests) -> list:
    """Serve these requests against a supervisor whose sandbox is a fake."""
    transport = ScriptedTransport(list(requests))
    Supervisor(
        FakeBackend(),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=FakeBackend,
    ).serve()
    return transport.sent


def test_an_install_that_has_run_nothing_offers_nothing():
    assert recent_models() == {"models": []}


def test_the_last_model_used_is_the_first_one_offered():
    """Most recent first, because that is the order a picker is read in."""
    remember_model("qwen3.5")
    remember_model("vllm/nvidia/Qwen3.6-35B-A3B-NVFP4")

    assert recent_models()["models"] == ["vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "qwen3.5"]


def test_using_a_model_again_moves_it_up_rather_than_repeating_it():
    remember_model("qwen3.5")
    remember_model("gpt-5.6-luna")
    remember_model("qwen3.5")

    assert recent_models()["models"] == ["qwen3.5", "gpt-5.6-luna"]


def test_the_list_is_capped_so_a_picker_stays_readable():
    for n in range(LIMIT + 5):
        remember_model(f"model-{n}")

    ids = recent_models()["models"]
    assert len(ids) == LIMIT
    assert ids[0] == f"model-{LIMIT + 4}"


def test_a_file_that_will_not_parse_offers_nothing_rather_than_failing():
    """A client that cannot be told what ran before offers less, not nothing.

    This is a convenience beside the supervisor's settings, so an unreadable one
    must not be a connection that will not come up.
    """
    models_path().parent.mkdir(parents=True, exist_ok=True)
    models_path().write_text("{oops", encoding="utf-8")

    assert recent_models() == {"models": []}

    # And the next run writes a good one over it.
    remember_model("qwen3.5")
    assert json.loads(models_path().read_text(encoding="utf-8"))["models"] == ["qwen3.5"]


def test_starting_a_session_records_the_model_it_ran_with():
    """Recorded where the config chain ends, so it is what actually ran.

    The client sent no model here; the id comes from the node's own spec, which
    is the case a client could not record for itself.
    """
    declare_one_node(config={"model": "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4"})

    sent = _through_supervisor(
        {"rid": 1, "method": "start_session", "params": {"node": "solo", "config": {}}},
        {"rid": 2, "method": "recent_models", "params": {}},
    )

    assert sent[0]["ok"] is True, sent[0]
    assert sent[1]["result"] == {"models": ["vllm/nvidia/Qwen3.6-35B-A3B-NVFP4"]}


def test_the_list_is_offered_before_any_session_exists():
    """A client fills in its picker at the door, not after it has started something."""
    remember_model("qwen3.5")

    sent = _through_supervisor({"rid": 1, "method": "recent_models", "params": {}})

    assert sent[0]["result"] == {"models": ["qwen3.5"]}


def test_an_id_can_be_dropped_from_the_list():
    """The list fills with what was noticed, so some of it is a typo.

    Removing is the only thing a client may do to this file — it cannot add,
    because what belongs here is what actually ran.
    """
    remember_model("qwen3.5")
    remember_model("typo-3.5")

    assert forget_model("typo-3.5") == {"models": ["qwen3.5"]}
    assert recent_models() == {"models": ["qwen3.5"]}


def test_dropping_an_id_that_is_not_there_changes_nothing():
    remember_model("qwen3.5")

    assert forget_model("never-ran") == {"models": ["qwen3.5"]}


def test_a_client_drops_an_id_over_the_seam():
    remember_model("qwen3.5")
    remember_model("typo-3.5")

    sent = _through_supervisor(
        {"rid": 1, "method": "forget_model", "params": {"model": "typo-3.5"}},
        {"rid": 2, "method": "recent_models", "params": {}},
    )

    assert sent[0]["result"] == {"models": ["qwen3.5"]}
    assert sent[1]["result"] == {"models": ["qwen3.5"]}
