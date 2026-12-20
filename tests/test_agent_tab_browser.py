"""Browser layout checks for the workflow editor."""

from pathlib import Path

import pytest

from semagentic.web.dashboard import asset_for


@pytest.fixture
def editor():
    playwright = pytest.importorskip("playwright.sync_api", reason="optional browser verification")
    with playwright.sync_playwright() as p:
        if not Path(p.chromium.executable_path).is_file():
            pytest.skip("optional Chromium browser is not installed")
        with p.chromium.launch(executable_path=p.chromium.executable_path) as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 740})

            def serve_asset(route):
                name = route.request.url.rsplit("/", 1)[-1] or "index.html"
                body, mime = asset_for("/" + name)
                if name == "app.js":
                    body = body.removesuffix(b"enterApp();\n")
                route.fulfill(body=body, content_type=mime)

            page.route("http://editor.test/**", serve_asset)
            page.goto("http://editor.test/")
            page.evaluate("""() => {
              workflow.tasks = [taskFromNode({name: 'agent', prompt: 'Short prompt'})];
              view.panel = 'task';
              view.taskId = 'agent';
              view.tab = 'agent';
              mcp.servers = [];
              document.getElementById('gate').hidden = true;
              renderDetail();
              return document.fonts.ready;
            }""")
            yield page


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 500)])
def test_history_keeps_the_title_visible_with_the_full_timestamp(editor, theme, width):
    editor.set_viewport_size({"width": width, "height": 740})
    timestamp = editor.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      view.panel = "jobs";
      const now = new Date();
      restoreJobs({jobs: [{job_id: "visitor", seq: 1, status: "frozen", events: [],
        channel: "chat_server", conversation_label: "Visitor fed5", prompt: "Do you know my name?",
        last_active: now.getTime() / 1000}]});
      renderDetail();
      return now.toLocaleString();
    }""", theme)
    row = editor.locator(".job-row")
    status = row.locator(".job-status")
    assert timestamp in status.text_content()
    assert row.evaluate("el => el.scrollWidth <= el.clientWidth")
    title_box = row.locator(".label").bounding_box()
    status_box = status.bounding_box()
    assert title_box["width"] > 0
    if width == 500:
        assert status_box["y"] >= title_box["y"] + title_box["height"]
    else:
        assert status_box["x"] >= title_box["x"] + title_box["width"]


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_visitor_account_menu_stays_with_the_input(editor, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 740})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      workflow.input = "chat_server";
      session.serverActive = true;
      const users = [
        {user_id: "one", account_label: "alex", facts: 2},
        {user_id: "two", account_label: "riley", facts: 0},
        {user_id: "three", email: "external@example.com", facts: 1},
      ];
      session.conn = {async request(method) {
        if (method === "get_channel") return {builtin: true, running: true, sharing: {}, allow_from: [],
          admission: "anyone", memory: {enabled: true}};
        if (method === "list_memory_users") return {users};
        throw new Error(method);
      }};
      selectChannel("chat_server");
    }""", theme)
    assert page.locator("#sbWorkflow .active").inner_text() == "Channels"
    assert page.locator(".dt-title").inner_text() == "Chat server"
    inline = page.locator("#channelSharing")
    inline.get_by_role("button", name="Choose visitor account").click()
    inline.get_by_role("option", name="alex").click()
    assert inline.get_by_label("Stable account ID").input_value() == "alex"
    page.get_by_role("button", name="Chat options").click()
    dialog = page.get_by_role("dialog", name="Open chat")
    field = dialog.get_by_role("combobox", name="Stable account ID")
    menu = dialog.get_by_role("listbox", name="Visitor accounts")
    dialog.get_by_role("button", name="Choose visitor account").click()
    assert menu.get_by_role("option").all_text_contents() == ["alex", "riley"]
    box, popup = field.bounding_box(), menu.bounding_box()
    assert popup["x"] == pytest.approx(box["x"], abs=1)
    assert popup["width"] == pytest.approx(box["width"], abs=1)
    assert 0 <= box["y"] - popup["y"] - popup["height"] <= 6
    menu.get_by_text("alex").click()
    assert field.input_value() == "alex" and not menu.is_visible()
    field.fill("RIL")
    assert menu.get_by_role("option").all_text_contents() == ["riley"]
    field.press("ArrowDown")
    field.press("Enter")
    assert field.input_value() == "riley" and not menu.is_visible()
    field.fill("new-visitor")
    assert not menu.is_visible()
    field.press("ArrowDown")
    assert menu.is_visible()
    field.press("Escape")
    assert not menu.is_visible() and field.input_value() == "new-visitor"
    field.click()
    page.locator("#chatOptionsTitle").click()
    assert not menu.is_visible()
    assert page.locator(".chat-options").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")
    page.locator("#sbSystem").get_by_text("History", exact=True).click()
    assert page.locator("#sbSystem .active").inner_text() == "History"
    assert page.locator(".dt-title").inner_text() == "History"
    page.locator("#sbSystem").get_by_text("Visitors", exact=True).click()
    assert page.locator("#sbSystem .active").inner_text() == "Visitors"
    assert page.get_by_label("Stable account ID").count() == 0


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_visitor_memory_documents(editor, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 740})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      view.panel = "users";
      const user = {user_id: "ana", account_label: "Ana", facts: 2};
      const facts = [
        {id: "f_1", category: "Travel", tags: ["rail"], text: "Likes **trains**.", occurred_at: "2026-12-10"},
        {id: "f_2", category: "Location", tags: ["home"], text: "Lives in Paris."},
      ];
      window.saved = {profile: "## Preferences\\nMorning trips", profile_revision: "1", facts, unreadable: []};
      setMemoryUsers([user]);
      session.conn = {async request(method, params, unlogged) {
        if (method === "list_memory_users") return {users: [{...user, facts: saved.facts.length}]};
        if (params.user_id !== user.user_id) throw new Error("wrong visitor");
        if (method === "get_user_memory") return structuredClone(saved);
        if (method === "read_user_memory_fact" && params.fact_id === "f_1" && unlogged)
          return {text: "---\\ncategory: Travel\\n---\\n" + saved.facts[0].text};
        if (method === "set_user_memory_profile" && params.profile_revision === "1" && unlogged)
          saved.profile = params.profile;
        else throw new Error(method);
        return structuredClone(saved);
      }};
      render();
    }""", theme)
    page.get_by_role("button", name="Ana 2 facts").click()
    pane = page.locator("#memoryDocumentBody")
    profile = page.get_by_role("button", name="Profile", exact=True)
    toggle = page.locator("#memoryMarkdown")
    assert pane.locator("h2").inner_text() == "Preferences"
    assert profile.get_attribute("aria-current") == "true"
    assert "Memory compaction" in profile.get_attribute("title")
    assert page.locator("#memoryTreeDivider").is_visible() == (width == 1280)
    assert page.locator("#usersBody").evaluate("el => el.scrollWidth <= el.clientWidth")
    toggle.click()
    assert pane.text_content() == "## Preferences\nMorning trips"
    page.get_by_role("button", name="Edit profile").click()
    draft = page.locator("#memoryProfile")
    draft.fill("## Travel\nPrefer trains")
    search = page.get_by_role("searchbox", name="Filter facts")
    search.fill("RAIL")
    assert page.locator("#memoryFacts button").count() == 1
    page.locator("#memoryFacts button").click()
    assert pane.locator("strong").inner_text() == "trains"
    assert page.locator("#memoryDocument button").count() == 1
    assert page.locator('#memoryDocument use[href="#i-trash"]').count() == 0
    assert "2026-12-10" in page.locator("#memoryFacts button").get_attribute("title")
    assert pane.inner_text() == "Likes trains."
    toggle.click()
    assert pane.text_content() == "---\ncategory: Travel\n---\nLikes **trains**."
    assert page.locator("#memoryDocument").inner_text().splitlines() == [
        "facts/f_1.md", "---", "category: Travel", "---", "Likes **trains**.",
    ]
    assert toggle.get_attribute("aria-pressed") == "false"
    page.evaluate("saved.facts[0].text = 'Prefers **night trains**.'")
    page.get_by_role("button", name="Refresh visitors").click()
    assert pane.text_content() == "---\ncategory: Travel\n---\nPrefers **night trains**."
    assert page.locator("#memoryDocument button").count() == 1
    profile.click()
    assert draft.input_value() == "## Travel\nPrefer trains"
    search.fill("boats")
    assert "No matching facts" in page.locator("#memoryFacts").inner_text()
    page.get_by_role("button", name="Save profile").click()
    assert pane.locator("h2").inner_text() == "Travel"
    assert page.evaluate("saved.profile") == "## Travel\nPrefer trains"
    page.get_by_role("button", name="Edit profile").click()
    draft.fill("discard")
    page.get_by_role("button", name="Cancel", exact=True).click()
    assert pane.locator("h2").inner_text() == "Travel"
    page.evaluate("saved.profile = ''")
    page.get_by_role("button", name="Refresh visitors").click()
    assert page.locator("#memoryTree .memory-profile-empty").inner_text() == "Empty"
    assert page.locator("#memoryDocument").inner_text().strip() == "profile.md"
    assert pane.text_content() == ""
    toggle.click()
    assert pane.text_content() == ""
    page.get_by_role("button", name="Edit profile").click()
    assert draft.input_value() == ""
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.evaluate("saved.facts = []")
    page.get_by_role("button", name="Refresh visitors").click()
    assert "No facts yet" in page.locator("#memoryFacts").inner_text()


def test_forget_icon_targets_the_expanded_visitor_and_requires_confirmation(editor):
    page = editor
    page.evaluate("""() => {
      view.panel = "users";
      setMemoryUsers([
        {user_id: "ana", account_label: "Ana", facts: 0},
        {user_id: "ben", account_label: "Ben", facts: 1},
      ]);
      session.conn = {async request(method, {user_id}) {
        if (method === "get_user_memory")
          return {profile: "", facts: [{id: "f_1", text: "Likes trains.", tags: []}], unreadable: []};
        if (method === "forget_user_memory")
          return {users: memoryPage.users.filter(user => user.user_id !== user_id)};
        throw new Error(method);
      }};
      render();
    }""")
    row = page.get_by_role("button", name="Ben 1 fact")
    visitors = page.locator("#sbSystem").get_by_text("Visitors", exact=True)
    assert visitors.is_visible()
    row.click()
    page.locator("#memoryFacts button").click()
    forget = page.locator(".memory-user-header").get_by_role("button", name="Forget visitor")
    assert forget.inner_text() == ""
    assert forget.locator('use[href="#i-trash"]').count() == 1
    assert forget.bounding_box()["x"] >= row.bounding_box()["x"] + row.bounding_box()["width"]
    assert forget.bounding_box()["y"] < page.locator("#memoryBrowser").bounding_box()["y"]
    forget.click()
    dialog = page.get_by_role("dialog")
    confirm = dialog.get_by_role("button", name="Forget visitor")
    assert confirm.is_disabled()
    dialog.get_by_role("button", name="Cancel").click()
    assert row.get_attribute("aria-expanded") == "true"
    assert page.locator('.memory-user use[href="#i-trash"]').count() == 1
    forget.click()
    dialog.get_by_role("textbox").fill("forget")
    confirm.click()
    assert row.count() == 0
    assert page.get_by_role("button", name="Ana 0 facts").is_visible()
    assert not visitors.is_visible()


def test_a_late_raw_fact_reply_cannot_replace_another_visitors_profile(editor):
    page = editor
    page.evaluate("""() => {
      view.panel = "users";
      memoryPage.users = [
        {user_id: "ana", account_label: "Ana", facts: 1},
        {user_id: "ben", account_label: "Ben", facts: 0},
      ];
      session.conn = {async request(method, params) {
        if (method === "read_user_memory_fact")
          return new Promise(resolve => { window.finishRead = resolve; });
        if (method !== "get_user_memory") throw new Error(method);
        const facts = params.user_id === "ana" ? [{id: "f_1", text: "Likes trains.", tags: []}] : [];
        return {profile: "Profile for " + params.user_id, facts, unreadable: []};
      }};
      render();
    }""")
    page.get_by_role("button", name="Ana 1 fact").click()
    page.locator("#memoryFacts button").click()
    page.locator("#memoryMarkdown").click()
    assert page.locator("#memoryDocumentBody").text_content() == ""
    assert "Loading" in page.locator("#memoryFileStatus").inner_text()
    page.get_by_role("button", name="Ben 0 facts").click()
    page.evaluate("finishRead({text: 'Ana likes trains.'})")
    assert page.locator("#memoryDocumentBody").inner_text() == "Profile for ben"


@pytest.mark.parametrize("tool", ["MemorySave", "MemoryUpdateProfile"])
def test_visitors_appears_on_first_save_during_a_voice_call(editor, tool):
    page = editor
    page.evaluate("""tool => {
      workflow.input = "chat_server";
      channelInfo("chat_server").settings = {builtin: true, running: true, memory: {enabled: true}};
      window.hasSavedMemory = false;
      session.conn = {async request(method) {
        if (method === "has_visitor_memory") return {has_memory: hasSavedMemory};
        throw new Error(method);
      }};
      render();
      window.callEvent = (seq, event) => updateJob({job_id: "chat", channel: "chat_server",
                                                   seq, status: "running", event});
      callEvent(1, {type: "call_requested"});
      callEvent(2, {type: "tool_result", name: tool, is_error: true});
    }""", tool)
    visitors = page.locator("#sbSystem").get_by_text("Visitors", exact=True)
    assert not visitors.is_visible()
    page.evaluate("""tool => {
      hasSavedMemory = true;
      callEvent(3, {type: "tool_result", name: tool, is_error: false});
    }""", tool)
    assert visitors.is_visible()
    assert page.locator("#promptInput").is_visible()


def test_visitor_sidebar_follows_saved_memory_without_switching_panels(editor):
    page = editor
    page.evaluate("""async () => {
      window.hasSavedMemory = false;
      session.conn = {async request(method) {
        if (method === "recent_models") return {models: []};
        if (method === "has_visitor_memory") return {has_memory: hasSavedMemory};
        throw new Error(method);
      }};
      render();
      await refreshVisitorMemory();
    }""")
    visitors = page.locator("#sbSystem").get_by_text("Visitors", exact=True)
    assert not visitors.is_visible()
    page.evaluate("""() => {
      hasSavedMemory = true;
      updateJob({job_id: "chat", channel: "chat_server", seq: 1, status: "waiting_for_input",
                 event: {type: "pass_complete"}});
    }""")
    assert visitors.is_visible()
    assert page.locator("#promptInput").is_visible()
    page.evaluate("""() => {
      hasSavedMemory = false;
      updateJob({job_id: "compact", channel: "schedule", conversation_label: ":compaction",
                 seq: 1, status: "ended"});
    }""")
    assert not visitors.is_visible()
    assert page.locator("#promptInput").is_visible()


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_open_chat_spans_full_width_above_stop_server(editor, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 740})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      workflow.input = "chat_server";
      saveWorkflow = async () => {};
      window.open = () => ({location: {replace(url) { window.openedChat = url; }}});
      session.conn = {async request(method) {
        if (method === "get_channel") return {builtin: true, running: session.serverActive,
          sharing: session.serverActive ? {} : null, admission: "anyone", allow_from: []};
        if (method === "needs_unlock") return {needed: false};
        if (method === "start_server" || method === "stop_server") return {};
        if (method === "list_schedules") return {schedules: []};
        if (method === "recent_models") return {models: []};
        if (method === "open_chat") return {url: "/chat/project/open/example"};
        throw new Error(method);
      }};
      render();
    }""", theme)
    sidebar = page.locator(".sidebar")
    start = sidebar.get_by_role("button", name="Start server")
    stop = sidebar.get_by_role("button", name="Stop server")
    launch = sidebar.get_by_role("button", name="Open chat")
    options = sidebar.get_by_role("button", name="Chat options")
    assert not launch.is_visible()
    assert not options.is_visible()
    start_box = start.bounding_box()
    start_color = start.evaluate("el => getComputedStyle(el).backgroundColor")
    start.click()
    launch.wait_for()
    page.mouse.move(0, 0)
    assert page.locator("#promptInput").is_visible()
    assert stop.evaluate("el => getComputedStyle(el).backgroundColor") == start_color
    assert launch.evaluate("el => getComputedStyle(el).color") == "rgb(255, 255, 255)"
    assert launch.evaluate(r"""el => {
      const [r, g, b] = getComputedStyle(el).backgroundColor.match(/\d+/g).map(Number);
      return g > r && g > b;
    }""")
    stop_box, chat_box = stop.bounding_box(), sidebar.locator(".chat-launch").bounding_box()
    main, more = launch.bounding_box(), options.bounding_box()
    assert main["x"] + main["width"] == pytest.approx(more["x"])
    assert main["y"] == pytest.approx(more["y"])
    assert stop_box["width"] == pytest.approx(start_box["width"])
    assert stop_box["width"] == pytest.approx(sidebar.locator(".sb-server").bounding_box()["width"])
    assert chat_box["y"] + chat_box["height"] < stop_box["y"]
    assert main["x"] == pytest.approx(stop_box["x"])
    assert more["x"] + more["width"] == pytest.approx(stop_box["x"] + stop_box["width"])
    assert sidebar.locator(".sb-server, .sb-server button").evaluate_all(
        "elements => elements.every(el => el.scrollWidth <= el.clientWidth)")
    launch.click()
    assert page.evaluate("window.openedChat") == "http://editor.test/chat/project/open/example"
    assert page.locator("#promptInput").is_visible()
    page.locator("#sbSystem").get_by_text("History", exact=True).click()
    assert page.get_by_role("button", name="Open chat").count() == 1
    assert launch.is_visible()
    page.set_viewport_size({"width": width, "height": 440})
    nav = sidebar.locator(".sb-nav")
    assert nav.evaluate("el => el.scrollHeight > el.clientHeight")
    nav.evaluate("el => el.scrollTop = el.scrollHeight")
    assert sidebar.locator("#sbList").bounding_box()["height"] > 0
    assert nav.bounding_box()["y"] + nav.bounding_box()["height"] <= launch.bounding_box()["y"]
    assert stop.bounding_box()["y"] + stop_box["height"] <= 440
    stop.click()
    start.wait_for()
    assert not launch.is_visible()
    assert not options.is_visible()


