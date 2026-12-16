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
