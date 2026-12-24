# Map Navigator

A visitor names two landmarks. The Navigator looks them up with Mapbox
and shows the driving route in the chat. You can try it locally by typing.

[Download the Map Navigator playbook](map_nav.yaml)

![A visitor explores the route between the Ferry Building and the Palace of Fine Arts in the Chat viewer.](../../docs/user/images/map_navigator_chat.jpg)

Map data © [Mapbox](https://www.mapbox.com/about/maps) and © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). [Improve this map](https://apps.mapbox.com/feedback/).

## Connect Mapbox

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands beside the downloaded YAML. Choose a **new project
folder** because importing clears the destination.

```bash
semagentic init ~/bots/map-demo --from map_nav.yaml
semagentic serve ~/bots/map-demo
```

1. Open the editor URL from the terminal. In **Manage secrets**, save
   `OPENAI_API_KEY` for the Navigator’s `gpt-5.6-sol` model. Under **Custom**,
   add your Mapbox access token as `MAPBOX_API_KEY`.
2. Open **Workflow > MCP servers > mapbox** and click **Review tools**.
   [Review the tool descriptions and schemas](../../docs/user/users.md#adding-a-server),
   including the viewer metadata for `render_map_tool`, before clicking
   **Approve**. The workflow already allows `mcp.mapbox.com`.
3. Under **Workflow > Channels > Chat server**, check that **Hosting** is
   **Built-in** and **Rendering mode** is **Interactive**. Click **Start
   server**, keep **Local only** selected and click **Open chat**.

## Try a route

> Show me the driving route from the Ferry Building to the Palace of Fine
> Arts in San Francisco.

Look for a distance and estimated driving time. Click **Open interactive
map** and zoom in to check the endpoints. In **System > History**, look
for `directions_tool` followed by `render_map_tool`.

> Can you send a static map of that route instead?

The Navigator can attach an image using `static_map_image_tool`. If you
only see text, check the [interactive map settings](../../docs/user/users.md#interactive-maps-from-mcp-servers)
and Mapbox tool results. For a voice version, follow the
[Quick start](../../docs/user/quickstart.md).
