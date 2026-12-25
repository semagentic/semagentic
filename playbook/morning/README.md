# Morning News

You’d like to wake up to a news briefing in Discord. The stories should
be ready when you open the channel, even if nobody has asked for the news
that morning.

You’ll set up two tasks. At 7 AM, the **Publisher** looks up stories and
writes a briefing. When it finishes, the **Announcer** reads the file and
posts it to Discord. You’ll run the whole sequence once by hand, check
what arrived and then choose when it should happen every day.

You’ll need a private Discord test server where you can add a bot, an
Anthropic API key and an OpenAI API key. **Use a dedicated test bot.**
A manual test can send a real announcement to every Discord chat where
this project has accepted a message. The Publisher runs once and the
Announcer uses model tokens for each of those chats.

## 1. Import the playbook and pause the schedule

[Install Semagentic](../../docs/user/users.md#install), start Docker and
[download the Morning News playbook](morning.yaml). Open a terminal in
the download folder. On Windows, use your WSL terminal.

Use a **new project folder**. Running `init` on an existing project
clears its contents.

```bash
semagentic init ~/bots/morning-demo --from morning.yaml
semagentic serve ~/bots/morning-demo
```

Leave the terminal running. Copy the full address after `open` into
your browser and keep it private. This opens the editor for you as
the **admin**. If **Manage secrets** appears, dismiss it for now.

Click **Publisher > Schedule**. Find `schedule-1`. It’s set to run every
day at 7 AM in `America/Los_Angeles`. The schedule only runs while the
workflow server is running, so you have time to change it.

![The Publisher’s Schedule tab shows the daily time and time zone. The schedule is enabled and Start now is unavailable while the server is stopped.](morning-schedule.png)

Click **Enabled** so the control reads **Paused**. This keeps the
schedule and lets you test the briefing with **Start now** later.

## 2. Connect the news source

Open **Publisher > Agent**. Read the **System prompt**. It asks the
Publisher to include sources, locations and dates, write the result to
`morning-news.md` and publish that file. First it needs a way to find
current stories.

1. Under **Workflow > MCP servers**, open **hangingcontext**. This is
   the news service the playbook uses. The server URL is
   `https://hangingcontext.com/mcp`. The workflow already allows the
   host under **Workflow > Allowed hosts**.
2. Click **Review tools**. Read through the descriptions and inputs,
   including the tools for listing recent stories and looking up a
   particular story.
3. If you’re comfortable giving the Publisher these tools, click
   **Approve these … tools**. Check that the server now shows the
   approved tools.

![The hangingcontext server page lists the approved tools available to the Publisher.](../../docs/user/images/mcpservers.jpg)

## 3. Give the Announcer a place to post

In the [Discord Developer Portal](https://discord.com/developers/applications),
create an application named **Morning News**. On **Bot**, use **Reset
Token** to generate the new bot’s token. Keep it private.

1. In Semagentic, open **System > Settings > Danger zone > Manage secrets**.
   Save `DISCORD_BOT_TOKEN` under **Channels**. If a token is already
   there, check which projects use it before replacing it.
   [Secrets are shared](../../docs/user/users.md#api-keys) by projects
   under your operating system account.
2. Under **Models**, add `ANTHROPIC_API_KEY` for the Publisher
   (`claude-opus-5-5`) and `OPENAI_API_KEY` for the Announcer
   (`gpt-5.6-luna`). Leave other fields as they are and click **OK**.
   Enter and confirm a keychain passphrase if prompted.
3. In Discord, open **Installation** and enable **Guild Install**.
   Under **Default Install Settings**, select the `bot` scope and
   allow the bot to view the test channel and send messages. Save your
   changes. Open the [installation link](https://docs.discord.com/developers/quick-start/getting-started)
   and choose **Add to server**. Select your private test server.

Back in Semagentic, check **Workflow > Channels > Discord**. Anyone who
can message the bot can use it by default. Click **Start server** and
wait for **Running**.

Now switch to Discord as a **visitor**. Choose one test channel and
mention the bot itself. Select its name from the suggestions after
typing `@`.

> @Morning News Hello! This is our test channel for the briefing.

In the editor, open **System > History** and find the message from that
channel. This first exchange gives the Announcer a destination. Adding
the bot to a Discord server alone doesn’t tell it where to post.

## 4. Send the first briefing

Open **Publisher > Schedule** and click **Start now** once. Leave the
schedule paused. You can watch the job in **System > History**. Open the
row with a clock beside `schedule-1`. If tool calls are hidden, click
**Show the full transcript**.

Follow the work from the news source to your test channel.

1. The Publisher looks up stories, writes `morning-news.md` and calls
   `PublishFiles`. On a successful first publication, the schedule card
   shows **Last run published**.
2. Open the Discord conversation in **History**. Look for the Announcer
   reading `/published/publisher/current/morning-news.md`. The word
   `current` points to the latest published copy.
3. In Discord, look for a new message containing the briefing. Pick one
   story and check its source, location and date against the report.

How does the Announcer know when the briefing is ready? Select
**Announcer > Agent** and scroll below the prompt. **Uses files published
from** gives it access to the Publisher’s file. Under **Listens to**,
**Publisher: finish turn** tells it when to read.

![The Announcer can read files published by the Publisher and listens for Publisher: finish turn.](morning-announcer.png)

**File published but no message?** Check both settings above. The
Announcer also needs a [chat that has already sent a message](../../docs/user/users.md#sending-chat-updates).

**No file?** Open the scheduled run in **History** first. A failed run
won’t trigger the Announcer. Check the Publisher’s model key and the
[news server approval](../../docs/user/users.md#adding-a-server) before
running another test.

## 5. Choose your morning delivery time

Once you’re happy with the test, go back to **Publisher > Schedule**.
Set the time and time zone for your audience, then click **Paused** to
switch it to **Enabled**. Read **Next run** on the card to confirm
when the next briefing will go out.

Keep the computer awake with Docker and `semagentic serve` running.
You can close the browser. To skip automatic deliveries, pause the
[schedule](../../docs/user/users.md#running-on-a-schedule) again.

If this was just a test, leave it paused, click **Stop server** and press
**Ctrl+C** in the terminal. To come back, run
`semagentic serve ~/bots/morning-demo` and click **Start server**.
