# Semagentic quick start — Build a voice map navigator

Semagentic is an editor for creating and publishing AI agents.
You configure each agent’s secure harness to control which local files,
tools and external services it can access.

You’ll build **Navigator**, a voice agent for driving directions. In the
editor, you’re the **admin** (the **workflow author**). In the **Chat viewer**,
you’ll try Navigator as a **visitor**. Tell it where you’re starting and
where you’re going, then explore the route on an interactive map. Finally,
you’ll share Navigator with other visitors using a temporary link from
Cloudflare Tunnel.

You’ll need internet access, a browser with a working microphone and
accounts with OpenAI and Mapbox.

## 1. Install Semagentic

Docker gives Navigator an isolated workspace. Choose your platform and
follow just that section. If Docker is already running, skip to
[Check Docker and install Semagentic](#check-docker-and-install-semagentic).

- [macOS](#macos) with Apple silicon
- [Linux](#linux) on x86-64 or ARM64
- [Windows with WSL 2](#windows-with-wsl-2)

### macOS

Download [Docker Desktop for Mac with Apple silicon](https://docs.docker.com/desktop/setup/install/mac-install/).
Open `Docker.dmg`, drag **Docker** into **Applications**, then open it.
Finish setup and wait until Docker is running. Press **Command + Space**,
type **Terminal** and press **Return**. Continue with
[Check Docker and install Semagentic](#check-docker-and-install-semagentic).

### Linux

Install [Docker Engine for your distribution](https://docs.docker.com/engine/install/)
and start it. On Ubuntu or Debian, see the [Linux installation commands](users.md#linux).

Semagentic runs Docker from your regular account. If Docker reports
`permission denied` on `/var/run/docker.sock`, you can
[join the Docker group](https://docs.docker.com/engine/install/linux-postinstall/).
**Membership grants root-level access to the host.**

```bash
sudo usermod -aG docker "$USER"
```

If you changed groups, sign out and back in. Open a terminal and continue
with [Check Docker and install Semagentic](#check-docker-and-install-semagentic).

### Windows with WSL 2

If you already use WSL, run `wsl -l -v` in PowerShell and check that your
Linux distribution shows **VERSION 2**. For a [new WSL installation](https://learn.microsoft.com/en-us/windows/wsl/install),
open PowerShell as administrator and run this command.

```powershell
wsl --install
```

After installation, restart Windows, open **Ubuntu** and create your
Linux account. Choose **one** Docker setup for your distribution.

- **Docker Desktop for Windows** — [Install and start Docker Desktop](https://docs.docker.com/desktop/features/wsl/).
  Under **Settings > General**, select **Use the WSL 2 based engine** if
  shown. Under **Settings > Resources > WSL Integration**, enable your
  distribution and apply the changes.
- **Docker Engine inside WSL** — Follow the [WSL instructions for Docker Engine](users.md#windows).
  On Ubuntu, if the service is stopped, run `sudo service docker start`
  in your WSL terminal.

### Check Docker and install Semagentic

On Windows, run all remaining commands in your **WSL Linux terminal**.
On all platforms, check Docker from your regular account without `sudo`.

```bash
docker version
```

Look for both [Client and Server version numbers](https://docs.docker.com/reference/cli/docker/version/).
If you see a connection or permission error, check the
[Docker setup for your platform](users.md#install) before continuing.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/),
which installs Python for you.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Close and reopen your terminal so it can find `uv`. On Windows, reopen
the same WSL distribution. Then install Semagentic from PyPI.

```bash
uv tool install --python 3.12 semagentic
```

## 2. Open your first project

A **project** is a folder where Semagentic saves your work. Create a new
one for Navigator. On WSL, the path below puts it in your Linux home
folder. **Running `init` again clears the project folder.**

```bash
semagentic init ~/bots/navigator
```

Now start the editor.

```bash
semagentic serve ~/bots/navigator
```

The first time you run `semagentic serve`, Semagentic automatically
downloads and installs two Docker images from GitHub Container Registry.
This can take a few minutes. Leave the terminal open and watch for a line
like this one.

```text
  open http://127.0.0.1:8080/?token=...
```

Copy the full address after `open`, including the token. Paste it into
your browser to open the **editor**. Keep this address private. With
WSL 2, open the same `127.0.0.1` address in your
[Windows browser](https://learn.microsoft.com/en-us/windows/wsl/networking#accessing-linux-networking-apps-from-windows-localhost).

On Linux and WSL, if you’ve already saved Semagentic keys, the browser
asks you to **Unlock the keychain**. Enter your existing passphrase.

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
3. Leave the other fields as they are and click **OK**.

On **Linux and WSL**, when **Set a keychain passphrase** appears, enter
the passphrase twice and click **OK**. Keep it for the next time you
start Semagentic. If you already have a [keychain passphrase](users.md#the-keychain-passphrase-linux),
use the same one to keep it. On **macOS**, allow Keychain access if prompted.

![Manage secrets with only OPENAI_API_KEY and MAPBOX_API_KEY filled in](images/quickstart_secrets.png)

## 4. Create your voice agent

A **workflow** is a set of tasks. Your first workflow needs just one.

1. Click **Add task**. Replace the selected title **Task 1** with
   `Navigator` and press **Enter** or **Return**.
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
   The token itself stays in the keychain. Leave **Header** and **Query parameter**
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
For now, the chat is available only on your computer.

Click **Call** below the message box and allow microphone access.
With WSL, grant access to your browser in Windows. The browser captures
your voice, so you don’t need to set up a microphone inside Linux.
OpenAI receives your audio and Mapbox receives the places you ask about.
When you see **on a call**, try asking for this route.

> Show me the driving route from the Ferry Building to the Palace of Fine Arts in San Francisco.

You may see **Using mapbox…** above the message box while Navigator
looks up your route. Listen for the distance and driving time. The map
opens beside the conversation by default. If it’s closed, click
**Open interactive map** in Navigator’s written reply.

![San Francisco route between the Ferry Building and the Palace of Fine Arts, with the route summary beside it](images/map_navigator_chat.jpg)

*Example route from the [Map Navigator walkthrough](../../playbook/map_nav/README.md).
During a voice call, the button below the message box reads **Hang up**.*
Map data © [Mapbox](https://www.mapbox.com/about/maps) and
© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
[Improve this map](https://apps.mapbox.com/feedback/).

Click the route line to see the estimate. Zoom in on a street, then click
**Fit map** to see the whole drive again. Try asking *“Can we stop at
Fort Mason on the way?”* Check the new map to see the change.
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

Keep your computer awake with Docker and `semagentic serve` running.
On Windows, leave the WSL terminal open. Have your visitor
open the link on their phone, tap **Call** and allow microphone access.
The map opens above the conversation on a phone in portrait mode.
If the link doesn’t work right away, wait a few minutes and reload.

The link expires after 24 hours. Click **Stop sharing** to end remote access
early and keep local chat running. To shut down, click **Stop server** and
press **Ctrl+C** in the terminal running `semagentic serve`.

Next time, make sure Docker Desktop or Docker Engine is running.
In the same environment you used to create the project, run just this command.

```bash
semagentic serve ~/bots/navigator
```

Open the new editor address and unlock the keychain if prompted. Click
**Start server**, then **Open chat**. Create a new temporary link if you
want to share again.