def _open_sharing_settings(page, memory, *, running=True):
    public = "https://shared.test/chat/project/"
    local = "http://editor.test/chat/project/open/key"
    for url in [public, local]:
        page.context.route(url, lambda route: route.fulfill(body="<title>Visitor</title>", content_type="text/html"))
    page.evaluate("""([publicUrl, enabled, running]) => {
      workflow.input = view.channel = "chat_server";
      view.panel = "channel";
      session.serverActive = running;
      saveWorkflow = async () => {};
      const settings = {builtin: true, running, sharing: {}, admission: "anyone", allow_from: [],
        memory: {enabled}};
      channelInfo("chat_server").settings = structuredClone(settings);
      window.linksCreated = 0;
      window.tunnelsStarted = 0;
      window.localOpens = 0;
      Object.defineProperty(navigator, "clipboard", {value: {async writeText(text) { window.copied = text; }}});
      session.conn = {async request(method, params) {
        if (method === "needs_unlock") return {needed: false};
        if (method === "start_server") { settings.running = true; return {active: true}; }
        if (method === "list_schedules") return {schedules: []};
        if (method === "open_chat") {
          window.localOpens++;
          return {url: "/chat/project/open/key"};
        }
        if (method === "list_memory_users") return {users: [{account_label: "Alex", user_id: "a", facts: 1}]};
        if (method === "publish_chat") {
          if (params.mode !== "temporary" || "origin" in params || "port" in params) throw new Error("Unexpected sharing mode");
          window.tunnelsStarted++;
          window.sharedHours = params.link_hours;
          settings.sharing = {public_url: publicUrl, temporary: true};
          if (!enabled) settings.sharing.expires_at = Date.now() / 1000 + params.link_hours * 3600;
        }
        if (method === "unpublish_chat") settings.sharing = {};
        if (["get_channel", "publish_chat", "unpublish_chat"].includes(method)) return structuredClone(settings);
        if (method === "chat_signin") {
          window.linksCreated++;
          window.issuedHours = params.link_hours;
          const base = params.connection === "local" ? "/chat/project/open/key" : settings.sharing.public_url;
          return {url: base + "#signin=" + params.account};
        }
        if (method === "revoke_chat_signin") return {};
        throw new Error(method);
      }};
      render();
    }""", [public, memory, running])
    return public, local


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize(("memory", "theme", "width"), [
    (False, "dark", 1280), (True, "light", 1280), (False, "light", 700), (True, "dark", 700),
])
def test_channel_links_are_reused_by_both_open_chat_actions(editor, memory, theme, width, running):
    page = editor
    page.set_viewport_size({"width": width, "height": 780})
    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
    public, _ = _open_sharing_settings(page, memory, running=running)
    section = page.locator("#channelSharing")
    assert section.get_by_role("button", name="Open chat").count() == 0
    lifetime = section.get_by_role("combobox", name="Link lifetime")
    assert lifetime.locator("option").all_text_contents() == ["24 hours", "48 hours", "72 hours"]
    assert lifetime.input_value() == "24"
    lifetime.select_option("72")
    if memory:
        section.get_by_role("button", name="Choose visitor account").click()
        section.get_by_role("option", name="Alex").click()
        section.get_by_role("button", name="Create sign-in link").click()
    else:
        section.get_by_role("button", name="Start sharing").click()
    expected = public + ("#signin=Alex" if memory else "")
    label = "Private sign-in link" if memory else "Shared chat URL"
    field = section.get_by_label(label)
    field.wait_for()
    assert page.evaluate("sharedHours") == (None if memory else 72)
    assert section.get_by_text("Expires ", exact=False).count() == int(not memory)
    assert field.input_value() == expected
    assert field.evaluate("el => el.readOnly")
    assert section.evaluate("el => el.scrollWidth <= el.clientWidth")
    section.get_by_role("button", name="Copy link").click()
    assert page.evaluate("copied") == expected
    assert section.get_by_role("button", name="Stop sharing").is_enabled()
    assert not section.get_by_text("Open chat", exact=True).count()
    if not running:
        assert page.locator("#chatOpen").is_hidden()
        assert section.get_by_text("once you start the server").is_visible()
        page.get_by_role("button", name="Start server", exact=True).click()
        page.get_by_role("button", name="Stop server", exact=True).wait_for()
        assert field.input_value() == expected
        assert section.get_by_text("once you start the server").count() == 0
    with page.context.expect_page() as opened:
        page.locator("#chatOpen").click()
    opened.value.wait_for_url(expected)
    opened.value.close()
    page.get_by_role("button", name="Chat options").click()
    dialog = page.get_by_role("dialog", name="Open chat")
    assert dialog.get_by_label(label).input_value() == expected
    assert page.evaluate("Array.from(document.querySelectorAll('[id]'), e => e.id).filter(id => /^(share|launch)/.test(id))"
                         ".every((id, i, ids) => ids.indexOf(id) === i)")
    if memory:
        assert dialog.get_by_role("radio", name="Remote access").is_checked()
        assert dialog.get_by_label("Stable account ID").input_value() == "Alex"
        assert page.evaluate("issuedHours") == 72
        assert dialog.get_by_label("Link lifetime").input_value() == "72"
        dialog.get_by_label("Link lifetime").select_option("24")
        assert dialog.get_by_text("The current link expires 72 hours after creation.", exact=False).is_visible()
        page.evaluate("Date.now = () => new Date().getTime() + 48 * 3600 * 1000")
    with page.context.expect_page() as opened:
        dialog.locator("#launchLink").get_by_role("button", name="Open chat").click()
    opened.value.wait_for_url(expected)
    opened.value.close()
    page.keyboard.press("Escape")
    assert page.evaluate("[tunnelsStarted, linksCreated, localOpens]") == [1, int(memory), 0]
    if memory:
        section.get_by_role("button", name="Revoke sign-in").click()
        page.locator("#confirmWord").fill("revoke")
        page.locator('[data-answer="yes"]').click()
        section.get_by_text("Sign-in revoked for Alex.").wait_for()
        assert field.is_hidden()
        page.locator("#chatOpen").click()
        assert dialog.get_by_label(label).is_hidden()
        page.keyboard.press("Escape")
    section.get_by_role("button", name="Stop sharing").click()
    assert section.get_by_role("button", name="Copy link").count() == 0
    assert page.evaluate("document.activeElement.id") == ("shareAccount" if memory else "sharePublish")
    assert page.evaluate("[tunnelsStarted, linksCreated]") == [1, int(memory)]


