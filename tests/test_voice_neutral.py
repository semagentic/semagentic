"""Voice code is not written for any one voice model.

A task chooses its voice model by name. The vendors belong in the adapters, and in
the tables that hold what a sandbox must not choose, and nowhere in what every call
runs through. This reads the source because the mistake it stops leaves no behaviour
to test until somebody adds the next model.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import semagentic
from semagentic.egress import LIVE_HOSTS
from semagentic.gateway import live as gateway_live
from semagentic.runtime.live_providers import LIVE_PROVIDERS, live_prefixes, live_provider_class

PACKAGE = Path(__file__).resolve().parents[1] / "semagentic"

SHARED = [
    "runtime/live.py",
    "runtime/__main__.py",
    "runtime/socket_gateway_link.py",
    "supervisor/call.py",
    "supervisor/session.py",
    "supervisor/backends.py",
    "supervisor/gateway_process.py",
    "supervisor/root_link.py",
    "supervisor/server.py",
    "supervisor/dispatcher.py",
    "root/conversations.py",
    "root/server.py",
    "root/services.py",
    "root/supervisor_process.py",
    "graph/spec.py",
    "gateway/worker.py",
    "web/voice.js",
    "../chat_serv/viewer/voice/voice-audio.js",
    "../chat_serv/viewer/voice/voice-worklet.js",
    "../chat_serv/viewer/voice/call.js",
    "../chat_serv/builtin/voice.py",
    "relay/voice.py",
    "web/app.js",
    "web/workflow.js",
    "web/messages.js",
]


# A vendor whose voice model is new here may already have its typed models here. These
# are those, and have nothing to do with a call.
_FOR_TYPED_TURNS = {
    ("gateway/worker.py", 'openai_key = get_secret(secret_name_from_env("OPENAI_API_KEY")) or ""'),
    ("gateway/worker.py", "if openai_key:"),
    ("gateway/worker.py", 'provider_headers["api.openai.com"] = {"Authorization": f"Bearer {openai_key}"}'),
    ("gateway/worker.py", 'gemini_key = get_secret(secret_name_from_env("GEMINI_API_KEY")) or ""'),
    ("gateway/worker.py", "if gemini_key:"),
    ("gateway/worker.py", 'provider_headers["generativelanguage.googleapis.com"] = {"x-goog-api-key": gemini_key}'),
}


def _vendors() -> set:
    names = {provider.name for provider in LIVE_PROVIDERS}
    return names | {word for provider in LIVE_PROVIDERS for word in re.findall(r"\b(?!API\b)[A-Z]\w+", provider.label)}


def test_shared_voice_code_names_no_vendor():
    pattern = re.compile("|".join(sorted(map(re.escape, _vendors()))), re.IGNORECASE)
    found = [
        f"{path}:{number}: {line.strip()}"
        for path in SHARED
        for number, line in enumerate((PACKAGE / path).read_text(encoding="utf-8").splitlines(), start=1)
        if pattern.search(line) and not (path, line.strip()) in _FOR_TYPED_TURNS
    ]
    assert found == []


def test_every_adapter_has_somewhere_to_connect_and_says_what_it_needs():
    for provider in LIVE_PROVIDERS:
        assert provider.name in gateway_live._ENDPOINTS
        assert gateway_live._ENDPOINTS[provider.name].host == LIVE_HOSTS[provider.name]
        assert provider.label and provider.prefixes
        assert provider.input_rate > 0 and provider.output_rate > 0


def test_each_adapter_has_a_model_the_shipped_list_offers():
    assert live_prefixes()
    shipped = yaml.safe_load((Path(semagentic.__file__).parent / "known_models.yaml").read_text(encoding="utf-8"))
    served = {live_provider_class(entry["model"]) for entry in shipped["models"]}
    assert set(LIVE_PROVIDERS) <= served
