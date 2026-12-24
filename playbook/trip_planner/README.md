# Trip Planner for Discord

The Concierge gathers a visitor’s trip requirements in Discord. Three
planners research different ways to make the trip and send their options
back to the Concierge. For a built-in chat that remembers trips across
conversations, use [Trip Planner with visitor memory](../trip_planner_memory/README.md).

[Open the Discord Trip Planner YAML](trip_planner.yaml)

![The Concierge sends separate briefs to the Budget, Balanced and Splurge planners. Each returns a plan.](../../docs/user/images/graph.jpg)

## Prepare a test project

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands in the folder containing the YAML. Choose a **new
project folder** because importing clears the destination.

```bash
semagentic init ~/bots/trip-discord-demo --from trip_planner.yaml
semagentic serve ~/bots/trip-discord-demo
```

1. Open the editor URL from the terminal. Set up a
   [Discord bot](../../docs/user/users.md#discord) on a private test
   server. Check **Workflow > Channels > Discord**. Anyone who can
   message the bot has access by default.
2. In **Manage secrets**, add `DISCORD_BOT_TOKEN` and `OPENAI_API_KEY`
   for the Concierge. Under **Custom**, add `MAPBOX_API_KEY`.
3. The three planners expect `nvidia/Qwen3.8-Flash-Next-FP4-Local` on a
   local vLLM server at `http://localhost:8000/v1`. You can
   [choose another model](../../docs/user/users.md#choosing-a-model)
   with tool support for each planner.
4. **Before starting the server**, review the `mapbox` and `maqami`
   servers under **Workflow > MCP servers**. The YAML includes tools for
   booking changes and cancellations. For a research demo, limit each
   planner’s [MCP tools](../../docs/user/users.md#tool-permissions) to
   read-only searches and maps. Review the tool schemas before approval.

## Compare the plans

Click **Start server** and send the bot a Discord direct message.

> Two of us want to spend three nights in San Francisco next May. Compare
> three options for hotels and sightseeing. We prefer walking. Research
> only, please.

Answer the Concierge’s questions and confirm the brief. In
**System > History**, look for `budget_brief`, `balanced_brief` and
`splurge_brief`. Each planner returns its findings on `plan`. Ask the
Concierge which option involves the least walking and compare its answer
with the three itineraries. This example keeps no visitor memory.
