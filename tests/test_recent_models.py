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
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.context_manager import history_chars_for  # noqa: E402
from semagentic.runtime.providers import kind_from_model  # noqa: E402

from semagentic.runtime.live_providers import live_provider_class  # noqa: E402
from semagentic.supervisor.models import (  # noqa: E402
    LIMIT,
    cost_band,
    forget_model,
    known_history_chars,
    known_model_id,
    known_models,
    known_models_path,
    models_path,
    read_known_embedding_models,
    read_known_models,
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
    assert set(providers) == {"OpenAI", "Anthropic", "Google", "Fireworks", "Mistral"}
    # Contiguous: a run starts wherever the provider changes, and there are as
    # many runs as providers only if none of them is split in two.
    runs = sum(1 for i, name in enumerate(providers) if i == 0 or providers[i - 1] != name)
    assert runs == len(set(providers))

    by_provider = {}
    for entry in known["models"]:
        by_provider.setdefault(entry["provider"], []).append(entry["model"])
    assert by_provider["OpenAI"] == [
        "gpt-6-luna",
        "gpt-5.6-luna",
        "gpt-6.1-terra",
        "gpt-6.1-sol",
        "gpt-6.2-sol",
        "gpt-5.6-terra",
        "gpt-5.6-sol",
        "gpt-6.2-astra",
        "gpt-6-astra",
        "gpt-live-1",
    ]
    assert by_provider["Anthropic"] == [
        "claude-haiku-5-5",
        "claude-haiku-4-5-20251001",
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-fable-5-2",
        "claude-fable-5-1",
    ]
    assert by_provider["Google"] == [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-argon",
        "gemini-4-carbon",
        "gemini-3.8-live",
    ]
    assert by_provider["Fireworks"] == [
        "accounts/fireworks/models/deepseek-v4p1-flash",
        "accounts/fireworks/models/deepseek-v4p1-flash-1017",
        "accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b",
        "accounts/fireworks/models/minimax-m3p1-flash",
        "accounts/fireworks/models/glm-5p3-flash",
        "accounts/fireworks/models/minimax-m3",
        "accounts/fireworks/models/kimi-k3p1-pro",
        "accounts/fireworks/models/qwen3p8-max",
        "accounts/fireworks/models/glm-5p3",
        "accounts/fireworks/models/kimi-k3",
        "accounts/fireworks/routers/kimi-k3-fast",
    ]
    assert by_provider["Mistral"] == [
        "mistral/mistral-large-4",
        "mistral/mistral-small-2603",
    ]


def test_the_shipped_embedding_models_are_apart_from_the_models_a_task_runs_on():
    embedding = [entry.model for entry in read_known_embedding_models()]

    assert embedding == ["openai/text-embedding-3-small", "openai/text-embedding-3-large"]
    assert not set(embedding) & {entry["model"] for entry in known_models()["models"]}


def test_an_embedding_entry_is_banded_by_its_input_price_and_a_task_entry_with_a_kind_is_not_read():
    known_models_path().write_text(
        "models:\n" + _priced("One", "a", 0.01) +
        "  - provider: One\n    model: one/e\n    kind: embedding\n    input_price: 0.13\n"
        "  - provider: One\n    model: b\n    kind: other\n    context_window: 10\n"
        "    max_output_tokens: 10\n    default_output_tokens: 10\n",
        encoding="utf-8",
    )

    assert [entry.model for entry in read_known_models()] == ["a"]
    [embedding] = read_known_embedding_models()
    assert (embedding.model, embedding.label, cost_band(embedding)) == ("one/e", "one/e", 2)


def test_every_curated_id_routes_to_the_provider_it_is_offered_under():
    """A curated id whose prefix routes elsewhere would name the wrong account."""
    for entry in known_models()["models"]:
        # A voice model takes no typed turn. Its name routes to an adapter instead.
        if live_provider_class(entry["model"]) is None:
            assert kind_from_model(entry["model"]).value == entry["provider"].lower()


def test_thinking_capabilities_are_offered_with_curated_models():
    models = {entry["model"]: entry for entry in known_models()["models"]}
    levels = ["low", "medium", "high", "xhigh", "max"]
    assert models["claude-opus-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": False, "supports_budget": False,
        "levels": levels, "default_level": "medium",
    }
    assert models["claude-fable-5-1"]["thinking"] == {
        **models["claude-opus-5-5"]["thinking"], "default_level": "high",
    }
    assert models["claude-fable-5-2"]["thinking"] == models["claude-fable-5-1"]["thinking"]
    assert models["claude-sonnet-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": True, "supports_budget": False,
        "off_mode": "between_tools", "levels": levels, "default_level": "high",
    }
    assert models["claude-haiku-5-5"]["thinking"] == {
        "mode": "adaptive", "can_disable": True, "supports_budget": False,
        "levels": levels, "default_level": "medium",
    }
    assert models["claude-haiku-4-5-20251001"]["thinking"] == {
        "mode": "manual", "can_disable": True, "supports_budget": True,
    }
    gemini = {
        "gemini-4-hydrogen": (["low", "medium", "high", "xhigh"], "high"),
        "gemini-4-carbon": (["low", "medium", "high"], "medium"),
        "gemini-4-argon": (["low", "medium", "high"], "medium"),
        "gemini-3.8-flash": (["low", "medium", "high"], "medium"),
        "gemini-3.5-flash-lite": (["minimal", "low", "medium", "high"], "minimal"),
    }
    for model, (gemini_levels, default_level) in gemini.items():
        assert models[model]["thinking"] == {
            "mode": "adaptive", "can_disable": False, "supports_budget": False,
            "levels": gemini_levels, "default_level": default_level,
        }
    assert models["mistral/mistral-large-4"]["thinking"] == {
        "mode": "adaptive", "can_disable": False, "supports_budget": False,
        "levels": ["low", "medium", "high"], "default_level": "high",
    }
    assert models["mistral/mistral-small-2603"]["thinking"] == {
        "mode": "adaptive", "can_disable": True, "supports_budget": False,
        "levels": ["high"], "default_level": None,
    }
    assert models["gpt-6.2-sol"]["thinking"] == {
        "mode": "adaptive", "can_disable": False, "supports_budget": True,
        "levels": levels, "default_level": None,
    }
    assert "claude-sonnet-5" not in models


def test_the_editors_thinking_metadata_is_the_same_as_the_runtime_receives():
    from semagentic.config import AgentConfig
    from semagentic.graph.spec import NodeSpec
    from semagentic.supervisor.session import Session

    entry = _labelled("gpt-6.2-sol", "My Sol")
    _write_known("models:\n" + entry)
    assert "xhigh" in known_models()["models"][0]["thinking"]["levels"]

    _write_known("models:\n" + entry + """
    thinking:
      mode: adaptive
      can_disable: true
      supports_budget: false
      levels: [medium, high]
      default_level: medium
""")
    session = Session(FakeBackend(), gateway=FakeGateway())
    spec = NodeSpec.from_dict("n", {"config": {"model": "My Sol", "model_capabilities": {"thinking": {}}}})
    cfg = AgentConfig.from_dict(asdict(session._cfg_for(spec)))
    assert cfg.model == "gpt-6.2-sol"
    assert cfg.model_capabilities["thinking"] == known_models()["models"][0]["thinking"]
    assert cfg.model_capabilities["thinking"]["levels"] == ["medium", "high"]

    _write_known("models:\n" + entry + "    thinking: null\n")
    assert "thinking" not in session._cfg_for(spec).model_capabilities
    assert "thinking" not in known_models()["models"][0]


def test_catalog_refresh_updates_thinking_prices_and_opt_in_limits(tmp_path):
    import yaml
    from tools.update_known_models import main

    path = tmp_path / "known_models.yaml"
    source = tmp_path / "catalog.json"
    metadata = tmp_path / "metadata.yaml"
    original = b"""# The catalog
models:
  - provider: Anthropic
    model: claude-next
    context_window: 2000
    max_output_tokens: 1800
    default_output_tokens: 1500
    cached_input_price: 0.1
    thinking:
      mode: adaptive
      can_disable: true
      off_mode: between_tools
      supports_budget: false
      levels: [low, high]
      default_level: high
"""
    path.write_bytes(original)
    source.write_bytes(json.dumps({"anthropic": {"models": {"claude-next": {
        "reasoning_options": [{"type": "effort", "values": ["low", "high", "max"]}],
        "temperature": False,
        "cost": {"cache_read": 0.05},
        "limit": {"context": 8000, "output": 1200},
    }}}}).encode())
    metadata.write_bytes(b"claude-next:\n  label: My Claude\n  thinking:\n    default_level: low\n")
    args = ["--file", str(path), "--catalog", str(source), "--metadata", str(metadata)]

    assert main(args) == 0
    assert path.read_bytes() == original
    assert main([*args, "--write"]) == 0
    [entry] = yaml.safe_load(path.read_bytes())["models"]
    assert entry["thinking"]["levels"] == ["low", "high", "max"]
    assert entry["thinking"]["default_level"] == "low"
    assert entry["thinking"]["off_mode"] == "between_tools"
    assert entry["supports_temperature"] is False
    assert entry["cached_input_price"] == 0.05
    assert entry["context_window"] == 2000
    assert entry["label"] == "My Claude"

    assert main([*args, "--write-limits"]) == 0
    updated = path.read_bytes()
    [entry] = yaml.safe_load(updated)["models"]
    assert updated.startswith(b"# The catalog\n")
    assert (entry["context_window"], entry["max_output_tokens"], entry["default_output_tokens"]) == (8000, 1200, 1200)
    assert main([*args, "--write-limits"]) == 0
    assert path.read_bytes() == updated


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



def test_a_new_task_starts_on_the_first_openai_text_model_listed():
    entry = ("  - provider: {provider}\n    model: {model}\n    context_window: 400000\n"
             "    max_output_tokens: 64000\n    default_output_tokens: 16000\n")
    _write_known("models:\n" + "".join(entry.format(provider=provider, model=model) for provider, model in [
        ("Anthropic", "claude-next"),
        ("OpenAI", "gpt-live-1"),
        ("OpenAI", "gpt-next"),
        ("OpenAI", "gpt-later"),
    ]))

    assert known_models()["new_task_model"] == "gpt-next"


def test_a_list_with_no_openai_text_model_names_no_new_task_model():
    _write_known(
        "models:\n"
        "  - provider: Anthropic\n"
        "    model: claude-next\n"
        "    context_window: 1000000\n"
        "    max_output_tokens: 128000\n"
        "    default_output_tokens: 32768\n"
    )

    assert known_models()["new_task_model"] is None


def test_a_project_without_the_list_is_given_this_builds():
    """A project made before the list was a file still offers the curated ids."""
    known_models_path().unlink()

    assert [entry["model"] for entry in known_models()["models"]][0] == "gpt-6-luna"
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


def _labelled(name, label=None):
    entry = f"  - provider: Fireworks\n    model: {name}\n"
    if label is not None:
        entry += f"    label: {label}\n"
    return entry + "    context_window: 1000\n    max_output_tokens: 100\n    default_output_tokens: 10\n"


def _priced(provider, name, price):
    entry = f"  - provider: {provider}\n    model: {name}\n"
    entry += "    context_window: 1000\n    max_output_tokens: 100\n    default_output_tokens: 10\n"
    return entry + (f"    cached_input_price: {price}\n" if price is not None else "")


def _bands():
    return {entry["model"]: entry.get("cost_band") for entry in known_models()["models"]}


def test_the_shipped_list_runs_cheapest_first_within_each_provider():
    by_provider = {}
    for entry in read_known_models():
        by_provider.setdefault(entry.provider, []).append(entry.cached_input_price)
    for prices in by_provider.values():
        priced = [price for price in prices if price is not None]
        assert priced == sorted(priced)
        assert prices[:len(priced)] == priced, "an unpriced model goes after the priced ones"


@pytest.mark.parametrize("price, band", [
    (0.006, 1), (0.049, 1), (0.05, 2), (0.199, 2), (0.20, 3), (1, 3), (500, 3),
])
def test_a_price_falls_in_a_fixed_band(price, band):
    known_models_path().write_text("models:\n" + _priced("One", "a", price), encoding="utf-8")

    assert _bands() == {"a": band}


def test_a_band_does_not_depend_on_the_provider_or_the_rest_of_the_list():
    known_models_path().write_text("models:\n" + "".join([
        _priced("Dear", "dear", 0.10), _priced("Dear", "dearer", 90),
        _priced("Cheap", "cheap", 0.10), _priced("Cheap", "cheaper", 0.001),
    ]), encoding="utf-8")

    bands = _bands()
    assert bands["dear"] == bands["cheap"] == 2


def test_the_shipped_list_uses_all_three_bands_and_marks_every_model():
    assert set(_bands().values()) == {1, 2, 3}


def _with_band(band, price=None):
    return _priced("One", "a", price) + f"    cost_band: {band}\n"


def test_a_price_reaches_the_client_and_no_price_is_left_out():
    known_models_path().write_text("models:\n" + _priced("One", "a", 0.25) + _priced("One", "b", None), encoding="utf-8")

    entries = {entry["model"]: entry for entry in known_models()["models"]}
    assert entries["a"]["cached_input_price"] == 0.25
    assert "cached_input_price" not in entries["b"]


def test_every_shipped_model_without_a_price_says_what_it_costs():
    for entry in read_known_models():
        if entry.cached_input_price is None:
            assert entry.cost_note and entry.cost_band, entry.model


def test_a_cost_note_reaches_the_client_and_no_note_is_left_out():
    known_models_path().write_text(
        "models:\n" + _priced("One", "a", None) + '    cost_note: "by the minute"\n' + _priced("One", "b", None),
        encoding="utf-8",
    )

    entries = {entry["model"]: entry for entry in known_models()["models"]}
    assert entries["a"]["cost_note"] == "by the minute"
    assert "cost_note" not in entries["b"]


def test_a_band_set_by_hand_marks_a_model_with_no_price():
    known_models_path().write_text("models:\n" + _with_band(2), encoding="utf-8")

    assert _bands() == {"a": 2}


def test_a_price_wins_over_a_band_set_by_hand():
    known_models_path().write_text("models:\n" + _with_band(1, price=0.5), encoding="utf-8")

    assert _bands() == {"a": 3}


@pytest.mark.parametrize("band", [0, 4, "cheap", "true"])
def test_an_unusable_band_gives_no_mark_and_keeps_the_entry(band):
    known_models_path().write_text("models:\n" + _with_band(band), encoding="utf-8")

    assert _bands() == {"a": None}


@pytest.mark.parametrize("price", [None, 0, -1, "cheap", True])
def test_a_missing_or_unusable_price_gives_no_band_and_keeps_the_entry(price):
    known_models_path().write_text("models:\n" + _priced("One", "a", price) + _priced("One", "b", 2), encoding="utf-8")

    assert _bands() == {"a": None, "b": 3}


def test_a_label_defaults_to_the_id():
    """Which is the whole mapping for a provider whose ids are already short."""
    labels = {entry["model"]: entry["label"] for entry in known_models()["models"]}

    assert labels["gpt-5.6-luna"] == "gpt-5.6-luna"
    assert labels["claude-opus-5-5"] == "claude-opus-5-5"
    assert labels["accounts/fireworks/models/kimi-k3"] == "kimi-k3"


def test_a_label_that_is_not_text_does_not_lose_the_entry():
    known_models_path().write_text("models:\n" + _labelled("accounts/x/models/y", "[1, 2]"), encoding="utf-8")

    [entry] = known_models()["models"]
    assert entry["label"] == "accounts/x/models/y"


def test_each_shipped_label_names_one_model_and_routes_to_its_provider():
    entries = known_models()["models"]
    names = [entry["label"] for entry in entries]

    assert len(names) == len(set(names))
    for entry in entries:
        assert known_model_id(entry["label"]) == entry["model"]
        assert known_model_id(entry["model"]) == entry["model"]
        if live_provider_class(entry["model"]) is None:
            assert kind_from_model(known_model_id(entry["label"])).value == entry["provider"].lower()


def test_an_id_wins_over_a_label_and_an_unlisted_name_is_its_own_id():
    known_models_path().write_text(
        "models:\n" + _labelled("accounts/x/models/y", "shared") + _labelled("shared"), encoding="utf-8"
    )

    assert known_model_id("shared") == "shared"
    assert known_model_id("typed-by-hand") == "typed-by-hand"


def test_a_node_written_with_a_label_runs_on_the_id_it_stands_for():
    """The runtime has no list, so the name it is given has to route by itself."""
    from semagentic.graph.spec import NodeSpec
    from semagentic.supervisor.session import Session

    session = Session(FakeBackend(), gateway=FakeGateway())
    cfg = session._cfg_for(NodeSpec.from_dict("n", {"config": {"model": "kimi-k3"}}))

    assert cfg.model == "accounts/fireworks/models/kimi-k3"
    assert kind_from_model(cfg.model).value == "fireworks"
    assert cfg.max_history_chars == known_history_chars(cfg.model, cfg.max_tokens)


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

    def model_listing(self, url, rid, proxy="", body=None):
        self.asked.append((url, proxy) if body is None else (url, proxy, body))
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


def test_a_vllm_models_limits_come_from_its_default_server():
    from semagentic.runtime.context_manager import history_chars_for
    from semagentic.supervisor.models import local_model_info

    gateway, proxy = _ListingGateway(_VLLM_LISTING), _ListingProxy()

    info = local_model_info(gateway, proxy, "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "", 8192, 1)

    assert info == {
        "model": "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4",
        "context_window": 262_144,
        "max_output_tokens": 262_144,
        "history_chars": history_chars_for(262_144, 8192),
    }
    assert proxy.sessions == {}
    assert gateway.asked == [("http://localhost:8000/v1/models", "")]


def test_an_ollama_models_limits_and_thinking_are_what_api_show_reports():
    from semagentic.runtime.context_manager import history_chars_for
    from semagentic.supervisor.models import local_model_info

    gateway = _ListingGateway({
        "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 262_144},
        "thinking": {"values": ["low", "medium", "high"], "default": "medium"},
    })

    info = local_model_info(gateway, None, "ollama/qwen3.5", "http://localhost:11434", 8192, 1)

    assert info == {
        "model": "ollama/qwen3.5",
        "context_window": 262_144,
        "max_output_tokens": 262_144,
        "history_chars": history_chars_for(262_144, 8192),
        "thinking": {"mode": "adaptive", "can_disable": False, "supports_budget": False,
                     "levels": ["low", "medium", "high"], "default_level": "medium"},
    }
    assert gateway.asked == [("http://localhost:11434/api/show", "", {"model": "qwen3.5"})]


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
