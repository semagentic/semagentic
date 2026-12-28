# Map Navigator

You’re meeting a friend at San Francisco’s Ferry Building and driving
to the Palace of Fine Arts. Before you leave, you want to see whether
there’s time for a stop at Fort Mason. You’ll ask **Navigator** for a
route, explore it on a map and change the plan without retyping the
start and end points.

This playbook opens a **typed chat** on your computer. The workflow
already includes Navigator’s instructions and the Mapbox tools. As the
**admin**, you’ll connect your accounts and review those tools. Then
you’ll open the chat as a **visitor**.

You’ll need an OpenAI API key and a Mapbox access token. Both services
can charge for usage. You can do this entire walkthrough without a
microphone.

## 1. Import Navigator

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
[Download the Map Navigator playbook](map_nav.yaml) and open a terminal
in the folder where you saved it. On Windows, use a WSL terminal.

Choose a **new project folder**. Running `init` again on an existing
project clears its contents. If you already built the voice version in
the Quick start, the folder below keeps the two projects separate.

```bash
semagentic init ~/bots/map-demo --from map_nav.yaml
semagentic serve ~/bots/map-demo
```

Leave the terminal open. Paste the full address after `open`, including
the token, into your browser. Keep that editor address private.

## 2. Connect your accounts

Open **Manage secrets**. If it didn’t appear automatically, go to
**System > Settings > Danger zone > Manage secrets**. Projects under
the same operating system account [share saved keys](../../docs/user/users.md#api-keys),
so you can reuse keys you’ve already entered.

1. Under **Models**, enter your `OPENAI_API_KEY`. Navigator uses
   `gpt-5.6-sol` to understand the visitor’s request and decide which
   tools to call.
2. Open [Mapbox Access Tokens](https://console.mapbox.com/account/access-tokens/)
   and copy your default public token.
3. In **Manage secrets**, scroll to **Custom**. Click **Add secret**,
   enter `MAPBOX_API_KEY` on the left and paste the token on the right.
   Leave the other fields alone and click **OK**. If prompted, enter
   and confirm your keychain passphrase.

![Manage secrets with the OpenAI key under Models and the Mapbox token under Custom.](../../docs/user/images/quickstart_secrets.png)

## 3. Review how Navigator draws the map

Click **Navigator > Agent** and read the **System prompt**. Navigator
has to resolve the two places, get directions and turn those directions
into a map. The [Mapbox MCP server](https://docs.mapbox.com/location-ai/mcp-servers/mcp-server/)
provides tools for all three steps.

The playbook selects those tools for you. You still need to review what
the server offers before Navigator can use them.

1. Open **Workflow > MCP servers > mapbox**. Check the server URL
   `https://mcp.mapbox.com/mcp`. The **Secret** field should contain
   the name `MAPBOX_API_KEY`. The token itself stays in the keychain.
2. Click **Review tools**. Read the names, descriptions and inputs.
   Look for `directions_tool` and the **Interactive UI** information
   for `render_map_tool`. That information tells the Chat viewer how
   to open the route.
3. If the tools look right, click **Approve these … tools** at the
   bottom of the list. The number offered by Mapbox may change.

![Mapbox server settings in the editor, showing the secret name and Review tools button.](../../docs/user/images/mapbox_mcpserver.jpg)

Open **Navigator > Agent** again and inspect **MCP tools**. The task can
also use `static_map_image_tool`. You’ll try that at the end of the drive.

## 4. Ask for directions

Open **Workflow > Channels > Chat server**. Check that **Hosting** is
**Built-in** and **Rendering mode** is **Interactive**. Click **Start
server**. Once the status reads **Running**, look for **Open chat** in
the lower left.

![The built-in Chat server is running in Interactive mode. Open chat appears above Stop server.](../../docs/user/images/chat_server_builtin.jpg)

Keep access on **Local only** and click **Open chat**. The new tab is
the visitor’s view. Type this message.

> Show me the driving route from the Ferry Building to the Palace of
> Fine Arts in San Francisco.

Look for a distance and estimated driving time. The map opens beside the
conversation by default. If it’s closed, click **Open interactive map**
under the reply.

![The reply gives a driving estimate with Open interactive map below it.](../../docs/user/images/map_navigator_prompt.jpg)

Click the route line to see its distance and time, zoom in on the destination,
then click **Fit map** to see the whole drive.

![The route between the Ferry Building and the Palace of Fine Arts beside the conversation.](../../docs/user/images/map_navigator_chat.jpg)

*Illustrative route. Your driving estimate may vary.*
Map data © [Mapbox](https://www.mapbox.com/about/maps) and © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). [Improve this map](https://apps.mapbox.com/feedback/).

## 5. Add a stop and compare the routes

Keep this chat open so Navigator has the original route. Ask a follow-up.

> Can we stop at Fort Mason on the way? How much driving time would that add?

If Navigator asks which part of Fort Mason, give it a specific entrance
or landmark. Check the stop on the new map and compare the estimate
with the first reply. The driving time excludes the time you spend there.

Now ask for something you could send to your friend.

> Please send a static map of the route with the stop at Fort Mason.

Look for an image attachment. In the editor, open **System > History**
and select the chat. If you only see the conversation, click
**Show the full transcript**. Compare the
`render_map_tool` call for the interactive view with the
`static_map_image_tool` call for the image.

**Got directions but no map button?** Check **Interactive** rendering
and the viewer metadata for `render_map_tool`. Stop the server before
[reviewing the tools again](../../docs/user/users.md#interactive-maps-from-mcp-servers).
If the render fails, Navigator may send a static image instead.

Click **End this chat**, then **Stop server** in the editor. Press
**Ctrl+C** in the terminal. To pick up later, run
`semagentic serve ~/bots/map-demo`. To build a version you can talk
to and share with a visitor, follow the [Quick start](../../docs/user/quickstart.md).
