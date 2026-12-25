# Trip Planner for Discord

Two friends have three nights in San Francisco. One wants to spend as
little as possible. The other would pay more to stay near the sights.
You’ll ask three planners to work from the same travel dates, then
change one part of the itinerary and see which planner gets the revision.

In this version, a **Concierge** handles the Discord conversation. The
**Budget**, **Balanced** and **Splurge** planners each receive their own
brief. You’ll see the proposals as they come back. For a trip that a
visitor can save and resume across chats, try the
[Trip Planner with visitor memory](../trip_planner_memory/README.md).

You’ll need a private Discord test server, a bot you can add to it,
an OpenAI API key and a Mapbox access token. Model and map requests
can incur charges. For this walkthrough you’ll give the planners
place and route tools and ask for estimates. You won’t need a booking
account.

## 1. Open the workflow

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Open a terminal in this directory, alongside
[trip_planner.yaml](trip_planner.yaml). On Windows, use WSL.

Use a **new project folder**. Running `init` on an existing project
clears its contents.

```bash
semagentic init ~/bots/trip-discord-demo --from trip_planner.yaml
semagentic serve ~/bots/trip-discord-demo
```

Open the full private address after `open` in your browser and leave
the terminal running. If **Manage secrets** opens, dismiss it for now.

Select **Concierge > Graph**. Follow the arrows out to the three planners.
Each has a different name, so the Concierge can ask just one planner
for a revision. The return arrows all say `plan`. Any one of those
replies can give the Concierge a turn.

![The Concierge’s Graph tab at 100% zoom shows separate briefs going to the Budget, Balanced and Splurge planners. Each returns a plan.](trip-planner-graph.png)

## 2. Limit the planners to research

**Keep the server stopped while you review the tools.** The imported
workflow includes Maqami tools that can change or cancel bookings.
For this example, narrow the tool selection on the demo project before
approving any server.

Select **Budget Planner > Agent** and scroll below **System prompt**.
Find the two tags under **MCP tools**. Each tag gives this planner
access to tools from one server.

![The Budget Planner’s MCP tools row shows maqami and mapbox before you remove them.](trip-planner-mcp.png)

1. Click the `maqami` tag to remove that server’s tools from the task.
   Click `mapbox` too so you can select just the tools you need later.
2. Repeat for **Balanced Planner** and **Splurge Planner**. Check that
   all three **MCP tools** lists are empty. Leave **Actions allowed**
   alone. The planners can still send proposals back to the Concierge.
3. At the end of each planner’s **System prompt**, add the instruction
   below. Wait for **saved** in the sidebar.

```text
For this demo, use Mapbox only for places and directions. Estimate
the other costs and label them as estimates. Do not claim to have
checked live prices or availability. Send your proposal on plan.
```

You can leave the unused Maqami server unapproved. See
[Tool permissions](../../docs/user/users.md#tool-permissions) for how
the editor applies these choices.

## 3. Set up the models, maps and Discord

1. Add a [Discord bot](https://docs.discord.com/developers/quick-start/getting-started)
   to your private test server. Give it permission to see the test channel
   and send messages. Keep its bot token private.
2. In **System > Settings > Danger zone > Manage secrets**, add
   `DISCORD_BOT_TOKEN` under **Channels** and `OPENAI_API_KEY` under
   **Models**. Check [shared credentials](../../docs/user/users.md#api-keys)
   before replacing an existing bot token.
3. Under **Custom**, click **Add secret** and name it `MAPBOX_API_KEY`.
   Paste your [Mapbox access token](https://console.mapbox.com/account/access-tokens/)
   in the value field. Click **OK** and confirm the keychain passphrase
   if asked.

The Concierge already uses `gpt-5.6-sol`. The planners expect
`nvidia/Qwen3.8-Flash-Next-FP4-Local` on vLLM at
`http://localhost:8000/v1`. If you don’t run that server, open each
planner’s **Agent** tab and choose **OpenAI > gpt-5.6-sol** under
**Model**. Changing one planner leaves the other two unchanged.

Open **Workflow > MCP servers > mapbox**. Check that its **Secret** is
`MAPBOX_API_KEY`. Click **Review tools**, read the descriptions and
schemas and approve them if they match the service you expect.

On each planner’s **Agent** tab, click **+** under **MCP tools** and
choose **mapbox**. Select just `search_and_geocode_tool` and
`directions_tool`. These let the planner locate landmarks and compare
routes. Check all three planners before you start.

## 4. Ask for three ways to spend the weekend

Open **Workflow > Channels > Discord**. By default anyone who can
message this bot can use it. Check [who has access](../../docs/user/users.md#admission-and-invites),
then click **Start server** and wait for **Running**.

In Discord, send the bot a direct message. Pick future dates if needed.

> Two adults are visiting San Francisco from May 14 to 17, 2027. We have
> up to USD 2,000 for three nights, meals and activities, excluding flights.
> We want to visit the Ferry Building and the Palace of Fine Arts. Can
> you compare a budget trip, a balanced trip and a splurge?

Answer the Concierge’s questions and confirm the brief. Once the plans
come back, compare where each suggests staying and how that affects
your time getting around. Then ask for a targeted change.

> Keep the budget and splurge plans as they are. Ask the Balanced Planner
> to put both landmarks on the same day and explain the trade-off.

## 5. Follow the revision

In **System > History**, open your Discord chat. If you only see the
conversation, click **Show the full transcript**. Look for the initial `budget_brief`,
`balanced_brief` and `splurge_brief` messages. Find the follow-up and
check which brief the Concierge sent this time. Compare it with the
original to see whether the dates and spending limit survived the change.

**Missing a proposal?** Open the corresponding planner’s turn and check
for a model connection error. If startup reports a tool that still needs
review, inspect the grants on each planner before approving anything.

When you finish, click **Stop server** and press **Ctrl+C** in the
terminal. Next time, run `semagentic serve ~/bots/trip-discord-demo`
and click **Start server**. This version has no saved visitor memory.
