# Trip Planner with visitor memory

Alex is planning a week in Japan. A few days later, Alex opens a new chat
and asks what’s still undecided. The Concierge can pick up at the question
of Kyoto, even though it no longer has the conversation that raised it.

[Download the Trip Planner playbook](trip_planner_memory.yaml)

![Alex returns to a new chat. The Concierge recalls the question about Kyoto, a USD 4,000 budget and a preference for trains.](trip-return.png)

## Set up the playbook

As the admin, [install Semagentic](../../docs/user/users.md#install) and
start Docker. Open a terminal in the folder containing the downloaded YAML.
Use a **new project folder**. Importing over an existing project clears its
contents, including visitor memory.

```bash
semagentic init ~/bots/trip-memory-demo --from trip_planner_memory.yaml
semagentic serve ~/bots/trip-memory-demo
```

1. Open the editor URL printed in the terminal. All four tasks use
   `gpt-5.6-sol`. Save `OPENAI_API_KEY` in [Manage secrets](../../docs/user/users.md#api-keys)
   or [choose a model](../../docs/user/users.md#choosing-a-model) that
   supports tool calls for each task. For a local model, leave room for
   the prompt in its context window. For example, set **Default output tokens**
   to 4,096 on each task for a 32,768-token context.
2. Open **Concierge > Memory** to review what the Concierge should remember.
   The playbook uses keyword search and schedules [compaction](../../docs/user/users.md#compaction)
   daily at 03:00 UTC while the server runs. Chat and compaction both use model tokens.
3. Click **Start server**, then **…** beside **Open chat**. Keep **Local only**
   selected. Under **Visitor sign-in**, enter `alex`, click **Create sign-in link**,
   then **Open chat** beside the link. Check that the chat header says **alex**.
   Keep each visitor’s link private.

## Save a trip

Use fictional details. Choose future dates if the example dates have passed.

> Please remember that I prefer trains. Save my Japan trip for April 10–17,
> 2027, for two people, with a total budget of USD 4,000 excluding flights.
> I haven’t decided whether to include Kyoto.

After the reply, click **End this chat**. In the editor, open
**System > Visitors > alex**. Look for a lasting preference in **Profile**
and the trip details under **Facts**. The number and wording of facts can vary.

![The Visitors screen shows Alex’s train preference in the profile. The saved Japan trip includes the budget and the question about Kyoto.](trip-visitors.png)

To try the overnight cleanup now, keep the server running and open
**Concierge > Memory > Run now**. Wait for the pass to finish, then refresh
**System > Visitors**. Alex’s profile should still include trains, and there
should be one current Japan trip. Cleanup skips visitors with open chats.

## Return and compare options

Start a new chat as `alex` in the same project. If the link has expired,
create another one with the same account ID.

> What were we still deciding about my trip? What was the budget?

Look for Kyoto and USD 4,000. Now give the Concierge a correction.

> Please update my Japan trip budget to USD 5,000, save that change and
> compare three options that include Kyoto.

Only the Concierge has direct access to [visitor memory](../../docs/user/users.md#memory).
It sends one brief to the Budget, Balanced and Splurge planners. Open
**System > History** to see the three tasks run. The Concierge compares
their replies in one message. All costs are estimates. The playbook has
no live price search or booking tools.

## Check what stays private and what gets forgotten

Click **End this chat** between checks so the previous transcript can’t
provide the answer.

1. Create a local sign-in link for `sam` and open it in a private browser window.
   Ask *“What trip and travel preferences did I save last time?”* Sam should
   see none of Alex’s details.
2. Back as `alex`, ask *“What’s my current budget for Japan?”* Expect USD 5,000.
   Check that the new amount replaced the old one under **System > Visitors**.
3. Tell the Concierge *“Forget my entire Japan trip, but keep my travel
   preferences.”* Check that the Japan facts disappear.
4. Start a fresh chat as `alex`. Ask *“How do I prefer to travel? What trips
   are still saved?”* The rail preference should remain and the Japan trip
   should be gone.

Forgetting saved facts leaves earlier messages in chat history. When you’re
finished, click **Stop server**. An admin can still
[review or delete visitor memory](../../docs/user/users.md#managing-visitors)
with the server stopped.
