"""The model ids a picker is offered: the curated ones, and the ones that ran.

A model id is typed, not picked. Both lists are the supervisor's: the curated
one so every client offers the same ids, and the noticed one because the ids
that matter most on a machine running its own server are exactly the ones no
build can know. They belong to the machine the models run on, not to the tab
that named one.

The noticed list is noticed rather than authored, which is what keeps it out of
``system/settings.yaml``: nothing reads it to decide anything, and losing it
costs a user one retyped id.
"""

from __future__ import annotations

import pytest
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.context_manager import history_chars_for  # noqa: E402
from semagentic.runtime.providers import kind_from_model  # noqa: E402

from semagentic.runtime.live_providers import live_provider_class  # noqa: E402
from semagentic.supervisor.models import (  # noqa: E402
    LIMIT,
    forget_model,
    known_history_chars,
    known_models,
    known_models_path,
    models_path,
    recent_models,
    remember_model,
)

from semagentic.root.server import Root  # noqa: E402

from support import declare_graph, declare_one_node  # noqa: E402
from test_supervisor_transport import (  # noqa: E402
    FakeBackend,
    FakeGateway,
    ScriptedTransport,
)


def _through_supervisor(*requests) -> list:
    """Serve these requests against a supervisor whose sandbox is a fake."""
    transport = ScriptedTransport(list(requests))
    Root(
        FakeBackend(),
        transport=transport,
        gateway=FakeGateway(),
        backend_factory=FakeBackend,
    ).serve()
    return transport.sent


def test_the_curated_ids_carry_the_provider_that_serves_them():
    """Grouped by provider, because that is what the choice turns on.

    A client shows a section per provider, so the entries have to say which one
    each id belongs to and arrive already in that order — a provider appearing
    twice would be two sections with the same name.
    """
    known = known_models()

    providers = [entry["provider"] for entry in known["models"]]
    assert set(providers) == {"OpenAI", "Anthropic", "Google"}
    # Contiguous: a run starts wherever the provider changes, and there are as
    # many runs as providers only if none of them is split in two.
    runs = sum(1 for i, name in enumerate(providers) if i == 0 or providers[i - 1] != name)
    assert runs == len(set(providers))

    by_provider = {}
    for entry in known["models"]:
        by_provider.setdefault(entry["provider"], []).append(entry["model"])
    assert by_provider["OpenAI"] == [
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
        "gpt-live-1",
    ]
    assert by_provider["Anthropic"] == [
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "claude-haiku-4-5-20251001",
    ]


def test_every_curated_id_routes_to_the_provider_it_is_offered_under():
    """A curated id whose prefix routes elsewhere would name the wrong account."""
    for entry in known_models()["models"]:
        # A voice model takes no typed turn. Its name routes to an adapter instead.
        if live_provider_class(entry["model"]) is None:
            assert kind_from_model(entry["model"]).value == entry["provider"].lower()


def test_thinking_capabilities_are_offered_with_curated_models():
    models = {entry["model"]: entry for entry in known_models()["models"]}
    assert models["claude-opus-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": False, "supports_budget": False,
    }
    assert models["claude-fable-5-1"]["thinking"] == models["claude-opus-5-5"]["thinking"]
    assert models["claude-sonnet-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": True, "supports_budget": False,
        "off_mode": "between_tools",
    }
    assert models["claude-haiku-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": True, "supports_budget": False,
    }
    assert models["claude-haiku-4-5-20251001"]["thinking"] == {
        "mode": "manual", "can_disable": True, "supports_budget": True,
    }
    assert "thinking" not in models["gpt-5.6-luna"]


def test_the_engines_offered_are_the_prefixes_the_runtime_routes():
    """No local ids are curated, so the engine names are what a client is given.

    It builds ``<engine>/<model>`` from one of these and a typed name, which is
    only an id the runtime can route if the prefix is one it knows.
    """
    engines = known_models()["engines"]

    assert engines == ["vllm", "ollama"]
    for engine in engines:
        assert kind_from_model(engine + "/anything-at-all") is not None


