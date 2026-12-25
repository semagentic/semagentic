# Apartment Manager

A resident sends a Telegram message saying the dryer is broken. Before
anyone can help, you need to know which dryer and what’s wrong with it.
You’ll set up a bot that asks for those details, then decides where the
request belongs.

The **Operator** is the only task residents talk to. A second task,
**Triage**, sorts each complaint into equipment repair, billing,
community feedback or a request the building can’t handle. You’ll try
the bot as a resident, then switch back to the editor to see exactly
what the Operator passed to Triage.

You’ll need Telegram, an Anthropic API key and an OpenAI API key for
the models in this example. Model calls can incur charges. Use a test
bot and fictional details. This workflow has no connection to a work
order system and can’t dispatch a repair crew.

## 1. Open the apartment project

[Install Semagentic](../../docs/user/users.md#install), start Docker and
[download the Apartment Manager playbook](apartment.yaml). Open a
terminal in the download folder. On Windows, use your WSL terminal.

The first command below imports the bot. Use a **new project folder**
because running `init` on an existing project clears its contents.

```bash
semagentic init ~/bots/apartment-demo --from apartment.yaml
semagentic serve ~/bots/apartment-demo
```

Leave the terminal open and paste the full address after `open` into your
browser. That private link opens the editor for you as the **admin**.
In a moment you’ll create a separate invitation for the **visitor**.

## 2. Give the Operator a building policy

If **Manage secrets** opens, you can dismiss it until the next step.
Click **Operator** in the sidebar and read the **System prompt** on
the **Agent** tab. It tells the Operator to gather the complaint and
wait for advice. Where does that advice come from?

Open **Graph**. Follow the arrow named `triage` from Operator to Triage.
The arrow named `advice` takes the answer back. The little chat bubble
on the Operator shows which task can talk to residents.

![At 100% zoom, triage leads from the Operator to Triage and advice leads back to the Operator.](apartment-workflow.png)

Select **Triage** in the sidebar and open **Agent**. Read the four
rules in **System prompt**. The billing rule contains an example phone
number. Replace just that line with a rule you can recognize in the reply.

```text
2. For billing questions, ask the resident to contact the front desk
   on weekdays between 9 AM and 5 PM. Do not ask for payment details.
```

![Triage’s Agent tab shows all four rules. The second directs residents to the front desk on weekdays between 9 AM and 5 PM.](apartment-triage.png)

Wait for **saved** in the sidebar. You’ll test this change after reporting
the broken dryer. Before using the bot with real residents, check all four
rules against your building’s procedures.

## 3. Connect a Telegram bot

1. In Telegram, open [@BotFather](https://t.me/BotFather). Send
   `/newbot` and follow the prompts to choose a display name and username.
   Keep the username so you can find the bot later. BotFather also gives
   you a [bot token](https://core.telegram.org/bots/tutorial). Keep it private.
2. In Semagentic, go to **System > Settings > Danger zone > Manage secrets**.
   Under **Channels**, paste the token into `TELEGRAM_BOT_TOKEN`.
3. Under **Models**, add `ANTHROPIC_API_KEY` for the Operator
   (`claude-sonnet-5-5`) and `OPENAI_API_KEY` for Triage
   (`gpt-5.6-sol`). Leave other fields as they are and click **OK**.
   On Linux and WSL, enter and confirm your keychain passphrase when asked.

Already using another Telegram bot? Projects under the same operating
system account [share the token](../../docs/user/users.md#api-keys).
Check which projects use it before replacing it.

## 4. Invite yourself as a resident

Open **Workflow > Channels > Telegram**. Check that **Who can use this
bot** is set to **Invited visitors only**. This lets you give one
resident access without opening the bot to everyone who finds its name.

![Telegram channel settings with Invited visitors only selected and Create invite below the optional label.](apartment-telegram.png)

1. Enter `Laundry test` as the optional label and click **Create invite**.
2. Copy the full `/start CODE` command before leaving this page. Each
   [invitation](../../docs/user/users.md#admission-and-invites) works
   once and expires after seven days.
3. Click **Start server**. In Telegram, find the bot by its username,
   open a private chat and send the command you copied.
4. Back on the Telegram settings page, click **Refresh channel and
   allowed visitors**. Look for your Telegram account in **Allowed visitors**.

The bot token connects Semagentic to Telegram. The invite code lets a
visitor in. Only the invite command and the bot’s username go to a resident.

## 5. Report a problem, then change the subject

In the same Telegram chat, send a short message that leaves out some details.

> The dryer is broken. Can someone help?

The Operator should ask a question before deciding what to do. Give it
enough information to identify the machine and the fault.

> It’s dryer 2B in the second-floor laundry room. It runs but never heats up.

Look for a reply explaining that the machine needs repair. A reply
describing the next step doesn’t mean a ticket was filed.

Now try the rule you edited earlier.

> I also have a question about a laundry charge. Who can I talk to, and when?

The reply should mention the front desk and the weekday hours you set.
If you see the sample phone number, check the saved **Triage** prompt.

## 6. Follow the complaint from Operator to Triage

In the editor, open **System > History** and choose the Telegram chat.
If you only see the conversation, click **Show the full transcript**.
Find the message the Operator sent on `triage`. Did it include the
machine number, location and symptom?
Follow the reply on `advice` and compare it with the wording in Telegram.
The resident sees the Operator’s reply while you can inspect both tasks.

**Still being asked for an invite?** A plain `/start` omits the code.
Create a fresh invite and send the complete command in a private chat
from the account you intend to admit.

When you finish, click **Stop server** and press **Ctrl+C** in the
terminal. Next time, run `semagentic serve ~/bots/apartment-demo` and
click **Start server**. The same admitted Telegram account can continue
without a new invite.
