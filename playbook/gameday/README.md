# GameDay

Ask about an NFL play on Discord. The Operator keeps the conversation
going while the Expert looks for game reports. Only the Expert can
search the web and fetch pages.

[Download the GameDay playbook](gameday.yaml)

## Connect Discord and search

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands beside the downloaded YAML. Choose a **new project
folder** because importing clears the destination.

```bash
semagentic init ~/bots/gameday-demo --from gameday.yaml
semagentic serve ~/bots/gameday-demo
```

1. [Add a Discord bot](../../docs/user/users.md#discord) to a test server.
   Open the editor URL from the terminal. In **Manage secrets**, save
   `DISCORD_BOT_TOKEN` and `OPENAI_API_KEY` for the Operator’s model.
2. Open **Expert > Agent**. The example uses
   `nvidia/Qwen3.8-Flash-Next-FP4-Local` on a vLLM server at
   `http://localhost:8000/v1`. If you don’t run that model,
   [choose a model](../../docs/user/users.md#choosing-a-model) that supports
   tool calls and save its key.
3. In **Manage secrets**, add one [web search key](../../docs/user/users.md#api-keys)
   for the Expert. Use `PARALLEL_API_KEY`, `BRAVE_SEARCH_API_KEY` or
   `TAVILY_API_KEY`. Review **Workflow > Allowed hosts** to see where
   `WebFetch` can read reports, including `nfl.com` and `espn.com`.
4. Open **Workflow > Channels > Discord**. By default anyone who can
   message the bot can use it. Check access and click **Start server**.

![Discord settings showing who can message the GameDay bot. The task list includes Expert and Operator.](gameday.png)

## Trace a question

Send the bot a direct message or mention it in a test channel.

> In Super Bowl LVIII, who scored the winning touchdown and how did the
> play unfold? Please include a source.

In **System > History**, look for the Operator sending the question on
`ask`, the Expert researching it and sending findings on `explain`, and
the Operator replying in Discord. Compare the reply with the game report.

If search returns results but a page fails to load, check the exact host
of the result against **Allowed hosts**. Search and fetch use separate
permissions.