def test_the_curated_ids_are_answered_without_a_session():
    """A client fills in its picker at the door, before it has started anything."""
    sent = _through_supervisor({"rid": 1, "method": "list_known_models", "params": {}})

    assert sent[0]["ok"] is True, sent[0]
    assert sent[0]["result"] == known_models()


def _write_known(text: str) -> None:
    known_models_path().write_text(text, encoding="utf-8")


def test_the_curated_ids_are_the_projects_list():
    """An edit to the file is what the next picker offers, without a restart."""
    _write_known(
        "models:\n"
        "  - provider: OpenAI\n"
        "    model: gpt-next\n"
        "    context_window: 400000\n"
        "    max_output_tokens: 64000\n"
        "    default_output_tokens: 16000\n"
    )

    [entry] = known_models()["models"]

    assert entry["provider"] == "OpenAI"
    assert entry["model"] == "gpt-next"
    assert entry["context_window"]["value"] == 400000
    assert entry["max_output_tokens"]["value"] == 64000
    assert entry["default_output_tokens"]["value"] == 16000
    assert entry["history_chars"]["value"] == history_chars_for(400000, 16000)
    assert known_history_chars("gpt-next", 8000) == history_chars_for(400000, 8000)
    assert known_history_chars("claude-opus-5-5", 8000) is None


def test_a_project_without_the_list_is_given_this_builds():
    """A project made before the list was a file still offers the curated ids."""
    known_models_path().unlink()

    assert [entry["model"] for entry in known_models()["models"]][0] == "gpt-6-astra"
    assert known_models_path().is_file()


def test_an_entry_missing_a_field_is_skipped_and_the_rest_are_offered():
    _write_known(
        "models:\n"
        "  - provider: OpenAI\n"
        "    model: no-limits\n"
        "  - provider: Anthropic\n"
        "    model: claude-next\n"
        "    context_window: 1000000\n"
        "    max_output_tokens: 128000\n"
        "    default_output_tokens: 32768\n"
        "  - just a string\n"
    )

    assert [entry["model"] for entry in known_models()["models"]] == ["claude-next"]


def test_a_malformed_list_offers_no_curated_ids_and_is_left_as_written():
    """The file is the user's, so a mistake in it is theirs to fix, not overwritten."""
    _write_known("models: [unclosed\n")

    assert known_models()["models"] == []
    assert known_models_path().read_text(encoding="utf-8") == "models: [unclosed\n"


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


def test_running_a_graph_records_the_models_its_nodes_used():
    declare_graph({
        "researcher": {
            "can_interact": True,
            "config": {"model": "vllm/nvidia/Qwen3.8-27B-NVFP4"},
        }
    })

    sent = _through_supervisor(
        {"rid": 1, "method": "run_graph", "params": {"inputs": {"researcher:input": "go"}}},
        {"rid": 2, "method": "recent_models", "params": {}},
    )

    assert sent[-1]["result"] == {"models": ["vllm/nvidia/Qwen3.8-27B-NVFP4"]}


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


def test_a_node_on_a_known_model_is_given_a_history_budget_to_match():
    """Hosted providers do not report a context window, so the table sizes it.

    A budget the node sets is kept, and a model the table does not know is left
    unset for the runtime to size from what its provider reports.
    """
    from semagentic.graph.spec import NodeSpec
    from semagentic.runtime.context_manager import history_chars_for
    from semagentic.supervisor.session import Session

    session = Session(FakeBackend(), gateway=FakeGateway())

    def budget(config: dict):
        return session._cfg_for(NodeSpec.from_dict("n", {"config": config}), {}).max_history_chars

    assert budget({"model": "gpt-5.6-sol"}) == history_chars_for(1_050_000, 32768)
    assert budget({"model": "gpt-5.6-sol", "max_history_chars": 50_000}) == 50_000
    assert budget({"model": "vllm/some-local-model"}) is None

    offered = {entry["model"]: entry["history_chars"] for entry in known_models()["models"]}
    assert offered["gpt-5.6-sol"] == {"value": history_chars_for(1_050_000, 32768), "editable": True}


