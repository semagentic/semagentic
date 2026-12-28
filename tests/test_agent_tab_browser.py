"""Browser checks for editor grants, visitor memory and chat access."""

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
            }""")
            yield page


def test_system_settings_show_the_connected_server_version_before_workflow_start(editor, monkeypatch):
    from semagentic import __version__
    from semagentic.root.project import claim_first_attach
    from test_session_lifetime import _Server

    claim_first_attach()
    monkeypatch.setattr("semagentic.root.server.egress_proxy_for", lambda: None)
    srv = _Server(monkeypatch)
    try:
        editor.goto(srv.listener.url)
        editor.locator("#gate").wait_for(state="hidden", timeout=5000)
        system = editor.locator("#sbSystem")
        assert system.get_by_text("About", exact=True).count() == 0
        system.get_by_text("Settings", exact=True).click()
        panel = editor.locator("#detailPanel")
        assert panel.get_by_text("Semagentic version", exact=True).is_visible()
        assert panel.get_by_text(__version__, exact=True).is_visible()
        keys = panel.locator(".settings-key").all_inner_texts()
        assert [key.strip() for key in keys[:4]] == ["Project", "Semagentic version", "Theme", "History policy"]
    finally:
        editor.close()
        srv.stop()


def test_visitor_account_selection_excludes_external_identities(editor):
    page = editor
    page.evaluate("""() => {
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
    }""")
    inline = page.locator("#channelSharing")
    inline.locator("#shareAccountToggle").click()
    inline.get_by_role("option", name="alex").click()
    assert inline.locator("#shareAccount").input_value() == "alex"
    page.locator("#chatOptions").click()
    dialog = page.get_by_role("dialog")
    field = dialog.locator("#launchAccount")
    menu = dialog.get_by_role("listbox")
    dialog.locator("#launchAccountToggle").click()
    assert sorted(menu.get_by_role("option").all_text_contents()) == ["alex", "riley"]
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


def test_visitor_memory_documents(editor):
    page = editor
    page.evaluate("""() => {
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
    }""")
    page.locator('[data-memory-user="ana"]').click()
    pane = page.locator("#memoryDocumentBody")
    profile = page.locator('[data-memory-doc=""]')
    toggle = page.locator("#memoryMarkdown")
    assert "Preferences" in pane.inner_text() and "Morning trips" in pane.inner_text()
    assert profile.get_attribute("aria-current") == "true"
    toggle.click()
    assert pane.text_content() == "## Preferences\nMorning trips"
    page.locator("#memoryEditProfile").click()
    draft = page.locator("#memoryProfile")
    draft.fill("## Travel\nPrefer trains")
    search = page.get_by_role("searchbox")
    search.fill("RAIL")
    assert page.locator("#memoryFacts button").count() == 1
    page.locator("#memoryFacts button").click()
    assert pane.inner_text() == "Likes trains."
    toggle.click()
    assert pane.text_content() == "---\ncategory: Travel\n---\nLikes **trains**."
    assert toggle.get_attribute("aria-pressed") == "false"
    page.evaluate("saved.facts[0].text = 'Prefers **night trains**.'")
    page.locator("#memoryUsersRefresh").click()
    assert pane.text_content() == "---\ncategory: Travel\n---\nPrefers **night trains**."
    profile.click()
    assert draft.input_value() == "## Travel\nPrefer trains"
    search.fill("boats")
    assert page.locator("#memoryFacts button").count() == 0
    page.locator("#memorySaveProfile").click()
    assert "Prefer trains" in pane.inner_text()
    assert page.evaluate("saved.profile") == "## Travel\nPrefer trains"
    page.locator("#memoryEditProfile").click()
    draft.fill("discard")
    page.locator("#memoryCancelProfile").click()
    assert "Prefer trains" in pane.inner_text()
    page.evaluate("saved.profile = ''")
    page.locator("#memoryUsersRefresh").click()
    assert pane.text_content() == ""
    toggle.click()
    assert pane.text_content() == ""
    page.locator("#memoryEditProfile").click()
    assert draft.input_value() == ""
    page.locator("#memoryCancelProfile").click()
    page.evaluate("saved.facts = []")
    page.locator("#memoryUsersRefresh").click()
    assert page.locator("#memoryFacts button").count() == 0


def test_forget_targets_the_expanded_visitor_and_requires_confirmation(editor):
    page = editor
    page.evaluate("""() => {
      view.panel = "users";
      setMemoryUsers([
        {user_id: "ana", account_label: "Ana", facts: 0},
        {user_id: "ben", account_label: "Ben", facts: 1},
      ]);
      window.forgotten = [];
      session.conn = {async request(method, {user_id}) {
        if (method === "get_user_memory")
          return {profile: "", facts: [{id: "f_1", text: "Likes trains.", tags: []}], unreadable: []};
        if (method === "forget_user_memory") {
          forgotten.push(user_id);
          return {users: memoryPage.users.filter(user => user.user_id !== user_id)};
        }
        throw new Error(method);
      }};
      render();
    }""")
    row = page.locator('[data-memory-user="ben"]')
    visitors = page.locator("#sbSystem").get_by_text("Visitors", exact=True)
    assert visitors.is_visible()
    row.click()
    page.locator("#memoryFacts button").click()
    forget = page.locator("#memoryForget")
    forget.click()
    dialog = page.get_by_role("dialog")
    confirm = dialog.get_by_role("button", name="Forget visitor")
    assert confirm.is_disabled()
    dialog.get_by_role("button", name="Cancel").click()
    assert row.get_attribute("aria-expanded") == "true"
    assert page.evaluate("forgotten") == []
    forget.click()
    dialog.get_by_role("textbox").fill("forget")
    confirm.click()
    assert page.evaluate("forgotten") == ["ben"]
    assert row.count() == 0
    assert page.locator('[data-memory-user="ana"]').is_visible()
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
    page.locator('[data-memory-user="ana"]').click()
    page.locator("#memoryFacts button").click()
    page.locator("#memoryMarkdown").click()
    assert page.locator("#memoryDocumentBody").text_content() == ""
    page.locator('[data-memory-user="ben"]').click()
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


def test_local_chat_launch_requires_a_running_server(editor):
    page = editor
    page.evaluate("""() => {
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
    }""")
    sidebar = page.locator(".sidebar")
    start = sidebar.get_by_role("button", name="Start server")
    stop = sidebar.get_by_role("button", name="Stop server")
    launch = sidebar.locator("#chatOpen")
    options = sidebar.locator("#chatOptions")
    assert not launch.is_visible()
    assert not options.is_visible()
    start.click()
    launch.wait_for()
    launch.click()
    assert page.evaluate("window.openedChat") == "http://editor.test/chat/project/open/example"
    assert page.locator("#promptInput").is_visible()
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


@pytest.mark.parametrize("action", ["temporary", "permanent", "sign-in"])
def test_chat_client_download_requires_consent_and_resumes_only_the_requested_action(editor, action):
    page = editor
    _open_sharing_settings(page, action == "sign-in")
    page.evaluate("""() => {
      const request = session.conn.request;
      const offer = {provider: "Cloudflare", client: "cloudflared", install_version: "1.2.3"};
      window.downloads = [];
      window.authorizations = [];
      Object.assign(channelInfo("chat_server").settings.sharing, offer);
      session.conn.request = async (method, params, unlogged) => {
        if (method === "install_chat_client") {
          downloads.push(params);
          offer.install_version = "";
          return {};
        }
        if (method === "configure_chat") {
          authorizations.push(params.hostname);
          return {url: "https://dash.cloudflare.com/argotunnel", hostname: params.hostname, setup_id: "one"};
        }
        const result = await request(method, params, unlogged);
        if (result.sharing) Object.assign(result.sharing, offer);
        return result;
      };
      render();
    }""")
    if action == "sign-in":
        page.locator("#chatOptions").click()
        page.locator("#launchAccount").fill("alex")
        page.locator("#launchSignin").click()
        original = page.locator("#launchSigninLink").input_value()
        page.get_by_role("radio", name="Remote access").check()
        start = page.locator("#launchSignin")
    elif action == "permanent":
        page.locator("#shareAddressMode").select_option("permanent")
        page.locator("#shareHostname").fill("chat.example.com")
        start = page.locator("#shareConfigure")
    else:
        page.locator("#shareLinkHours").select_option("48")
        start = page.locator("#sharePublish")
    prompt = page.get_by_role("dialog", name="Download cloudflared?")
    start.click()
    prompt.wait_for()
    if action == "sign-in":
        page.keyboard.press("Escape")
    else:
        prompt.get_by_role("button", name="Cancel").click()
    prompt.wait_for(state="detached")
    assert page.evaluate("[downloads, authorizations, tunnelsStarted, linksCreated]") == [[], [], 0, int(action == "sign-in")]
    if action == "sign-in":
        page.get_by_role("radio", name="Local only").check()
        assert page.locator("#launchSigninLink").input_value() == original
        page.get_by_role("radio", name="Remote access").check()
    start.click()
    prompt.get_by_role("button", name="Download and continue").click()
    if action == "permanent":
        page.locator("#shareAuthorize").wait_for()
        assert page.evaluate("[authorizations, tunnelsStarted]") == [["chat.example.com"], 0]
    elif action == "sign-in":
        page.locator("#launchOpenSignin").wait_for()
        assert page.evaluate("[linksCreated, tunnelsStarted]") == [2, 1]
    else:
        page.locator("#shareStopSharing").click()
        page.locator("#sharePublish").click()
        page.locator("#sharePublicUrl").wait_for()
        assert page.evaluate("[tunnelsStarted, sharedHours]") == [2, 48]
    assert page.evaluate("downloads") == [
        {"channel": "chat_server", "client": "cloudflared", "version": "1.2.3", "confirmed": True}]


@pytest.mark.parametrize("memory", [False, True])
def test_permanent_address_keeps_publishing_separate_from_private_access(editor, memory):
    page = editor
    _open_sharing_settings(page, memory)
    page.evaluate("""() => {
      const settings = channelInfo("chat_server").settings;
      settings.sharing = {provider: "Cloudflare", hostname: ""};
      const request = session.conn.request;
      window.publications = [];
      session.conn.request = async (method, params, unlogged) => {
        const sharing = settings.sharing;
        if (method === "configure_chat" && unlogged && params.hostname === "chat.example.com")
          return {url: "https://dash.cloudflare.com/argotunnel?callback=private", hostname: params.hostname, setup_id: "one"};
        if (method === "finish_chat_setup" && unlogged && params.setup_id === "one") sharing.hostname = "chat.example.com";
        else if (method === "publish_chat") {
          window.publications.push(params);
          sharing.public_url = "https://chat.example.com/chat/project/";
          sharing.temporary = false;
        } else if (method === "unpublish_chat") sharing.public_url = "";
        else if (method === "disconnect_chat" && params.hostname === sharing.hostname) sharing.hostname = "";
        else if (method === "chat_signin") {
          window.issuedHours = params.link_hours;
          return {url: sharing.public_url + "#signin=alex"};
        } else if (method !== "get_channel") return request(method, params, unlogged);
        return structuredClone(settings);
      };
      render();
    }""")
    page.locator("#shareAddressMode").select_option("permanent")
    page.locator("#shareHostname").fill("chat.example.com")
    page.locator("#shareConfigure").click()
    auth = page.locator("#shareAuthorize")
    assert auth.get_attribute("href") == "https://dash.cloudflare.com/argotunnel?callback=private"
    assert "noreferrer" in auth.get_attribute("rel")
    page.locator("#shareFinishSetup").click()
    page.locator("#sharePublish").wait_for()
    assert not page.evaluate("window.publications")
    assert page.locator("#shareLinkHours").count() == int(memory)
    page.locator("#chatOptions").click()
    assert page.locator("#launchAddressMode").input_value() == "permanent"
    if memory:
        page.locator("#launchAccount").fill("alex")
        page.locator("#launchLinkHours").select_option("48")
        page.locator("#launchSignin").click()
        assert page.locator("#launchSigninLink").input_value() == "https://chat.example.com/chat/project/#signin=alex"
        assert page.evaluate("window.issuedHours") == 48
    else:
        page.locator("#launchPublish").click()
        assert page.locator("#launchPublicUrl").input_value() == "https://chat.example.com/chat/project/"
    publication = {"channel": "chat_server", "mode": "permanent", "hostname": "chat.example.com"}
    assert page.evaluate("window.publications") == [publication]
    page.locator("#launchStopSharing").click()
    page.locator("#launchPublish").click()
    assert page.evaluate("window.publications") == [publication, publication]
    page.keyboard.press("Escape")
    page.locator("#shareStopSharing").click()
    page.locator("#shareDisconnect").click()
    page.locator("#confirmWord").fill("disconnect")
    page.locator("#confirmWord").press("Enter")
    page.locator("#shareHostname").wait_for()


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("memory", [False, True])
def test_channel_links_are_reused_by_both_open_chat_actions(editor, memory, running):
    page = editor
    public, _ = _open_sharing_settings(page, memory, running=running)
    section = page.locator("#channelSharing")
    assert section.get_by_role("button", name="Open chat").count() == 0
    lifetime = section.locator("#shareLinkHours")
    assert lifetime.input_value() == "24"
    lifetime.select_option("72")
    if memory:
        section.locator("#shareAccountToggle").click()
        section.get_by_role("option", name="Alex").click()
        section.locator("#shareSignin").click()
    else:
        section.locator("#sharePublish").click()
    expected = public + ("#signin=Alex" if memory else "")
    label = "Private sign-in link" if memory else "Shared chat URL"
    field = section.get_by_label(label)
    field.wait_for()
    assert page.evaluate("sharedHours") == (None if memory else 72)
    assert field.input_value() == expected
    assert field.evaluate("el => el.readOnly")
    section.get_by_role("button", name="Copy link").click()
    assert page.evaluate("copied") == expected
    assert section.get_by_role("button", name="Stop sharing").is_enabled()
    if not running:
        assert page.locator("#chatOpen").is_hidden()
        page.get_by_role("button", name="Start server", exact=True).click()
        page.get_by_role("button", name="Stop server", exact=True).wait_for()
        assert field.input_value() == expected
    with page.context.expect_page() as opened:
        page.locator("#chatOpen").click()
    opened.value.wait_for_url(expected)
    opened.value.close()
    page.locator("#chatOptions").click()
    dialog = page.get_by_role("dialog")
    assert dialog.get_by_label(label).input_value() == expected
    if memory:
        assert dialog.get_by_role("radio", name="Remote access").is_checked()
        assert dialog.locator("#launchAccount").input_value() == "Alex"
        assert page.evaluate("issuedHours") == 72
        assert dialog.locator("#launchLinkHours").input_value() == "72"
        dialog.locator("#launchLinkHours").select_option("24")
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
        field.wait_for(state="hidden")
        page.locator("#chatOpen").click()
        assert dialog.get_by_label(label).is_hidden()
        page.keyboard.press("Escape")
    section.get_by_role("button", name="Stop sharing").click()
    assert section.get_by_role("button", name="Copy link").count() == 0
    assert page.evaluate("[tunnelsStarted, linksCreated]") == [1, int(memory)]


@pytest.mark.parametrize("memory", [False, True])
def test_chat_options_offer_one_link_and_reuse_the_tunnel(editor, memory):
    page = editor
    public, local = _open_sharing_settings(page, memory)
    menu = page.locator("#chatOptions")
    shortcut = page.locator("#chatOpen")
    (shortcut if memory else menu).click()
    dialog = page.get_by_role("dialog")
    assert dialog.locator("#launchOrigin, #launchPort").count() == 0
    lifetime = dialog.locator("#launchLinkHours")
    assert lifetime.input_value() == "24"
    lifetime.select_option("48")
    assert page.locator("#chatShareMode, #chatOrigin, #chatPort").count() == 0
    copy = dialog.get_by_role("button", name="Copy link")
    assert copy.is_hidden()
    inline = page.locator("#channelSharing")

    def check_copyable(field, expected):
        assert field.input_value() == expected
        page.evaluate("window.copied = null")
        copy.click()
        assert page.evaluate("window.copied") == expected
        assert field.evaluate("el => el.readOnly")

    def open_link(button, expected):
        with page.context.expect_page() as opened:
            button.click()
        tab = opened.value
        tab.wait_for_url(expected)
        assert tab.evaluate("window.opener === null")
        tab.close()

    if not memory:
        assert dialog.locator("#launchAccount, #launchSigninLink").count() == 0
        assert dialog.locator("#launchPublish").is_enabled()
        local_row = dialog.get_by_role("group", name="Local only")
        local_button = local_row.get_by_role("button", name="Open chat", exact=True)
        open_link(local_button, local)
        assert page.evaluate("tunnelsStarted") == 0
        dialog.locator("#launchPublish").click()
        assert page.evaluate("sharedHours") == 48
        check_copyable(dialog.locator("#launchPublicUrl"), public)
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
        assert page.evaluate("[linksCreated, tunnelsStarted]") == [0, 1]
        return

    local_only = dialog.get_by_role("radio", name="Local only")
    remote = dialog.get_by_role("radio", name="Remote access")
    assert local_only.is_checked() and not remote.is_checked()
    assert dialog.get_by_role("button", name="Open chat").count() == 0
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [0, 0]
    assert dialog.locator("#launchPublish").count() == 0
    dialog.locator("#launchAccountToggle").click()
    dialog.get_by_role("option", name="Alex").click()
    create = dialog.locator("#launchSignin")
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
    assert dialog.locator("#launchSigninLink").is_hidden()
    assert copy.is_hidden()
    local_only.check()
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [1, 0]
    remote.check()
    create.click()
    dialog.locator("#launchOpenSignin").wait_for()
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
    dialog.locator("#launchOpenSignin").wait_for(state="hidden")
    assert copy.is_hidden()
    page.keyboard.press("Escape")
    assert dialog.count() == 0
    assert menu.evaluate("el => document.activeElement === el")
    assert inline.get_by_role("button", name="Copy link").count() == 0
    assert inline.get_by_role("button", name="Stop sharing").is_visible()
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
    create.click()
    dialog.locator("#launchOpenSignin").wait_for()
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    assert page.evaluate("[linksCreated, tunnelsStarted]") == [3, 1]
    dialog.get_by_role("button", name="Stop sharing").click()
    assert create.is_enabled()
    assert dialog.get_by_role("button", name="Stop sharing").count() == 0
    assert dialog.locator("#launchSigninLink").input_value() == local + "#signin=Alex"
    page.keyboard.press("Escape")
    assert inline.locator("#shareLinkHours").input_value() == "48"
    open_link(shortcut, local + "#signin=Alex")


def test_expiring_anonymous_link_disappears_from_both_sharing_forms(editor):
    page = editor
    page.clock.install()
    _open_sharing_settings(page, False)
    section = page.locator("#channelSharing")
    section.locator("#shareLinkHours").select_option("48")
    page.locator("#chatOptions").click()
    dialog = page.get_by_role("dialog")
    assert dialog.locator("#launchLinkHours").input_value() == "48"
    dialog.locator("#launchPublish").click()
    dialog.get_by_role("button", name="Copy link").wait_for()
    page.clock.fast_forward("25:00:00")
    assert dialog.get_by_role("button", name="Copy link").is_visible()
    page.clock.fast_forward("23:00:00")
    assert dialog.locator("#launchPublish").is_visible()
    assert not dialog.get_by_role("button", name="Copy link").count()
    page.keyboard.press("Escape")
    assert section.locator("#sharePublish").is_visible()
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
    page.locator("#chatOptions").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("radio", name="Remote access").check()
    create = dialog.locator("#launchSignin")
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
    menu = page.locator("#chatOptions")
    dialog = page.get_by_role("dialog")
    menu.click()
    dialog.get_by_role("radio", name="Remote access").check()
    dialog.locator("#launchAccount").fill("alex")

    def reopen_after(change):
        dialog.locator("#launchSignin").click()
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
    dialog.get_by_role("radio", name="Local only").check()
    reopen_after("Date.now = () => new Date().getTime() + 48 * 60 * 60 * 1000")
    assert dialog.get_by_role("radio", name="Local only").is_checked()


@pytest.mark.parametrize("memory", [False, True])
def test_channel_offers_remote_controls_before_any_visitor_has_memory(editor, memory):
    page = editor
    page.evaluate("""enabled => {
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
    }""", memory)
    assert page.locator("#chatHosting").is_enabled()
    assert page.locator("#channelSharing").get_by_role(
        "button", name="Create sign-in link" if memory else "Start sharing").is_enabled()
    page.get_by_role("button", name="Start server", exact=True).click()
    page.get_by_role("button", name="Stop server", exact=True).wait_for()
    assert page.locator("#chatHosting").is_disabled()
    sharing = page.locator("#channelSharing")
    assert sharing.get_by_role("button", name="Open chat", exact=True).count() == 0
    assert sharing.locator("#shareAccount").is_visible() is memory
    assert bool(page.evaluate("visitorLookups")) is memory
    page.locator("#chatOptions").click()
    dialog = page.get_by_role("dialog")
    if memory:
        assert dialog.get_by_role("radio", name="Local only").is_checked()
    assert dialog.get_by_role("button", name="Open chat", exact=True).count() == int(not memory)
    assert dialog.locator("#launchAccount").is_visible() is memory
    assert bool(page.evaluate("visitorLookups")) is memory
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
    assert sharing.get_by_role("button", name="Copy link").count() == 0
    assert page.locator("#channelAdmission").is_enabled()
    assert page.locator("#channelMaxOpen").is_enabled()


def test_shell_warning_follows_the_saved_grant_and_emit_is_automatic(editor):
    page = editor
    page.evaluate("""() => {
      workflow.tasks[0].agent.tools = [];
      renderDetail();
    }""")
    grants = "workflowIntoGraph().nodes[0].spec.config.allowed_tools"
    assert page.evaluate(grants) == ["Emit"]
    warning = page.locator(".shell-warning")
    assert warning.count() == 0
    page.locator("#addToolBtn").click()
    page.locator("#dropdownPortal").get_by_text("Run shell commands", exact=True).click()
    dialog = page.locator(".confirm-card")
    assert dialog.locator('[data-answer="yes"]').is_disabled()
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
    assert set(page.evaluate(grants)) == {"Emit", "Bash"}
    page.evaluate("graphIntoWorkflow(workflowIntoGraph()); renderDetail()")
    assert warning.is_visible()
    page.locator('[data-tool="Bash"]').click()
    assert warning.count() == 0
    assert page.evaluate(grants) == ["Emit"]
    page.evaluate("session.serverActive = true; renderDetail()")
    page.locator("#addToolBtn").click()
    assert page.locator("#dropdownPortal").get_by_text("Run shell commands", exact=True).is_disabled()
