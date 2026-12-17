"""Browser layout checks for the workflow editor."""

from pathlib import Path

import pytest


@pytest.fixture
def editor():
    playwright = pytest.importorskip("playwright.sync_api", reason="optional browser verification")
    web = Path(__file__).resolve().parents[1] / "semagentic/web"
    with playwright.sync_playwright() as p:
        if not Path(p.chromium.executable_path).is_file():
            pytest.skip("optional Chromium browser is not installed")
        with p.chromium.launch(executable_path=p.chromium.executable_path) as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 740})

            def serve_asset(route):
                name = route.request.url.rsplit("/", 1)[-1] or "index.html"
                if name == "app.js":
                    app = (web / name).read_text(encoding="utf-8")
                    route.fulfill(body=app.removesuffix("enterApp();\n"), content_type="text/javascript")
                else:
                    route.fulfill(path=web / name)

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
      const users = [
        {user_id: "one", account_label: "alex", facts: 2},
        {user_id: "two", account_label: "riley", facts: 0},
        {user_id: "three", email: "external@example.com", facts: 1},
      ];
      session.conn = {async request(method) {
        if (method === "get_channel") return {builtin: true, running: true, sharing: {}, allow_from: [], admission: "anyone"};
        if (method === "list_memory_users") return {users};
        throw new Error(method);
      }};
      selectChannel("chat_server");
    }""", theme)
    assert page.locator("#sbWorkflow .active").inner_text() == "Channels"
    assert page.locator(".dt-title").inner_text() == "Chat server"
    field = page.get_by_role("combobox", name="Stable account ID")
    menu = page.get_by_role("listbox", name="Visitor accounts")
    page.get_by_role("button", name="Choose visitor account").click()
    assert menu.get_by_role("option").all_text_contents() == ["alex", "riley"]
    box, popup = field.bounding_box(), menu.bounding_box()
    assert popup["x"] == pytest.approx(box["x"], abs=1)
    assert popup["width"] == pytest.approx(box["width"], abs=1)
    assert 0 <= popup["y"] - box["y"] - box["height"] <= 6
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
    page.locator(".dt-title").click()
    assert not menu.is_visible()
    assert page.locator(".dt-body").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator("#sbSystem").get_by_text("History", exact=True).click()
    assert page.locator("#sbSystem .active").inner_text() == "History"
    assert page.locator(".dt-title").inner_text() == "History"
    page.locator("#sbSystem").get_by_text("Visitors", exact=True).click()
    assert page.locator("#sbSystem .active").inner_text() == "Visitors"
    assert page.locator("#chatAccount, #chatSignin, #chatRevokeSignin").count() == 0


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


def test_sign_in_works_in_chat_server_before_any_visitor_has_memory(editor):
    page = editor
    page.evaluate("""() => {
      workflow.input = "chat_server";
      view.panel = "channel";
      view.channel = "chat_server";
      const info = channelInfo("chat_server");
      info.settings = {builtin: true, running: false, admission: "anyone", allow_from: []};
      saveWorkflow = async () => {};
      session.conn = {async request(method) {
        if (method === "needs_unlock") return {needed: false};
        if (method === "start_server") return {};
        if (method === "get_channel") return {...info.settings, running: true, sharing: {}};
        if (method === "list_memory_users") return {users: []};
        if (method === "chat_signin") return {url: "/chat/visitor/#signin=sample"};
        if (method === "list_schedules") return {schedules: []};
        throw new Error(method);
      }};
      render();
    }""")
    assert page.locator("#chatAccount").is_disabled()
    page.get_by_role("button", name="Start server", exact=True).click()
    page.get_by_role("button", name="Stop server", exact=True).wait_for()
    assert page.locator("#sbWorkflow .active").inner_text() == "Channels"
    assert "Visitors" not in page.locator("#sbSystem").inner_text()
    assert page.locator("#chatAccount").is_enabled()
    page.locator("#chatAccount").fill("alex")
    page.locator("#chatSignin").click()
    assert page.locator("#chatSigninLink").input_value().endswith("#signin=sample")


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