# -- a model served on this machine -----------------------------------------


class _ListingGateway:
    """Answers a model server's `/models` the way vLLM does, and records how it was asked."""

    def __init__(self, listing):
        self.listing = listing
        self.asked = []

    def model_listing(self, url, rid, proxy=""):
        self.asked.append((url, proxy))
        return self.listing


class _ListingProxy:
    def __init__(self):
        self.sessions = {}
        self.ended = []

    def register_session(self, session_id, token, allowlist=()):
        self.sessions[session_id] = list(allowlist)

    def gateway_proxy_url(self, session_id, token):
        return f"http://{session_id}@proxy"

    def end_session(self, session_id):
        self.ended.append(session_id)


_VLLM_LISTING = {"data": [{"id": "nvidia/Qwen3.6-35B-A3B-NVFP4", "max_model_len": 262_144}]}


def test_a_local_models_limits_are_what_its_server_reports():
    from semagentic.runtime.context_manager import history_chars_for
    from semagentic.supervisor.models import local_model_info

    gateway = _ListingGateway(_VLLM_LISTING)

    info = local_model_info(gateway, None, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "http://localhost:8000/v1", 8192, 1)

    assert info == {
        "model": "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4",
        "context_window": 262_144,
        "max_output_tokens": 262_144,
        "history_chars": history_chars_for(262_144, 8192),
    }
    assert gateway.asked == [("http://localhost:8000/v1/models", "")]


def test_a_server_that_does_not_report_a_window_leaves_every_limit_unknown():
    from semagentic.supervisor.models import local_model_info

    gateway = _ListingGateway({"data": [{"id": "other-model", "max_model_len": 4096}]})

    info = local_model_info(gateway, None, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "http://localhost:8000/v1", 8192, 1)

    assert (info["context_window"], info["max_output_tokens"], info["history_chars"]) == (None, None, None)


def test_a_model_server_elsewhere_is_asked_through_a_proxy_identity_of_its_own():
    from semagentic.supervisor.models import local_model_info

    gateway, proxy = _ListingGateway(_VLLM_LISTING), _ListingProxy()

    local_model_info(gateway, proxy, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "http://gpu-box.lan:8000/v1", 8192, 1)

    (session_id,) = proxy.sessions
    assert proxy.sessions[session_id] == ["gpu-box.lan"]
    assert proxy.ended == [session_id]
    assert gateway.asked == [("http://gpu-box.lan:8000/v1/models", f"http://{session_id}@proxy")]


def test_a_model_server_on_this_machine_is_asked_without_the_proxy():
    from semagentic.supervisor.models import local_model_info

    gateway, proxy = _ListingGateway(_VLLM_LISTING), _ListingProxy()

    local_model_info(gateway, proxy, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "http://127.0.0.1:8000/v1", 8192, 1)

    assert proxy.sessions == {}
    assert gateway.asked == [("http://127.0.0.1:8000/v1/models", "")]


def test_only_a_model_served_on_this_machine_is_looked_up():
    from semagentic.runtime.errors import EigenError
    from semagentic.supervisor.models import local_model_info

    with pytest.raises(EigenError, match="is not a model served on this machine"):
        local_model_info(_ListingGateway(_VLLM_LISTING), None, "gpt-5.6-sol", "", 8192, 1)


def test_the_context_length_is_read_under_any_name_a_server_gives_it():
    from semagentic.runtime.providers.openai import max_context_from_models

    assert max_context_from_models(_VLLM_LISTING, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4") == 262_144
    assert max_context_from_models({"data": [{"id": "m", "metadata": {"context_length": 32_768}}]}, "vllm/m") == 32_768
    assert max_context_from_models({"data": [{"id": "m", "max_model_len": True}]}, "vllm/m") is None
    assert max_context_from_models({"data": "not a list"}, "vllm/m") is None