@pytest.mark.parametrize("memory", [False, True])
def test_chat_options_offer_one_link_and_reuse_the_tunnel(editor, memory):
    page = editor
    public, local = _open_sharing_settings(page, memory)
    menu = page.get_by_role("button", name="Chat options")
    shortcut = page.locator("#chatOpen")
    (shortcut if memory else menu).click()
    dialog = page.get_by_role("dialog", name="Open chat")
    dialog.get_by_text("Temporary Cloudflare tunnel", exact=False).first.wait_for()
    assert dialog.locator("#launchOrigin, #launchPort").count() == 0
    lifetime = dialog.get_by_role("combobox", name="Link lifetime")
    assert lifetime.locator("option").all_text_contents() == ["24 hours", "48 hours", "72 hours"]
    assert lifetime.input_value() == "24"
    lifetime.select_option("48")
    assert page.locator("#chatShareMode, #chatOrigin, #chatPort").count() == 0
    copy = dialog.get_by_role("button", name="Copy link")
    assert copy.is_hidden()
    inline = page.locator("#channelSharing")
    assert inline.locator(".chat-sharing").count() == (2 if memory else 1)
    assert not inline.get_by_text("Open chat", exact=True).count()

    def check_copyable(field, expected):
        assert field.input_value() == expected
        open_button = dialog.locator("#launchLink").get_by_role("button", name="Open chat")
        assert not copy.evaluate("el => el.classList.contains('success')")
        assert copy.bounding_box()["y"] == pytest.approx(open_button.bounding_box()["y"], abs=1)
        assert copy.bounding_box()["x"] > open_button.bounding_box()["x"]
        page.evaluate("window.copied = null")
        copy.click()
        assert page.evaluate("window.copied") == expected
        field.click()
        assert field.evaluate("el => el.readOnly && el.selectionStart === 0 && el.selectionEnd === el.value.length")

    def open_link(button, expected):
        with page.context.expect_page() as opened:
            button.click()
        tab = opened.value
        tab.wait_for_url(expected)
        assert tab.evaluate("window.opener === null")
        tab.close()

    if not memory:
        assert dialog.locator("#launchAccount, #launchSigninLink").count() == 0
        assert dialog.get_by_text("Local only", exact=True).is_visible()
        note = dialog.get_by_text("New shared links may take a few minutes to work the first time.")
        assert note.is_hidden()
        assert dialog.get_attribute("aria-describedby") is None
        assert dialog.get_by_role("button", name="Start sharing").is_enabled()
        local_row = dialog.get_by_role("group", name="Local only")
        local_button = local_row.get_by_role("button", name="Open chat", exact=True)
        open_link(local_button, local)
        assert page.evaluate("tunnelsStarted") == 0
        dialog.get_by_role("button", name="Start sharing").click()
        assert page.evaluate("sharedHours") == 48
        assert dialog.get_by_text("Expires ", exact=False).is_visible()
        for width in (1280, 360):
            page.set_viewport_size({"width": width, "height": 740})
            link = dialog.locator("#launchPublicUrl")
            check_copyable(link, public)
            stop = dialog.get_by_role("button", name="Stop sharing").bounding_box()
            assert stop["x"] == pytest.approx(link.bounding_box()["x"], abs=1)
            assert stop["y"] > copy.bounding_box()["y"] + copy.bounding_box()["height"]
            assert note.is_visible()
            assert dialog.get_attribute("aria-describedby") == "chatOptionsNote"
            open_link(local_button, local)
            remote_row = dialog.get_by_role("group", name="Remote access")
            open_link(remote_row.get_by_role("button", name="Open chat", exact=True), public)
            page.keyboard.press("Escape")
            assert inline.locator("#sharePublicUrl").input_value() == public
            inline.get_by_role("button", name="Copy link").click()
            assert page.evaluate("window.copied") == public
            open_link(shortcut, public)
            menu.click()
        dialog.get_by_role("button", name="Stop sharing").click()
        assert lifetime.input_value() == "48"
        assert local_button.is_visible()
        assert note.is_hidden()
        assert page.evaluate("[linksCreated, tunnelsStarted]") == [0, 1]
        return

    assert dialog.get_by_text("Visitor sign-in", exact=True).is_visible()
    local_only = dialog.get_by_role("radio", name="Local only")
    remote = dialog.get_by_role("radio", name="Remote access")
    note = dialog.get_by_text("a few minutes")
    assert local_only.is_checked() and not remote.is_checked()
    assert note.is_hidden()
    assert dialog.get_by_role("button", name="Open chat").count() == 0
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [0, 0]
    assert dialog.get_by_role("button", name="Start sharing").count() == 0
    dialog.get_by_role("button", name="Choose visitor account").click()
    dialog.get_by_role("option", name="Alex").click()
    create = dialog.get_by_role("button", name="Create sign-in link")
    assert create.evaluate("el => el.classList.contains('success')")
    create.click()
    dialog.locator("#launchOpenSignin").wait_for()
    check_copyable(dialog.locator("#launchSigninLink"), local + "#signin=Alex")
    assert page.evaluate("issuedHours") == 48
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [1, 0]
    open_link(dialog.get_by_role("button", name="Open chat"), local + "#signin=Alex")
    page.keyboard.press("Escape")
    open_link(shortcut, local + "#signin=Alex")
    menu.click()
    assert local_only.is_checked()
    remote.check()
    assert note.is_visible()
    assert dialog.locator("#launchSigninLink").is_hidden()
    assert copy.is_hidden()
    assert create.evaluate("el => el.classList.contains('success')")
    local_only.check()
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [1, 0]
    remote.check()
    create.click()
    dialog.locator("#launchOpenSignin").wait_for()
    assert not create.evaluate("el => el.classList.contains('success')")
    assert dialog.locator("#launchOpenSignin").evaluate("el => el.classList.contains('success')")
    dialog.get_by_role("button", name="Close chat options").click()
    assert inline.locator("#shareSigninLink").input_value() == public + "#signin=Alex"
    inline.get_by_role("button", name="Copy link").click()
    assert page.evaluate("window.copied") == public + "#signin=Alex"
    open_link(shortcut, public + "#signin=Alex")
    assert dialog.count() == 0
    menu.click()
    assert dialog.locator("#launchAccount").input_value() == "Alex"
    assert remote.is_checked()
    assert dialog.locator("#launchPublicUrl, #launchOpenLink").count() == 0
    check_copyable(dialog.locator("#launchSigninLink"), public + "#signin=Alex")
    assert not create.evaluate("el => el.classList.contains('success')")
    local_only.check()
    assert dialog.locator("#launchSigninLink").is_hidden()
    remote.check()
    open_link(dialog.get_by_role("button", name="Open chat"), public + "#signin=Alex")
    assert page.evaluate("linksCreated") == 2
    dialog.get_by_role("button", name="Revoke sign-in").click()
    page.locator('[data-answer="no"]').click()
    assert dialog.locator("#launchSigninLink").input_value() == public + "#signin=Alex"
    dialog.get_by_role("button", name="Revoke sign-in").click()
    page.locator("#confirmWord").fill("revoke")
    page.locator('[data-answer="yes"]').click()
    dialog.get_by_text("Sign-in revoked for Alex.").wait_for()
    assert dialog.locator("#launchOpenSignin").is_hidden()
    assert copy.is_hidden()
    assert create.evaluate("el => el.classList.contains('success')")
    page.keyboard.press("Escape")
    assert dialog.count() == 0
    assert menu.evaluate("el => document.activeElement === el")
    assert inline.get_by_role("button", name="Copy link").count() == 0
    assert inline.get_by_role("button", name="Stop sharing").is_visible()
    assert page.locator("#sbWorkflow .active").inner_text() == "Channels"
    shortcut.click()
    dialog.get_by_role("button", name="Stop sharing").wait_for()
    assert dialog.get_by_role("button", name="Stop sharing").is_visible()
    assert dialog.locator("#launchPublicUrl, #launchOpenLink").count() == 0
    assert dialog.locator("#launchAccount").input_value() == "Alex"
    assert dialog.locator("#launchSigninLink").input_value() == ""
    assert dialog.locator("#launchOpenSignin").is_hidden()
    assert page.evaluate("linksCreated") == 2
    assert page.evaluate("tunnelsStarted") == 1
    local_only.check()
    assert note.is_hidden()
    create.click()
    dialog.locator("#launchOpenSignin").wait_for()
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [3, 1]
    dialog.get_by_role("button", name="Stop sharing").click()
    assert create.is_enabled()
    assert dialog.get_by_role("button", name="Stop sharing").count() == 0
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    page.keyboard.press("Escape")
    assert inline.get_by_label("Link lifetime").input_value() == "48"
    open_link(shortcut, local + "#signin=Alex")


