# Ask PG

Ask a startup question in Slack and check the answer against passages
from Paul Graham’s essays. The download includes the workflow and search
settings. **You’ll need to download the essays yourself.**

[Download the Ask PG playbook](ask_pg.yaml)

## Connect Slack and a model

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands beside the downloaded YAML. Choose a **new project
folder** because importing clears the destination.

```bash
semagentic init ~/bots/ask-pg-demo --from ask_pg.yaml
semagentic serve ~/bots/ask-pg-demo
```

1. [Set up a Slack app](../../docs/user/users.md#slack) with Socket Mode
   in a test workspace. Open the editor URL from the terminal and save
   `SLACK_APP_TOKEN` and `SLACK_BOT_TOKEN` in **Manage secrets**.
2. Open **Paul > Agent**. The example expects a local vLLM server running
   `unsloth/Qwen3.8-27B-NVFP4` at `http://localhost:8000/v1`. You can
   [choose another model](../../docs/user/users.md#choosing-a-model) that
   supports tool calls and supply its credentials instead.
3. Under **Workflow > Channels > Slack**, check who can reach the app.
   Anyone who can message it can ask about your documents by default.

## Download and index the essays

Start with these essays from [Paul Graham’s index](https://paulgraham.com/articles.html).
The links open web pages. Save each essay you have permission to use as
plain text or Markdown. If your browser only saves HTML, copy the title
and text into a plain text editor and save a separate file for each essay.

| Essay | Suggested filename |
| --- | --- |
| [Do Things that Don’t Scale](https://paulgraham.com/ds.html) | `ds.txt` |
| [How to Get Startup Ideas](https://paulgraham.com/startupideas.html) | `startupideas.txt` |
| [Frighteningly Ambitious Startup Ideas](https://paulgraham.com/ambitious.html) | `ambitious.txt` |

1. Open **Paul > Documents > Files**. Click **Add document files**, select
   your files and set the destination folder to `pg_essays`.
2. Open **Index**. For the configured `openai/text-embedding-3-small`
   embedding model, save `OPENAI_API_KEY` in **Manage secrets**. Choose
   **Keyword search** to skip embeddings.
3. Click **Build index**. Wait for **Index complete**, then click
   **Start server**.

![Paul’s Documents tab with the pg_essays folder expanded and an essay open for comparison.](../../docs/user/images/paulg_rag.jpg)

## Check a reply against the text

Send the app a direct message in Slack.

> What do the essays suggest about finding your first customers? Name
> the essays you used.

Look for a `DocumentSearch` call in **System > History**. Open a named
essay in **Documents > Files** and compare it with the reply. If your
collection doesn’t cover the question, Paul should say so. If a new essay
is missing from results, [rebuild the index](../../docs/user/users.md#building-and-managing-an-index).
