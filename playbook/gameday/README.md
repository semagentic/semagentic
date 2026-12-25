# Game Day

You’re watching a replay with friends on Discord. Someone remembers the
winning touchdown but can’t remember who caught the pass. You’ll build
a bot that can settle the question and show you where the answer came from.

**Game Day** has two tasks. The **Operator** talks to visitors in Discord.
The **Expert** searches for game reports and sends the findings back to
the Operator. You’ll try both a greeting and a football question, then
look inside the editor to see why they took different paths.

You’ll need a Discord server where you can add a bot, an OpenAI API key
and a search key from Parallel, Brave or Tavily. The steps below use
OpenAI for both tasks. If you already run vLLM, you can use it for the
Expert instead. Searches and model calls can incur charges.

## 1. Open Game Day in the editor

[Install Semagentic](../../docs/user/users.md#install), start Docker and
[download the Game Day playbook](gameday.yaml). Open a terminal in the
folder containing `gameday.yaml`. On Windows, use your WSL terminal.

Import the playbook into a **new folder**. Running `init` on an existing
project clears its contents.

```bash
semagentic init ~/bots/gameday-demo --from gameday.yaml
semagentic serve ~/bots/gameday-demo
```

Leave the terminal open. Copy the full address after `open`, including
the token, into your browser. This opens the editor, where you’re the
**admin**. Keep that address private. Visitors will talk to the bot in
Discord.

## 2. Give the Expert a model and a search key

Open **Manage secrets** if it isn’t already on screen. You’ll find it
under **System > Settings > Danger zone**.

1. Under **Models**, enter your `OPENAI_API_KEY`.
2. Under **Tools**, fill in just one of `PARALLEL_API_KEY`,
   `BRAVE_SEARCH_API_KEY` or `TAVILY_API_KEY`. Leave any existing keys
   alone and click **OK**. On Linux and WSL, enter and confirm your
   [keychain passphrase](../../docs/user/users.md#the-keychain-passphrase-linux)
   when asked. You’ll use it again to save the Discord token.

Select **Operator > Agent**. The model is already `gpt-5.6-luna`.
Now select **Expert > Agent**. The imported Expert expects
`nvidia/Qwen3.8-Flash-Next-FP4-Local` on a local vLLM server at
`http://localhost:8000/v1`. Unless you have that server running, open
**Model** and choose **OpenAI > gpt-5.6-luna** here too.

The two tasks can use the same model and still have different abilities.
Look under **Actions allowed** on the Expert. **Search web** finds reports.
**Fetch web page content** lets the Expert read a report in full.
Under **Workflow > Allowed hosts**, look for `nfl.com` and `espn.com`.
These are among the sites the workflow lets the Expert read.

![Game Day’s Allowed hosts list includes nfl.com and espn.com in the first two rows.](gameday-allowed-hosts.png)

## 3. Bring the bot into Discord

Use a private test server so you control who can spend your search and
model credits. If you already have a dedicated test bot there, skip to
saving its token.

1. In the [Discord Developer Portal](https://discord.com/developers/applications),
   create an application named **Game Day**. On **Bot**, use **Reset Token**
   to generate the new bot’s token. Copy it while it’s visible.
2. Back in Semagentic, open **Manage secrets**. Under **Channels**, paste
   the token into `DISCORD_BOT_TOKEN` and click **OK**. Projects run by
   the same operating system account [share this key](../../docs/user/users.md#api-keys).
   Check before replacing a token that another bot uses.
3. In Discord’s **Installation** settings, enable **Guild Install**. Under
   **Default Install Settings**, give the guild installation the `bot`
   scope and permission to view the test channel and send messages.
   Save the changes.
4. Copy the [installation link](https://docs.discord.com/developers/quick-start/getting-started),
   open it in your browser and choose **Add to server**. Select your
   test server and authorize the bot.

In Semagentic, open **Workflow > Channels > Discord**. Check **Who can use
this bot**. The playbook accepts anyone who can message it. For a larger
server, [limit access to invited visitors](../../docs/user/users.md#admission-and-invites)
before you start.

![Game Day’s Discord settings show the bot token name and who can message it. The Expert and Operator appear on the left.](gameday-discord.png)

Click **Start server**. Wait for **Running** on the Discord page.
That means Discord accepted the token.

## 4. Ask about the winning play

Switch to Discord. As a **visitor**, mention the bot itself in your
test channel. Pick its name from Discord’s suggestions when you type `@`.

> @Game Day Hi! What can I ask you about?

The Operator can handle a greeting on its own. Once it replies, ask
something that needs a game report.

> @Game Day In Super Bowl LVIII, who caught the winning touchdown pass?
> How did the play unfold? Please link to the game report.

Look for a player’s name, a description of the play and a source you
can open. Reply directly to the bot’s message with a follow-up.

> How many yards was that touchdown?

Check both answers against the [NFL’s game report](https://www.nfl.com/news/chiefs-qb-patrick-mahomes-named-super-bowl-lviii-mvp).
Mecole Hardman caught a three-yard pass from Patrick Mahomes in overtime.
The follow-up tests whether the Operator knows which play you mean
without asking for the game again.

Everyone in the channel shares this conversation. Use a direct message
if you want to try the same questions privately.

## 5. Follow the question through the workflow

Back in the editor, select **Operator > Graph**. The two arrows give
you a way to follow the conversation. The Operator can answer a greeting
on its own. For a question that needs research, it sends a message on
`ask` and waits for an answer on `explain`.

![At 100% zoom, ask leads from the Operator to the Expert and explain brings the findings back.](gameday-workflow.png)

Open **System > History** and select the Discord chat. If you only see
the conversation, click **Show the full transcript**. Compare the
greeting with the touchdown question.

1. Look for the Operator sending the question to the Expert on `ask`.
2. Find the Expert’s `WebSearch` call. Compare the results with the source
   in the answer. You may also see `WebFetch` opening a report.
3. Follow the findings back to the Operator on `explain`. The Operator
   turns them into the reply you saw in Discord.

**No reply in Discord?** Check for **Running**, then try a direct message.
If that works, check the bot’s channel permissions and make sure you
selected the bot’s own name in the mention.

**Search worked but the article didn’t open?** Look at the hostname in
the failed `WebFetch` call. A search result can point to a site outside
the workflow’s [allowed hosts](../../docs/user/users.md#gateway-and-egress).

When you finish, click **Stop server** and press **Ctrl+C** in the
terminal. Next time, run `semagentic serve ~/bots/gameday-demo` and click
**Start server** to reconnect the bot.
