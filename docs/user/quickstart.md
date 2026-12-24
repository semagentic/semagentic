# Semagentic quickstart — Build a voice map navigator on your Mac

Semagentic is an editor for creating and publishing AI agents.
You configure each agent’s secure harness to control which local files,
tools and external services it can access.

You’ll build **Navigator**, a voice agent for driving directions. In the
editor, you’re the **admin** (the **workflow author**). In the **Chat viewer**,
you’ll try Navigator as a **visitor**. Tell it where you’re starting and
where you’re going, then explore the route on an interactive map. Finally,
you’ll share Navigator with other visitors using a temporary link from
Cloudflare Tunnel.

You’ll need a MacBook or Mac mini with Apple silicon, internet access, a
microphone and accounts with OpenAI and Mapbox. A headset with a mic
works well on a Mac mini.

## 1. Install Semagentic

1. Download [Docker Desktop for Mac with Apple silicon](https://docs.docker.com/desktop/setup/install/mac-install/).
   Open `Docker.dmg`, drag **Docker** into **Applications**, then open it.
   Finish setup and wait until Docker is running. Docker gives your agent
   its own isolated workspace.
2. Press **Command + Space**, type **Terminal** and press **Return**.
   Run this command to install [uv](https://docs.astral.sh/uv/getting-started/installation/),
   which installs Python for you.

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

3. Quit Terminal and reopen it so it can find `uv`. Then run this command
   to install Semagentic from PyPI.

   ```bash
   uv tool install --python 3.12 semagentic
   ```

## 2. Open your first project

A **project** is a folder where Semagentic saves your work. Create a new
one for Navigator. **Running `init` again clears the project folder.**

```bash
semagentic init ~/bots/navigator
```

Now start the editor.

```bash
semagentic serve ~/bots/navigator
```

The first time you run `semagentic serve`, Semagentic automatically
downloads and installs two Docker images from GitHub Container Registry.
This can take a few minutes. Leave Terminal running and watch for a line
like this one.

```text
  open http://127.0.0.1:8080/?token=...
```

Copy the full address after `open` from your Terminal, including the token.
Paste it into your browser to open the **editor**. Keep this address private.

## 3. Connect OpenAI and Mapbox

OpenAI handles the conversation. [Mapbox](https://docs.mapbox.com/location-ai/mcp-servers/mcp-server/)
looks up places and draws routes. Both services can charge for usage.

In the editor, look for **Manage secrets**. If it didn’t open automatically,
choose **System > Settings > Danger zone > Manage secrets**.

1. Get an OpenAI API key and paste it into `OPENAI_API_KEY` under **Models**.
2. Sign in to [Mapbox Access Tokens](https://console.mapbox.com/account/access-tokens/)
   and copy your default public token. In **Manage secrets**, scroll down
   to **Custom**, click **Add secret**, enter `MAPBOX_API_KEY` on the left
   and paste the token on the right.
3. Leave the other fields as they are and click **OK**. Allow Keychain access
   if macOS asks.

![Manage secrets with only OPENAI_API_KEY and MAPBOX_API_KEY filled in](images/quickstart_secrets.png)

## 4. Create your voice agent

A **workflow** is a set of tasks. Your first workflow needs just one.

1. Click **Add task**. Replace the selected title **Task 1** with
   `Navigator` and press **Return**.
2. On the **Agent** tab, open **Model**. Under **OpenAI**, select
   [`gpt-live-1.2`](https://developers.openai.com/api/docs/models/gpt-live-1.2)
   with the microphone icon. Leave **Interaction** on
   **Yes — agent chats with visitors**.
3. Paste these instructions into **System prompt**.

   ```text
   You are Navigator. Ask for any missing or unclear stops.
   Find each place with Mapbox search_and_geocode_tool.
   Get a driving route with directions_tool. Pass its route references
   to render_map_tool in the same session.

   After rendering, use Emit on output to send the route, distance and
   estimated driving time in writing. Say the summary aloud too.
   Use only Mapbox results. If something fails, say what you couldn’t
   get. Keep internal references out of the reply.
   ```

Semagentic gives Navigator the `Emit` tool automatically. It sends the
written reply that includes the map button.

Here’s the finished **Agent** tab. You’ll add the **MCP tools** shown
at the bottom in step 5.

![Navigator selected in the sidebar, with gpt-live-1.2, the system prompt, the default settings and three Mapbox tools on the Agent tab](images/quickstart_navigator.png)

## 5. Add the three Mapbox tools

1. Under **Workflow > Allowed hosts**, click **Add host** and enter
   `mcp.mapbox.com`. Click outside the field. The editor saves automatically.
   Wait for **saved 1 task** in the sidebar.
2. Open **Workflow > MCP servers**. An **MCP server** lets an agent use
   tools from another service. Enter `https://mcp.mapbox.com/mcp` under
   **Server URL** and `mapbox` under **Name**. Click **Add MCP server**.
3. On the **mapbox** page, enter the name `MAPBOX_API_KEY` in **Secret**.
   The token itself stays in Keychain. Leave **Header** and **Query parameter**
   blank and click **Review tools**.

![Mapbox server settings with the server URL, saved secret name and green Review tools button](images/mapbox_mcpserver.jpg)

4. Review the tool descriptions. Look for **Interactive UI** under
   `mcp__mapbox__render_map_tool`. If everything looks right, click
   **Approve these … tools** at the bottom of the list.
5. Give Navigator access to just the tools it needs. Go to **Navigator > Agent**,
   click **+** under **MCP tools**, choose **mapbox** and check these three.

   - `search_and_geocode_tool` finds places by name or address.
   - `directions_tool` calculates the route and driving time.
   - `render_map_tool` draws the interactive map.

Click outside the menu. Hover over the **mapbox** tag to check the three
selected tools. The total number of tools Mapbox offers may vary.

## 6. Start Navigator and ask for directions

1. Open **Workflow > Settings**. Leave **Channel** on **Chat server** and
   click **Configure**.
2. Keep **Hosting** on **Built-in**. Change **Rendering mode** from
   **Static** to **Interactive** so you can explore the route.
3. Click **Start server** in the sidebar. Look for **Running** and the
   green **Open chat** button.

![Running built-in Chat server with Interactive rendering and the green Open chat button in the lower left](images/chat_server_builtin.jpg)

Click **Open chat**. This opens the **Chat viewer** in a new tab.
For now, only your Mac can reach it.

Click **Call** below the message box and allow microphone access.
OpenAI receives your audio and Mapbox receives the places you ask about.
When you see **on a call**, try asking for this route.

> Show me the driving route from the Ferry Building to the Palace of Fine Arts in San Francisco.

You may see **Using mapbox…** above the message box while Navigator
looks up your route. Listen for the distance and driving time. In
Navigator’s written reply, click **Open interactive map**. The map
opens beside the conversation.

![San Francisco route between the Ferry Building and the Palace of Fine Arts, with the route summary beside it](images/map_navigator_chat.jpg)

*Example route from the [Map Navigator walkthrough](../../playbook/map_nav/README.md).
During a voice call, the button below the message box reads **Hang up**.*
Map data © [Mapbox](https://www.mapbox.com/about/maps) and
© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
[Improve this map](https://apps.mapbox.com/feedback/).

Click the route line to see the estimate. Zoom in on a street, then click
**Fit map** to see the whole drive again. Try asking *“Can we stop at
Fort Mason on the way?”* Open the new map to see the change.
Click **Hang up** to stop the microphone and end the chat. Your next
call starts a new conversation.

**Heard directions but didn’t get a map?** Check that **Rendering mode**
is **Interactive** and Navigator has `render_map_tool`. To change either,
end the chat, click **Stop server**, make the change and repeat step 6.

## 7. Share a temporary Cloudflare link

You can share the Chat viewer without a [Cloudflare account or domain](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).
The editor stays private. **Anyone with the link can call Navigator.**
Their calls and maps count toward your usage, so send the link privately.

1. Back in the editor, click **…** beside **Open chat**.
2. Under **Remote access**, set **Address** to **Temporary**, leave
   **Link lifetime** at **24 hours** and click **Start sharing**.
3. If asked to install Cloudflare’s connection tool, `cloudflared`, choose
   **Download and continue**.
4. When the `trycloudflare.com` address appears, click **Copy link**
   and send the full link to your visitor.

![Navigator using gpt-live-1.2 with the Open chat dialog showing the temporary visitor address, Copy link, Stop sharing and the expiry time](images/quickstart_shared.png)

Keep your Mac awake with Docker and Terminal running. Have your visitor
open the link on their phone, tap **Call** and allow microphone access.
The map opens above the conversation on a phone in portrait mode.
If the link doesn’t work right away, wait a few minutes and reload.

The link expires after 24 hours. Click **Stop sharing** to end remote access
early and keep local chat running. To shut down, click **Stop server** and
press **Control + C** in Terminal.

Next time, open Docker Desktop and run just this command.

```bash
semagentic serve ~/bots/navigator
```

Open the new editor address, click **Start server**, then **Open chat**.
Create a new temporary link if you want to share again.