def test_expiring_anonymous_link_disappears_from_both_sharing_forms(editor):
    page = editor
    page.clock.install()
    _open_sharing_settings(page, False)
    section = page.locator("#channelSharing")
    section.get_by_label("Link lifetime").select_option("48")
    page.get_by_role("button", name="Chat options").click()
    dialog = page.get_by_role("dialog", name="Open chat")
    assert dialog.get_by_label("Link lifetime").input_value() == "48"
    dialog.get_by_role("button", name="Start sharing").click()
    dialog.get_by_role("button", name="Copy link").wait_for()
    page.clock.fast_forward("25:00:00")
    assert dialog.get_by_role("button", name="Copy link").is_visible()
    page.clock.fast_forward("23:00:00")
    assert dialog.get_by_role("button", name="Start sharing").is_visible()
    assert not dialog.get_by_role("button", name="Copy link").count()
    page.keyboard.press("Escape")
    assert section.get_by_role("button", name="Start sharing").is_visible()
    assert not section.get_by_role("button", name="Copy link").count()
    assert page.evaluate("tunnelsStarted") == 1


def test_sign_in_waits_for_remote_access_and_reuses_it_for_new_links(editor):
    page = editor
    page.evaluate("""() => {
      workflow.input = "chat_server";
      session.serverActive = true;
      const settings = {builtin: true, running: true, sharing: {}, admission: "anyone", allow_from: [],
        memory: {enabled: true}};
      channelInfo("chat_server").settings = structuredClone(settings);
      window.requests = [];
      session.conn = {async request(method, params) {
        if (method === "get_channel") return structuredClone(settings);
        if (method === "list_memory_users") return {users: []};
        window.requests.push(method);
        if (method === "publish_chat") {
          if (window.requests.length === 1) throw new Error("Tunnel unavailable");
          settings.sharing = {public_url: "https://shared.test/chat/", temporary: true};
          return structuredClone(settings);
        }
        if (method === "chat_signin") return {url: settings.sharing.public_url + "#signin=" + params.account};
        throw new Error(method);
      }};
      render();
    }""")
    page.get_by_role("button", name="Chat options").click()
    dialog = page.get_by_role("dialog", name="Open chat")
    dialog.get_by_text("starts a temporary Cloudflare tunnel", exact=False).wait_for()
    dialog.get_by_role("radio", name="Remote access").check()
    create = dialog.get_by_role("button", name="Create sign-in link")
    create.click()
    assert page.evaluate("requests") == []
    account = dialog.locator("#launchAccount")
    account.fill("alex")
    create.click()
    dialog.get_by_text("Tunnel unavailable", exact=False).wait_for()
    assert page.evaluate("requests") == ["publish_chat"]
    assert dialog.get_by_role("button", name="Open chat").count() == 0
    for visitor in ["alex", "sam"]:
        account.fill(visitor)
        create.click()
        dialog.locator("#launchOpenSignin").wait_for()
        assert dialog.locator("#launchSigninLink").input_value() == "https://shared.test/chat/#signin=" + visitor
        assert dialog.locator("#launchPublicUrl, #launchOpenLink").count() == 0
    assert page.evaluate("requests") == ["publish_chat", "publish_chat", "chat_signin", "chat_signin"]


