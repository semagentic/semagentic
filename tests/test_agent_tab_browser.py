"""Browser layout checks for the workflow editor's Agent tab."""

from pathlib import Path

import pytest


def test_prompt_grows_without_moving_advanced_settings():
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

            prompt = page.locator("#promptInput")
            settings = page.locator(".agent-more .prop-card")
            cards = [card.bounding_box() for card in settings.all()]
            original = prompt.bounding_box()
            assert original["y"] + original["height"] == pytest.approx(cards[-1]["y"] + cards[-1]["height"])

            prompt.fill("\n".join(f"Line {i}" for i in range(50)))
            assert prompt.bounding_box()["height"] == pytest.approx(2 * original["height"], abs=1)
            assert [card.bounding_box() for card in settings.all()] == cards
            assert prompt.evaluate("input => input.scrollHeight > input.clientHeight")
