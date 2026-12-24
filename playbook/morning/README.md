# Morning News

The Publisher prepares one news briefing each morning. The Announcer
reads the published file and sends the update to Discord. A visitor can
receive it without asking for the news each day.

[Download the Morning News playbook](morning.yaml)

## Set up a test channel

Use a dedicated test bot. **Every Discord DM and server channel where
the bot has accepted a message can receive the briefing**, including a
briefing you run manually.

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands beside the downloaded YAML. Choose a **new project
folder** because importing clears the destination.

```bash
semagentic init ~/bots/morning-demo --from morning.yaml
semagentic serve ~/bots/morning-demo
```

1. Open the editor URL from the terminal. Under **Publisher > Schedule**,
   find `schedule-1`. It starts out **Enabled** for 7 AM every day in
   `America/Los_Angeles`. Switch it to **Paused** while you test.
2. [Add your Discord bot](../../docs/user/users.md#discord) to a test
   server. In **Manage secrets**, save `DISCORD_BOT_TOKEN`,
   `ANTHROPIC_API_KEY` for the Publisher and `OPENAI_API_KEY` for the
   Announcer. Check access under **Workflow > Channels > Discord**.
3. Open **Workflow > MCP servers > hangingcontext**. Click **Review tools**
   and [review the news tools](../../docs/user/users.md#adding-a-server)
   offered by `https://hangingcontext.com/mcp` before clicking **Approve**.

![Publisher’s daily schedule at 7 AM Pacific time with the Enabled and Start now controls.](morning.png)

## Send one briefing

Click **Start server**. In the test channel, mention the bot by name and
send a message like *“Hello, can you hear me?”* Check **System > History**
to confirm the bot accepted it. Then open **Publisher > Schedule** and
click **Start now**. A manual run works while the schedule is paused.

1. In **History**, look for the Publisher fetching stories, writing
   `morning-news.md` and calling `PublishFiles`.
2. The Announcer listens for `publisher:finish_turn`. Its **Uses files
   from** setting lets it read `/published/publisher/current/morning-news.md`.
   Check the Discord post for sources, locations and dates.

If the file was published but Discord stays quiet, check which chats
[can receive updates](../../docs/user/users.md#sending-chat-updates).
To automate the briefing, [set the time and zone](../../docs/user/users.md#running-on-a-schedule),
switch the schedule to **Enabled** and leave the server running.