def test_chat_options_drop_expired_sign_in_and_ended_tunnel_links(editor):
    page = editor
    page.evaluate("""() => {
      workflow.input = "chat_server";
      session.serverActive = true;
      const settings = {builtin: true, running: true, admission: "anyone", allow_from: [],
        sharing: {public_url: "https://shared.test/chat/", temporary: true}, memory: {enabled: true}};
      channelInfo("chat_server").settings = structuredClone(settings);
      window.sharing = settings.sharing;
      session.conn = {async request(method) {
        if (method === "get_channel") return structuredClone(settings);
        if (method === "list_memory_users") return {users: []};
        if (method === "chat_signin") return {url: (settings.sharing.public_url || "/chat/local/") + "#signin=test"};
        throw new Error(method);
      }};
      render();
    }""")
    menu = page.get_by_role("button", name="Chat options")
    dialog = page.get_by_role("dialog", name="Open chat")
    menu.click()
    dialog.get_by_role("radio", name="Remote access").check()
    dialog.locator("#launchAccount").fill("alex")

    def reopen_after(change):
        dialog.get_by_role("button", name="Create sign-in link").click()
        dialog.locator("#launchOpenSignin").wait_for()
        page.keyboard.press("Escape")
        page.evaluate(change)
        page.locator("#chatOpen").click()
        assert dialog.locator("#launchAccount").input_value() == "alex"
        assert dialog.locator("#launchSigninLink").input_value() == ""
        assert dialog.locator("#launchOpenSignin").is_hidden()

    reopen_after("Date.now = () => new Date().getTime() + 24 * 60 * 60 * 1000")
    assert dialog.get_by_role("button", name="Stop sharing").is_visible()
    assert dialog.locator("#launchPublicUrl, #launchOpenLink").count() == 0
    reopen_after('sharing.public_url = ""')
    assert dialog.locator("#launchPublicUrl, #launchOpenLink").count() == 0
    assert dialog.get_by_text("starts a temporary Cloudflare tunnel", exact=False).is_visible()
    dialog.get_by_role("radio", name="Local only").check()
    reopen_after("Date.now = () => new Date().getTime() + 48 * 60 * 60 * 1000")
    assert dialog.get_by_role("radio", name="Local only").is_checked()
    assert dialog.get_by_text("a few minutes").is_hidden()


