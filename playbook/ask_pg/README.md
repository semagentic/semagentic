# Ask PG

Imagine a founder asks in Slack, *“How do I find my first customers?”*
You remember reading an essay about that, but you can’t recall its title.
You’ll build a Slack app that searches a small collection of Paul Graham’s
essays and names the ones it used to answer.

The playbook has one task, **Paul**. As the **admin**, you’ll give Paul
three documents and build a searchable index. As a **visitor**, you’ll
ask a question in Slack, check the answer against a passage, then try
a question none of the essays can answer.

You’ll need a Slack workspace where you can install a test app and an
OpenAI API key for the hosted setup below. If you run vLLM locally, you
can use it with keyword search. **You supply the essays.** The download
contains the workflow and search settings.

## 1. Open the project

[Install Semagentic](../../docs/user/users.md#install), start Docker and
[download the Ask PG playbook](ask_pg.yaml). In a terminal, open the
folder containing `ask_pg.yaml`. Use your WSL terminal on Windows.

Import the playbook into a **new project folder**. Running `init` on an
existing project clears its contents, including the documents you add.

```bash
semagentic init ~/bots/ask-pg-demo --from ask_pg.yaml
semagentic serve ~/bots/ask-pg-demo
```

Leave the terminal running. Open the full address printed after `open`
in your browser and keep it private. If **Manage secrets** opens, you
can enter your `OPENAI_API_KEY` under **Models** now. Click **OK** and
set a keychain passphrase if asked.

## 2. Give Paul three essays to search

Open **Paul > Documents > Files**. You should see a message saying the
task needs files for `pg_essays`. This is the folder Paul’s instructions
tell it to search. You’ll fill it before starting the bot.

![The empty pg_essays folder under Paul’s Files tab has its own Upload files button.](ask-pg-upload.png)

Create a folder called `pg_essays` on your computer. Open the following
links from [Paul Graham’s essay index](https://paulgraham.com/articles.html).
For each essay you have permission to use, save the title, source URL
and text in a separate plain text or Markdown file. If your browser
saves HTML, paste the text into a plain text editor first.

| Essay | Suggested filename |
| --- | --- |
| [Do Things that Don’t Scale](https://paulgraham.com/ds.html) | `ds.txt` |
| [How to Get Startup Ideas](https://paulgraham.com/startupideas.html) | `startupideas.txt` |
| [Frighteningly Ambitious Startup Ideas](https://paulgraham.com/ambitious.html) | `ambitious.txt` |

1. Back in **Files**, click **Upload files** on the `pg_essays` card.
   The picker asks for a folder. Select the folder you just created.
2. Check that the editor found three files and click **Upload**.
3. Expand `pg_essays` and click `ambitious.txt`. You should see the
   title and text in the preview. If you see HTML tags, save a plain
   text copy before continuing.

![Paul’s Files tab shows all three files in pg_essays. The preview of ambitious.txt includes the essay title, URL and a short excerpt.](ask-pg-files.png)

*This example uses a short excerpt from [Frighteningly Ambitious Startup Ideas](https://paulgraham.com/ambitious.html).
Your preview will show the text you saved.*

## 3. Choose how Paul finds passages and writes replies

Uploading lets **you** read the files. Building an index lets **Paul**
search them. The search model and the model that writes the answer have
different jobs.

Under **Paul > Documents**, open **Index**. Check that `pg_essays`
shows three files. The default, **Keyword and vector search**, uses
OpenAI’s `text-embedding-3-small` to find passages related in meaning
to a question, even if the wording differs. This sends document text
to OpenAI. For a local index, choose **Keyword search** instead.

![Paul’s Index tab shows three files in pg_essays, the search method and Build index.](ask-pg-index.png)

Click **Build index** and wait for **Index complete**. If the button is
disabled, check the message beneath the model and use **Manage secrets**
to supply the embedding key.

Now choose the model that will write Paul’s replies. Open **Paul > Agent**
and choose **OpenAI > gpt-5.6-sol** under **Model**. Keep the imported
model if you already serve `unsloth/Qwen3.8-27B-NVFP4` with vLLM at
`http://localhost:8000/v1`.

A hosted chat model receives the question and retrieved passages even
when you choose keyword search. Hosted model calls and indexing can
incur charges.

## 4. Connect the app to Slack

Open [Your Apps in Slack](https://api.slack.com/apps). Choose **Create New
App**, then **From scratch**. Name the app **Ask PG** and choose your
test workspace.

In Semagentic, open **Workflow > Channels > Slack**. Find the two token
names in **Channel settings**. The app token opens the connection that
carries incoming messages. The bot token lets Paul send the answer.
Leave the names in place. You’ll store both values in **Manage secrets**.

![The Slack channel shows SLACK_BOT_TOKEN and SLACK_APP_TOKEN above Manage secrets. The status reads Tokens missing before setup.](ask-pg-slack.png)

1. Enable [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/).
   When Slack asks, generate an app-level token with `connections:write`.
   On the Slack page in Semagentic, click **Manage secrets**. Paste this
   token into `SLACK_APP_TOKEN` under **Channels**.
2. In Slack, open **OAuth & Permissions**. Under **Bot Token Scopes**,
   add `chat:write`, `files:write`, `im:history` and `app_mentions:read`.
3. In **Event Subscriptions**, enable events. Subscribe to the bot events
   `message.im` and `app_mention`, then save. Under **App Home**, enable
   the [Messages tab](https://docs.slack.dev/surfaces/app-home/) and
   allow workspace members to send messages.
4. Install the app to your workspace and authorize it. Copy the **Bot
   User OAuth Token** into `SLACK_BOT_TOKEN` in Semagentic. Leave existing
   keys in place, click **OK** and confirm the passphrase if prompted.

In **Workflow > Channels > Slack**, check that **Who can use this bot**
matches your audience. By default, anyone who can message the app can
ask about these documents. Click **Start server** and look for **Running**.

## 5. Ask a question and check the source

In Slack, open **Ask PG** and send a direct message in **Messages**.

> How could a founder find the first few customers for a new product?
> Give me one concrete suggestion and name the essay it comes from.

Paul should name an essay and explain the suggestion. To check the
answer, open **System > History** in the editor and select the Slack
chat. If you only see the conversation, click **Show the full transcript**.
Find the `DocumentSearch` call and look at the results.
Which file did the passage come from? Open that file in **Paul >
Documents > Files** and compare the paragraph with the Slack reply.

Now test the limits of your collection.

> What was our company’s revenue last Tuesday? Which essay gives that figure?

Paul should explain that the essays don’t contain that information.
You’ve just tested both finding evidence and recognizing when it’s missing.

**No message in Slack?** Check [both Slack tokens and the event subscriptions](../../docs/user/users.md#slack).
If you changed scopes after installation, reinstall the app in Slack.

**Added another essay?** Use **Add document files**, set the folder name
to `pg_essays` and click **Add to source**. Under **Index**, click
[Rebuild index](../../docs/user/users.md#building-and-managing-an-index)
and wait for completion before asking about the new material.

To finish, click **Stop server** and press **Ctrl+C** in the terminal.
Next time, run `semagentic serve ~/bots/ask-pg-demo` and click **Start
server**. Your documents and index stay in the project.
