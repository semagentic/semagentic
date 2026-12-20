"""The chat server channel on root's side: its settings, its start, its proxy grant and its cap on open chats."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.relay.spec import ChannelSpec, default_channel_spec  # noqa: E402
from semagentic.root import project, server  # noqa: E402
from semagentic.root.conversations import ConversationSupervisors  # noqa: E402
from semagentic.root.project_file import (  # noqa: E402
    ChannelSettings,
    ProjectFile,
    dump_project_file,
    load_project_file,
    read_project,
)
from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.channel_driver import ChannelDriver  # noqa: E402
from semagentic.supervisor.channel_store import (  # noqa: E402
    channel_problems,
    channels_dir,
    read_channel_config,
    read_channel_state,
    set_channel_max_open_chats,
    set_channel_service_url,
    set_chat_hosting,
    write_channel_config,
    write_channel_state,
)
from support import declare_graph  # noqa: E402

SERVICE = "https://shop.example/chat/api"


def _root(running: bool = False):
    responses = []
    root = server.Root.__new__(server.Root)
    root.gateway = SimpleNamespace(secret_present=lambda rid, name: True)
    root.dispatcher = SimpleNamespace(
        send_result=lambda rid, result: responses.append(result),
        send_error=lambda rid, error, code="": responses.append({"error": error, "code": code}),
    )
    root.channel_running = lambda channel: running
    return root, responses


# -- the channel store -------------------------------------------------------

def test_the_address_is_stored_with_the_one_host_it_names():
    spec = set_channel_service_url("chat_server", "https://Shop.Example/chat/api/")

    assert spec.service_url == SERVICE
    assert spec.provider_hosts == ("shop.example",)
    assert read_channel_config("chat_server") == spec


def test_a_new_address_forgets_the_cursor_read_from_the_old_service():
    set_channel_service_url("chat_server", SERVICE)
    write_channel_state("chat_server", {"cursor": "42"})

    set_channel_service_url("chat_server", SERVICE)
    assert read_channel_state("chat_server") == {"cursor": "42"}, "the same address keeps it"

    set_channel_service_url("chat_server", "https://other.example/chat/api")
    assert read_channel_state("chat_server") == {}


def test_only_the_web_chat_takes_an_address():
    with pytest.raises(EigenError):
        set_channel_service_url("telegram", SERVICE)
    with pytest.raises(EigenError):
        set_channel_service_url("chat_server", "http://shop.example/chat/api")
    assert read_channel_config("chat_server") is None


@pytest.mark.parametrize("channel", ["chat_server", "telegram", "discord", "slack"])
def test_the_cap_is_stored_for_any_channel(channel):
    assert set_channel_max_open_chats(channel, 5).max_open_chats == 5
    for invalid in (-1, 0, 1001):
        with pytest.raises(EigenError) as raised:
            set_channel_max_open_chats(channel, invalid)
        assert raised.value.code == "relay.spec.max_open_chats"
    assert read_channel_config(channel).max_open_chats == 5


# -- root's requests ----------------------------------------------------------

def test_the_editor_reads_and_sets_the_address_and_the_cap():
    root, responses = _root()

    root._handle_channel({"rid": 1, "method": "get_channel", "params": {"channel": "chat_server"}})
    assert (responses[-1]["service_url"], responses[-1]["max_open_chats"]) == ("", 100)
    assert responses[-1]["builtin"] and responses[-1]["admission"] == "anyone"
    assert responses[-1]["credentials"] == {"CHAT_SERVER_TOKEN": "CHAT_SERVER_TOKEN"}

    root._handle_channel({"rid": 2, "method": "set_channel_service_url",
                          "params": {"channel": "chat_server", "service_url": SERVICE}})
    assert responses[-1]["service_url"] == SERVICE

    root._handle_channel({"rid": 3, "method": "set_channel_max_open_chats",
                          "params": {"channel": "chat_server", "max_open_chats": 3}})
    assert responses[-1]["max_open_chats"] == 3
    assert responses[-1]["service_url"] == SERVICE, "setting the cap leaves the address alone"


@pytest.mark.parametrize("params", [
    {"channel": "chat_server", "service_url": "http://shop.example/chat/api"},
    {"channel": "chat_server", "service_url": ["https://shop.example"]},
    {"channel": "telegram", "service_url": SERVICE},
])
def test_an_address_root_cannot_use_is_refused_with_a_code(params):
    root, responses = _root()

    root._handle_channel({"rid": 1, "method": "set_channel_service_url", "params": params})

    assert responses[-1]["error"]
    assert responses[-1]["code"]


def test_the_address_cannot_change_while_the_server_runs():
    root, responses = _root(running=True)

    root._handle_channel({"rid": 1, "method": "set_channel_service_url",
                          "params": {"channel": "chat_server", "service_url": SERVICE}})

    assert responses[-1]["code"] == "root.server.service_url_running"
    assert read_channel_config("chat_server") is None


# -- starting -----------------------------------------------------------------

def test_only_an_external_chat_server_needs_an_address():
    assert channel_problems("chat_server") == []
    set_chat_hosting(False)
    assert channel_problems("chat_server")
    assert channel_problems("telegram") == []
    set_channel_service_url("chat_server", SERVICE)
    assert channel_problems("chat_server") == []


@pytest.mark.parametrize("unknown", ["webchat", "local"])
def test_a_workflow_on_a_channel_this_version_does_not_have_is_refused_by_name(unknown):
    """Such as one saved before its channel was renamed."""
    assert channel_problems(unknown)
    assert unknown in channel_problems(unknown)[0]
    for channel in ("chat_server", "telegram", "discord", "slack"):
        assert channel_problems(channel) == []


def test_settings_left_from_another_channel_do_not_stop_the_workflows_own():
    declare_graph({"operator": {"can_interact": True}}, input="telegram")
    stale = channels_dir() / "webchat"
    stale.mkdir(parents=True)
    (stale / "config.json").write_text(json.dumps(
        {"channel": "webchat", "secret_key": "WEBCHAT_TOKEN", "service_url": "https://shop.example/webchat/api"}),
        encoding="utf-8")
    configured = []
    relay = SimpleNamespace(start=lambda: None, configure=lambda specs, **_: configured.append(specs))

    specs = server._configure_relay(relay, None, {}, active=True)

    assert [spec.channel for spec in specs] == ["telegram"]
    assert [[spec.channel for spec in specs] for specs in configured] == [["telegram"]]


def test_a_channel_with_no_host_to_reach_is_given_no_proxy_grant():
    registered = []
    proxy = SimpleNamespace(
        register_session=lambda session_id, token, **grant: registered.append((session_id, grant)),
        gateway_proxy_url=lambda session_id, token: f"http://proxy/{session_id}",
    )

    proxies = server._relay_proxies(proxy, [default_channel_spec("chat_server")], {})
    assert proxies == {"chat_server": ""}
    assert registered == []

    spec = set_channel_service_url("chat_server", SERVICE)
    proxies = server._relay_proxies(proxy, [spec], {})
    assert proxies == {"chat_server": "http://proxy/relay/chat_server"}
    assert registered == [("relay/chat_server", {"channel": "chat_server", "allowlist": ("shop.example",)})]


# -- the cap on open chats ------------------------------------------------------

class OpenChats:
    """Conversations that record what is submitted, with some chats already open."""

    def __init__(self, open_chats=()):
        self.open = set(open_chats)
        self.submitted = []

    def chat_open(self, channel: str, conversation: str) -> bool:
        return (channel, conversation) in self.open

    def open_chats(self, channel: str) -> int:
        return sum(1 for on, _ in self.open if on == channel)

    def submit(self, message: InboundMessage, endpoint: str) -> None:
        self.submitted.append(message.conversation)


class Sent:
    def __init__(self):
        self.sent: list[OutboundMessage] = []

    def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)


def _visitor(chat: str) -> dict:
    return InboundMessage(channel="chat_server", conversation=chat, sender=chat, message_id="1", text="Hello").to_wire()


def _driver(conversations, relay, cap: int):
    declare_graph({"operator": {"can_interact": True}}, input="chat_server")
    spec = ChannelSpec(channel="chat_server", secret_key="CHAT_SERVER_TOKEN", admission="anyone",
                       service_url=SERVICE, provider_hosts=("shop.example",), max_open_chats=cap)
    write_channel_config(spec)
    return ChannelDriver(relay, {"chat_server": spec}, conversations=conversations)


def test_a_new_chat_past_the_cap_is_refused_and_starts_nothing():
    conversations, relay = OpenChats({("chat_server", "c_ana"), ("chat_server", "c_ben")}), Sent()

    _driver(conversations, relay, cap=2).on_event(_visitor("c_cy"))

    assert conversations.submitted == []
    assert [message.conversation for message in relay.sent] == ["c_cy"]


def test_a_chat_already_open_is_never_cut_off_by_the_cap():
    conversations, relay = OpenChats({("chat_server", "c_ana"), ("chat_server", "c_ben")}), Sent()

    _driver(conversations, relay, cap=2).on_event(_visitor("c_ana"))

    assert conversations.submitted == ["c_ana"]
    assert relay.sent == []


def test_open_chats_on_other_channels_do_not_count():
    conversations = OpenChats({("telegram", "1"), ("telegram", "2"), ("chat_server", "c_ana")})

    _driver(conversations, Sent(), cap=2).on_event(_visitor("c_cy"))
    assert conversations.submitted == ["c_cy"]


def test_the_default_limit_admits_the_hundredth_chat_and_refuses_the_next():
    conversations = OpenChats({("chat_server", f"c_{n}") for n in range(99)})
    relay = Sent()
    driver = _driver(conversations, relay, cap=default_channel_spec("chat_server").max_open_chats)
    driver.on_event(_visitor("c_99"))
    conversations.open.add(("chat_server", "c_99"))
    driver.on_event(_visitor("c_100"))
    driver.on_event(_visitor("c_0"))
    assert conversations.submitted == ["c_99", "c_0"]
    assert [message.conversation for message in relay.sent] == ["c_100"]


def test_root_counts_a_channels_open_conversations_by_their_running_children():
    registry = ConversationSupervisors.__new__(ConversationSupervisors)
    registry._retiring_lock = threading.Lock()
    registry._children = {("chat_server", "c_ana"): object(), ("chat_server", "c_ben"): object(), ("telegram", "7"): object()}

    assert registry.open_chats("chat_server") == 2
    assert registry.open_chats("telegram") == 1
    assert registry.chat_open("chat_server", "c_ana")
    assert not registry.chat_open("chat_server", "c_cy")


# -- the project file -----------------------------------------------------------

def _project(**channels) -> ProjectFile:
    graph = GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="You help.", can_interact=True)})
    return ProjectFile(graph=graph, channels=channels)


def test_a_project_file_carries_the_address_and_a_cap_that_is_not_the_default(tmp_path):
    path = tmp_path / "shop.yaml"
    settings = ChannelSettings(admission="anyone", rendering="static", service_url=SERVICE, max_open_chats=4)
    path.write_text(dump_project_file(_project(chat_server=settings)), encoding="utf-8")

    assert load_project_file(path).channels == {"chat_server": settings}

    default = ChannelSettings(admission="anyone", rendering="static", service_url=SERVICE)
    assert default.max_open_chats == 100
    path.write_text(dump_project_file(_project(chat_server=default)), encoding="utf-8")
    assert "max_open_chats" not in path.read_text(encoding="utf-8")
    assert load_project_file(path).channels == {"chat_server": default}


def test_a_project_file_with_a_legacy_zero_limit_uses_the_shared_default(tmp_path):
    path = tmp_path / "shop.yaml"
    section = "channels:\n  chat_server:\n    admission: anyone\n    max_open_chats: 0\n"
    path.write_text(dump_project_file(_project()).replace("channels: {}\n", section), encoding="utf-8")
    project = load_project_file(path)
    assert project.channels["chat_server"].max_open_chats == 100
    assert "max_open_chats" not in dump_project_file(project)


@pytest.mark.parametrize("section", [
    "channels:\n  telegram:\n    admission: invited\n    service_url: https://shop.example/chat/api\n",
    "channels:\n  chat_server:\n    admission: invited\n    service_url: http://shop.example/chat/api\n",
    "channels:\n  chat_server:\n    admission: invited\n    rendering: html\n",
    "channels:\n  chat_server:\n    admission: invited\n    max_open_chats: -3\n",
])
def test_a_project_file_with_web_chat_settings_the_channel_cannot_use_is_refused(tmp_path, section):
    path = tmp_path / "shop.yaml"
    path.write_text(dump_project_file(_project()).replace("channels: {}\n", section), encoding="utf-8")

    with pytest.raises(EigenError):
        load_project_file(path)


def test_builtin_export_keeps_hosting_without_copying_an_old_website_or_chat_state(tmp_path):
    declare_graph({"operator": {"can_interact": True}}, input="chat_server")
    set_channel_service_url("chat_server", SERVICE)
    set_chat_hosting(True)
    write_channel_state("chat_server", {"cursor": "42"})
    source = tmp_path / "builtin.yaml"
    document = dump_project_file(read_project())
    assert "builtin: true" in document and SERVICE not in document
    source.write_text(document, encoding="utf-8")
    root = project.init_project(tmp_path / "copy", source)
    folder = root / ".semagentic" / "channels" / "chat_server"
    stored = ChannelSpec.from_dict(json.loads((folder / "config.json").read_text(encoding="utf-8")))
    assert stored.builtin and not stored.service_url and not stored.provider_hosts
    assert not (folder / "builtin").exists()


def test_an_export_holds_the_address_and_init_stores_the_host_it_names(tmp_path):
    declare_graph({"operator": {"can_interact": True}}, input="chat_server")
    set_channel_service_url("chat_server", SERVICE)
    exported = read_project()
    assert exported.channels["chat_server"].service_url == SERVICE

    source = tmp_path / "shop.yaml"
    source.write_text(dump_project_file(exported), encoding="utf-8")
    root = project.init_project(tmp_path / "copy", source)

    stored = ChannelSpec.from_dict(json.loads(
        (root / ".semagentic" / "channels" / "chat_server" / "config.json").read_text(encoding="utf-8")))
    assert not stored.builtin
    assert stored.service_url == SERVICE
    assert stored.provider_hosts == ("shop.example",)
    assert stored.allow_from == ()
