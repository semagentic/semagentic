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


@pytest.mark.parametrize(("theme", "width"), [("dark", 1280), ("light", 700)])
def test_visitor_account_menu_stays_with_the_input(editor, theme, width):
    page = editor
    page.set_viewport_size({"width": width, "height": 740})
    page.evaluate("""theme => {
      document.documentElement.dataset.theme = theme;
      workflow.input = "chat_server";
      channelInfo("chat_server").settings = {builtin: true, running: true, sharing: {}};
      memoryPage.users = [
        {user_id: "one", account_label: "alex", facts: 2},
        {user_id: "two", account_label: "riley", facts: 0},
        {user_id: "three", email: "external@example.com", facts: 1},
      ];
      view.panel = "users";
      render();
    }""", theme)
    assert page.locator("#sbSystem .active").inner_text() == "Visitors"
    assert page.locator(".dt-title").inner_text() == "Visitors"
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
    assert page.locator("#usersBody").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator("#sbSystem").get_by_text("History", exact=True).click()
    assert page.locator("#sbSystem .active").inner_text() == "History"
    assert page.locator(".dt-title").inner_text() == "History"
    page.locator("#sbSystem").get_by_text("Visitors", exact=True).click()
    assert field.is_visible()


def test_start_server_keeps_visitors_open_and_enables_sign_in(editor):
    page = editor
    page.evaluate("""() => {
      workflow.input = "chat_server";
      view.panel = "users";
      memoryPage.users = [];
      const info = channelInfo("chat_server");
      info.settings = {builtin: true, running: false};
      saveWorkflow = async () => {};
      session.conn = {async request(method) {
        if (method === "needs_unlock") return {needed: false};
        if (method === "start_server") return {};
        if (method === "get_channel") return {builtin: true, running: true, sharing: {}};
        if (method === "list_schedules") return {schedules: []};
        throw new Error(method);
      }};
      render();
    }""")
    assert page.locator("#chatAccount").is_disabled()
    page.get_by_role("button", name="Start server", exact=True).click()
    page.get_by_role("button", name="Stop server", exact=True).wait_for()
    assert page.locator("#sbSystem .active").inner_text() == "Visitors"
    assert page.locator("#chatAccount").is_enabled()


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
