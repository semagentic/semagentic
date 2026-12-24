# Playbooks

Each playbook includes a workflow you can import, a setup walkthrough
and a conversation to try as a visitor. For a first run with just a model
key, start with Trip Planner.

## Built-in chat

- [Trip Planner with visitor memory](trip_planner_memory/README.md) remembers
  a trip across chats. Change the budget, compare three plans and check
  that a second visitor has separate memories.
- [Map Navigator](map_nav/README.md) gets driving directions from Mapbox
  and opens an interactive route in the conversation.

## Messaging apps

- [Apartment Manager](apartment/README.md) lets invited Telegram visitors
  report a problem and routes the request to a second task for triage.
- [Ask PG](ask_pg/README.md) searches your copies of Paul Graham’s essays
  and names the sources in a Slack reply.
- [GameDay](gameday/README.md) answers NFL questions on Discord. One task
  chats with visitors while another searches the web.
- [Morning News](morning/README.md) publishes a daily briefing on a schedule
  and announces it in Discord chats.

## Before you import

As the admin, [install Semagentic](../docs/user/users.md#install) and
start Docker. Download the YAML from the walkthrough and run its commands
in the download folder. Choose a **new project folder** for each example.
Importing into an existing project clears its contents.

Add credentials in [Manage secrets](../docs/user/users.md#api-keys).
Model calls and external tools can incur charges. Check
[who can use the bot](../docs/user/users.md#admission-and-invites)
before starting a messaging app, and click **Stop server** when you finish.