@pytest.mark.parametrize(("memory", "theme", "width"), [(False, "light", 700), (True, "dark", 1280)])
def test_channel_offers_remote_controls_before_any_visitor_has_memory(editor, memory, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 740})
    page.evaluate("""([enabled, theme]) => {
      document.documentElement.dataset.theme = theme;
      workflow.input = "chat_server";
      view.panel = "channel";
      view.channel = "chat_server";
      const info = channelInfo("chat_server");
      info.settings = {builtin: true, running: false, sharing: {}, admission: "anyone", allow_from: [], memory: {enabled}};
      saveWorkflow = async () => {};
      window.visitorLookups = 0;
      session.conn = {async request(method) {
        if (method === "needs_unlock") return {needed: false};
        if (method === "start_server") return {};
        if (method === "get_channel") return {...info.settings, running: true, sharing: {}};
        if (method === "list_memory_users") {
          window.visitorLookups++;
          return {users: []};
        }
        if (method === "chat_signin") return {url: "/chat/visitor/#signin=sample"};
        if (method === "list_schedules") return {schedules: []};
        throw new Error(method);
      }};
      render();
    }""", [memory, theme])
    assert page.locator("#chatHosting").is_enabled()
    assert page.locator("#channelSharing").get_by_role(
        "button", name="Create sign-in link" if memory else "Start sharing").is_enabled()
    page.get_by_role("button", name="Start server", exact=True).click()
    page.get_by_role("button", name="Stop server", exact=True).wait_for()
    assert page.locator("#sbWorkflow .active").inner_text() == "Channels"
    assert "Visitors" not in page.locator("#sbSystem").inner_text()
    assert page.locator("#chatHosting").is_disabled()
    sharing = page.locator("#channelSharing")
    assert sharing.get_by_text("Remote access", exact=True).is_visible()
    assert sharing.get_by_role("button", name="Open chat", exact=True).count() == 0
    assert sharing.get_by_text("Visitor sign-in", exact=True).count() == int(memory)
    assert page.evaluate("visitorLookups") == int(memory)
    page.get_by_role("button", name="Chat options").click()
    dialog = page.get_by_role("dialog", name="Open chat")
    dialog.get_by_text("Temporary Cloudflare tunnel", exact=False).first.wait_for()
    note = dialog.get_by_text("a few minutes")
    assert note.is_hidden()
    if memory:
        assert dialog.get_by_role("radio", name="Local only").is_checked()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert dialog.get_by_role("button", name="Open chat", exact=True).count() == int(not memory)
    assert dialog.get_by_text("Visitor sign-in", exact=True).count() == int(memory)
    assert page.evaluate("visitorLookups") == 2 * int(memory)
    if memory:
        dialog.locator("#launchAccount").fill("alex")
        dialog.locator("#launchSignin").click()
        assert dialog.locator("#launchSigninLink").input_value().endswith("#signin=sample")
        dialog.locator("#launchAccount").fill("ben")
        assert dialog.locator("#launchSigninLink").input_value() == ""
        assert dialog.locator("#launchOpenSignin").is_hidden()
    else:
        assert dialog.locator("#launchAccount, #launchSigninLink").count() == 0
    page.keyboard.press("Escape")
    assert sharing.get_by_text("Remote access", exact=True).is_visible()
    assert sharing.get_by_role("button", name="Copy link").count() == 0
    assert page.locator("#channelAdmission").is_enabled()
    assert page.locator("#channelMaxOpen").is_enabled()


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_shell_warning_follows_the_saved_grant_and_emit_is_automatic(editor, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 800})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      workflow.tasks[0].agent.tools = [];
      renderDetail();
    }""", theme)
    grants = "workflowIntoGraph().nodes[0].spec.config.allowed_tools"
    assert page.evaluate(grants) == ["Emit"]
    warning = page.locator(".shell-warning")
    assert warning.count() == 0
    page.locator("#addToolBtn").click()
    page.locator("#dropdownPortal").get_by_text("Run shell commands", exact=True).click()
    dialog = page.locator(".confirm-card")
    assert "arbitrary shell commands" in dialog.inner_text()
    assert page.evaluate(grants) == ["Emit"]
    dialog.get_by_text("Cancel", exact=True).click()
    assert page.evaluate(grants) == ["Emit"]
    assert warning.count() == 0
    page.locator("#addToolBtn").click()
    page.locator("#dropdownPortal").get_by_text("Run shell commands", exact=True).click()
    page.locator("#confirmWord").fill("yes")
    assert dialog.locator('[data-answer="yes"]').is_disabled()
    page.locator("#confirmWord").fill("Bash")
    dialog.locator('[data-answer="yes"]').click()
    assert warning.is_visible()
    assert "without asking" in warning.inner_text()
    assert warning.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate(grants) == ["Emit", "Bash"]
    page.evaluate("graphIntoWorkflow(workflowIntoGraph()); renderDetail()")
    assert warning.is_visible()
    page.locator('[data-tool="Bash"]').click()
    assert warning.count() == 0
    assert page.evaluate(grants) == ["Emit"]
    page.evaluate("session.serverActive = true; renderDetail()")
    page.locator("#addToolBtn").click()
    assert page.locator("#dropdownPortal").get_by_text("Run shell commands", exact=True).is_disabled()


def test_prompt_grows_without_moving_advanced_settings(editor):
    page = editor
    prompt = page.locator("#promptInput")
    settings = page.locator(".agent-more .prop-card")
    cards = [card.bounding_box() for card in settings.all()]
    original = prompt.bounding_box()
    assert original["y"] + original["height"] == pytest.approx(cards[-1]["y"] + cards[-1]["height"])

    prompt.fill("\n".join(f"Line {i}" for i in range(50)))
    assert prompt.bounding_box()["height"] == pytest.approx(2 * original["height"], abs=1)
    assert [card.bounding_box() for card in settings.all()] == cards
    assert prompt.evaluate("input => input.scrollHeight > input.clientHeight")


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_task_tabs_and_settings_share_controls_and_fit_the_panel(editor, theme, width):
    page = editor
    errors = []
    page.on("pageerror", lambda error: errors.append(error.stack))
    page.set_viewport_size({"width": width, "height": 830})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      workflow.input = "chat_server";
      workflow.tasks[0].agent.canInteract = true;
      workflow.tasks[0].agent.memoryInstructions = DEFAULT_MEMORY_INSTRUCTIONS;
      workflow.egressAllowlist = ["docs.example.com"];
      mcp.servers = [{name: "lookup", host: "example.com", url: "https://example.com",
                      approved: true, tools: [], secret: "", header: "", query: ""}];
      for (const key of Object.keys(CHANNELS)) {
        channelInfo(key).settings = {allow_from: [], admission: "anyone", builtin: key === "chat_server",
          memory: {enabled: true, max_profile_chars: 4000, max_facts: 200, compaction: {schedule: newCompactionSchedule()}}};
      }
      memoryPage.users = [];
      Object.assign(sourcesView, {node: "agent", tab: "index", listing: {
        sources: [{name: "notes", files: 1, bytes: 100}], embedding_models: []}});
      session.conn = {
        sayGoodbye() {},
        async request(method, params) {
          if (method === "preview_schedule") return {next: [1800000000]};
          if (method === "time_zone_offsets") return {offsets: {UTC: 0}, problems: {}};
          throw new Error(method);
        },
      };
      renderDetail();
    }""", theme)

    def style(selector):
        return page.locator(selector).first.evaluate("""element => {
          const css = getComputedStyle(element);
          return [css.fontFamily, css.fontSize, css.fontWeight, css.borderRadius, css.backgroundColor, css.color];
        }""")

    control = style("#modelBtn")
    label = style(".prop-card-label")
    prompt = style("#promptInput")
    for panel, selector in [
        ("task:agent", "#acceptUserSelect"), ("task:graph", ".graph-wrap"),
        ("task:sources", "#srcSearch0"), ("task:code", ".code-tabs"),
        ("task:memory", "#compactionModel"), ("task:test", ".test-card"),
        ("task:schedules", "#schRepeat0"), ("settings", "#wfName"), ("allowlist", "[data-allow]"),
        ("channels", ".channel-row"), ("channel:chat_server", "#chatHosting"),
        ("channel:telegram", "#channelAdmission"), ("channel:discord", "#channelAdmission"),
        ("channel:slack", "#channelAdmission"), ("mcp", "#mcpNewUrl"), ("mcpServer", "#mcpUrl"),
        ("system", "#sysTheme"), ("jobs", ".dt-title"), ("problems", ".dt-title"),
    ]:
        page.evaluate("""name => {
          const [panel, key] = name.split(":");
          Object.assign(view, {panel, tab: key, channel: key, mcpServer: "lookup"});
          renderDetail();
          if (key === "schedules") document.getElementById("addSchedule").click();
        }""", panel)
        assert page.locator(selector).first.is_visible(), panel
        assert page.locator(".dt-body").evaluate("body => body.scrollWidth <= body.clientWidth + 1"), panel
        if panel == "task:memory":
            assert style("#memoryInstructions") == prompt
            assert style("#compactionInstructions") == prompt
            assert style(".field-label") == label
            assert page.locator("#memoryMaxProfile").input_value() == "4,000"
            assert page.locator("#compactionRepeat").is_visible()
            assert page.locator("#compactionAt").input_value() == "03:00"
            assert page.locator('input[type="checkbox"], details').count() == 0
            assert page.locator("#memoryInstructions").evaluate("el => el.scrollHeight <= el.clientHeight")
        if page.locator(selector).first.evaluate("el => el.matches(':is(.settings-input,.prop-input):not(.mono)')"):
            assert style(selector) == control, panel
    assert not errors
