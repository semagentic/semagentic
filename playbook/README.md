# Playbooks

A playbook gives you a working example to open in the editor. You’ll
start with the tasks already connected, configure the services they use
and try a conversation as a visitor. Then you’ll go back to the editor
to see how the workflow produced the answer.

**First time here?** Start with [Trip Planner](trip_planner_memory/README.md).
With Docker and an OpenAI API key, you can run the whole example on your
computer without setting up a messaging app.

## Try a conversation in your browser

### [Trip Planner with visitor memory](trip_planner_memory/README.md)

*“What were we still deciding about my trip?”* Save a week in Japan,
end the chat and come back as the same visitor. Change the budget,
compare three itineraries and find out what a different visitor can see.

### [Map Navigator](map_nav/README.md)

*“Can we stop at Fort Mason on the way?”* Use OpenAI and Mapbox to
plan a drive through San Francisco. Open the map beside the conversation,
add a stop and ask for an image you can send to a friend.

## Connect a messaging app

### [Apartment Manager](apartment/README.md) · Telegram

*“The dryer is broken. Can someone help?”* Invite a test resident and
follow the complaint from the Operator to Triage. Edit a billing rule
and check that the next answer reflects your building’s policy.

### [Ask PG](ask_pg/README.md) · Slack

*“How could a founder find the first few customers?”* Supply three of
Paul Graham’s essays, build a searchable index and trace an answer back
to its source. Then ask something the essays can’t answer.

### [Game Day](gameday/README.md) · Discord

*“Who caught the winning touchdown pass?”* Give one task access to web
search while another talks to visitors. Compare a greeting with a
question that sends the Expert looking for a game report.

### [Morning News](morning/README.md) · Discord

*“Can we have the news ready before we arrive?”* Run the Publisher
once by hand, follow the briefing into a test channel and choose the
time zone for tomorrow’s delivery.

## Open your first playbook

1. [Install Semagentic](../docs/user/users.md#install) and start Docker.
   Pick a walkthrough above and check which accounts it uses.
2. Download the YAML file linked in the walkthrough. It contains the
   workflow’s tasks and settings. Keep your keys in
   [Manage secrets](../docs/user/users.md#api-keys).
3. Open a terminal in the folder containing the YAML. Run the walkthrough’s
   `semagentic init` command once to create a **new project folder**.
   Importing into an existing project clears its contents. To reopen
   a project later, use only `semagentic serve`.

**Using Windows?** Run the commands in your [WSL terminal](../docs/user/users.md#windows).
If your browser saved the file in Windows Downloads, you can open that
folder with `cd "/mnt/c/Users/your-name/Downloads"`. Replace `your-name`
with your Windows folder name. The examples create the projects under
`~/bots` in your Linux home folder.

As the **admin**, you decide [who can use the workflow](../docs/user/users.md#admission-and-invites).
Start with a private chat or test workspace. Model calls and external
tools can incur charges each time a visitor sends a message or a
scheduled task runs.
