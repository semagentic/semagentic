# Apartment Manager

A resident reports a problem on Telegram. The Operator asks for details,
then passes the complaint to Triage. Only the Operator talks to the visitor.

[Download the Apartment Manager playbook](apartment.yaml)

## Invite a test visitor

[Install Semagentic](../../docs/user/users.md#install) and start Docker.
Run these commands beside the downloaded YAML. Choose a **new project
folder** because importing clears the destination.

```bash
semagentic init ~/bots/apartment-demo --from apartment.yaml
semagentic serve ~/bots/apartment-demo
```

1. Create a [Telegram bot](../../docs/user/users.md#telegram) with BotFather.
   Open the editor URL from the terminal. In **Manage secrets**, save
   `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY` for the Operator and
   `OPENAI_API_KEY` for Triage.
2. Read the **Triage** prompt. Replace the example billing number with
   the right contact for your building before inviting residents.
3. In **Workflow > Channels > Telegram**, keep **Invited visitors only**.
   Click **Create invite** and copy the one-time `/start CODE` command
   before leaving the page. Share it privately with the test visitor.

![Telegram settings for the Operator and Triage workflow with invitation-only access and Create invite.](apartment.png)

## Report a broken dryer

Click **Start server**. As the visitor, open a private chat with the bot,
send the invitation command and then describe the problem.

> The dryer in the second-floor laundry room runs but never heats up.

If the Operator asks which machine, reply *“The one marked 2B.”*
Expect the Operator to explain that the dryer needs repair. The example
can classify complaints and suggest next steps. It has no connection to
a ticketing or dispatch system.

In **System > History**, follow the complaint from Operator to Triage on
`triage` and the recommendation back on `advice`. If the conversation
never starts, check [Allowed visitors](../../docs/user/users.md#admission-and-invites)
for the Telegram account that redeemed the code.
