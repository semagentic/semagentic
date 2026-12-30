"""Opt-in Trip Planner acceptance check. Uses real models and Docker. Run with --help."""

from __future__ import annotations

import argparse
import os
import re
import sys
from contextlib import ExitStack
from datetime import date
from getpass import getpass
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from semagentic import logger
from semagentic.graph.workflow_config import write_workflow
from semagentic.memory.users import user_for_chat
from semagentic.relay.message import InboundMessage
from semagentic.root import project, server
from semagentic.root.conversations import ConversationSupervisors
from semagentic.root.memory import get_user_memory, memory_settings
from semagentic.supervisor.channel_store import consent_revision
from semagentic.root.services import RootServices
from semagentic.supervisor.workspace import authored_graph_file, read_graph
from test_root_conversations import FakeRelay

PLAYBOOK = ROOT / "playbook/trip_planner_memory/trip_planner_memory.yaml"


def normalized(text):
    text = re.sub(r"(?<=\d)[,\s](?=\d{3}\b)", "", text.casefold())
    return re.sub(r"\b([45])k\b", r"\g<1>000", text)


def saved(chat):
    memory = get_user_memory(user_for_chat("~" + chat).user_id)
    assert not memory["unreadable"]
    return normalized(memory["profile"]), normalized("\n".join(f["text"] for f in memory["facts"]))


def exercise(conversations, events, relay):
    def ask(chat, visitor, text, *, compare=False):
        print(f"{chat} ({visitor})  {text}", flush=True)
        relay.sent.clear()
        chat = "~" + chat
        msg = InboundMessage("chat_server", chat, chat, "1", text, user_account="\0builtin:" + visitor,
                             memory_consent=consent_revision(memory_settings()))
        conversations.submit(msg, "concierge:input")
        done, brief = events.get(timeout=300)
        assert done["type"] == "pass_complete", done.get("text")
        nodes = done["result"]["nodes"]
        assert all(n["status"] == "ok" for n in nodes), nodes
        ran = {n["node"] for n in nodes}
        expected = {"concierge"}
        if compare:
            expected.update({"balanced-planner", "budget-planner", "splurge-planner"})
            assert "5000" in brief and "4000" not in brief and "kyoto" in brief, brief
        assert ran == expected, ran
        answers = [m.text for m in relay.sent if not m.activity and m.conversation == chat]
        assert len(answers) == 1 and answers[0].strip(), f"Expected one answer in {chat}"
        conversations.end("chat_server", chat)
        conversations.wait_for_ended()
        print("  " + answers[0][:240], flush=True)
        return normalized(answers[0])

    ask("first", "alex", "I usually prefer trains. Two of us are going to Japan April 10–17, "
        f"{date.today().year + 1}. Our total budget is USD 4,000 excluding flights. "
        "I haven't decided whether to include Kyoto.")
    profile, facts = saved("first")
    assert re.search("train|rail", profile) and "japan" not in profile, f"Unexpected profile: {profile!r}"
    assert "japan" in facts and "4000" in facts and "kyoto" in facts, facts

    reply = ask("resume", "alex", "What were we still deciding about my trip? What was the budget?")
    assert "kyoto" in reply and "4000" in reply, reply

    reply = ask("compare", "alex", "My budget for Japan has gone up to USD 5,000. Can you compare "
                "three options that include Kyoto?", compare=True)
    assert "kyoto" in reply, reply
    _, facts = saved("compare")
    assert "5000" in facts and "4000" not in facts, facts

    reply = ask("separate", "sam", "What trip and travel preferences did I save last time?")
    assert not re.search(r"japan|kyoto|5000|4000|\brail|\btrains?\b", reply), reply
    assert saved("separate") == ("", "")

    reply = ask("verify", "alex", "What's my current budget for Japan?")
    assert "5000" in reply and "4000" not in reply, reply
    ask("forget", "alex", "Forget my entire Japan trip, but keep my travel preferences.")
    profile, facts = saved("forget")
    assert not re.search("japan|kyoto|4000|5000", profile + facts), (profile, facts)
    reply = ask("new", "alex", "How do I prefer to travel? What trips are still saved?")
    profile, facts = saved("new")
    assert re.search("train|rail", profile) and re.search("train|rail", reply), (profile, reply)
    assert not re.search("japan|kyoto|4000|5000", profile + facts + reply), (profile, facts, reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--as-configured", action="store_true", help="Use the playbook's hosted model (billable)")
    mode.add_argument("--vllm", metavar="MODEL", help="Use a local vLLM model for all tasks in the temporary project")
    parser.add_argument("--port", type=int, default=8000, help="Local vLLM port")
    args = parser.parse_args()
    logger.set_output_type("none")
    with ExitStack() as stack:
        work = stack.enter_context(TemporaryDirectory(prefix="trip-check-"))
        project.open_project(project.init_project(work, source=PLAYBOOK))
        server.load_system_settings()
        graph = read_graph()
        if args.vllm:
            # Local testing uses an empty Linux keyring in the temporary project.
            os.environ["XDG_DATA_HOME"] = str(Path(work) / "keyring")
            for node in graph.nodes.values():
                node.config.update(model="vllm/" + args.vllm, base_url=f"http://localhost:{args.port}/v1",
                                   max_tokens=4096)
            write_workflow(graph, authored_graph_file())
        gateway = server.GatewayProcess()
        proxy = server.egress_proxy_for()
        stack.callback(gateway.close, 4)
        gateway.start(bind_host=server.gateway_bind_host_for_name(server.CONTAINER, proxy))
        if args.as_configured:
            if gateway.needs_unlock(1):
                gateway.unlock(getpass("Semagentic keychain passphrase: "), 2)
            assert gateway.secret_present(3, "OPENAI_API_KEY"), "Set OPENAI_API_KEY in Manage secrets first"
        if proxy is not None:
            stack.callback(proxy.close)
        server.start_proxy(proxy, gateway)
        relay = FakeRelay()
        events = Queue()
        brief = ""

        def observe(job):
            nonlocal brief
            event = job.get("event", {})
            if event.get("type") == "tool_call" and event.get("name") == "Emit":
                args = event["input"]
                if args.get("port") == "brief":
                    brief = normalized(args["content"])
            if event.get("type") == "pass_complete" or (
                event.get("type") == "channel_notice" and job["status"] == "waiting_for_input"
            ):
                events.put((event, brief))
                brief = ""

        chats = ConversationSupervisors(service=RootServices(gateway, proxy), relay=relay, on_job_event=observe)
        stack.callback(chats.close)
        exercise(chats, events, relay)
    print("Trip Planner live check passed.")


if __name__ == "__main__":
    main()
