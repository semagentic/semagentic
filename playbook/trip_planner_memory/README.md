# Trip Planner with visitor memory

Alex is planning a week in Japan. The budget is set, but there’s still a
question about Kyoto. A few days later Alex comes back, opens a new chat
and asks, *“What were we still deciding?”*

You’ll try that conversation as Alex. Then you’ll change the budget,
compare three itineraries and come back as a different visitor to check
what stays private. Along the way you’ll see how the Concierge chooses
what to remember and what to share with the planners.

You’ll need an OpenAI API key for the default models. The example runs
in a local browser and uses fictional trip details. The planners estimate
costs. They can’t look up live prices, check availability or book a trip.

## 1. Open the project

[Install Semagentic](../../docs/user/users.md#install), start Docker and
[download the Trip Planner playbook](trip_planner_memory.yaml). Open a
terminal in the folder containing the download. On Windows, use WSL.

Choose a **new project folder**. Running `init` on an existing project
clears its contents, including any visitor memory. You’ll only need to
import the playbook once.

```bash
semagentic init ~/bots/trip-memory-demo --from trip_planner_memory.yaml
semagentic serve ~/bots/trip-memory-demo
```

Leave the terminal running. Open the full address printed after `open`
in your browser. This is your private editor as the **admin**.

In **Manage secrets**, enter `OPENAI_API_KEY` under **Models** and click
**OK**. If the dialog didn’t open, go to **System > Settings > Danger
zone > Manage secrets**. On Linux and WSL, set or confirm your keychain
passphrase when asked.

All four tasks use `gpt-5.6-sol`. To run locally instead, [choose a model](../../docs/user/users.md#choosing-a-model)
that supports tool calls on each task’s **Agent** tab. Leave room for
the prompt and the trip details. For a 32,768-token context, try setting
**Default output tokens** to 4,096 on each task.

## 2. Meet the Concierge

Select **Concierge > Agent**. Check that **Interaction** says **Yes —
agent chats and remembers visitors**. This is the task that talks to
Alex. It’s also the only task with direct access to [visitor memory](../../docs/user/users.md#memory).

Open **Memory**. The **Memory consent message** is what Alex will see
before the first chat. You can use the default or write your own.
Under **Memory instructions**, you decide which travel details the
Concierge should keep when a visitor allows memory.

![The Concierge’s Memory tab shows the consent message and instructions for saving preferences and trip facts, followed by the visitor limits and daily compaction settings.](trip-memory.png)

The Concierge keeps separate notes for Alex’s preference for trains and
the Japan trip under **Facts**. Only the preference belongs in the
**Profile**. When the trip ends, the preference should remain.

When you copy these instructions, try swapping in two examples from your
own workflow. In **Memory instructions**, show how a visitor might express
a lasting preference and a one-time request. In **Compaction instructions**,
say what to keep once that request is complete.

This playbook uses keyword search. You don’t need an embedding key.
Both conversations and the daily memory cleanup use model tokens.

## 3. Start a chat as Alex

The Concierge needs to know which visitor is coming back. You’ll give
Alex a local sign-in link that identifies the same account across chats.

1. Click **Start server**. When the sidebar shows **Running**, click
   **…** beside **Open chat**.
2. Keep **Local only** selected. Under **Visitor sign-in**, enter `alex`
   and click **Create sign-in link**.
3. Click **Open chat** beside the new link. Check that the chat header
   shows **alex**. Keep this link private. Anyone who can use it can
   chat as Alex.
4. Choose **Yes, continue** so the Concierge can pick up the trip in a
   later chat. Alex can change this choice in **Chat settings**.

In the Chat viewer, send the message below. Choose future dates if the
example dates have passed.

> I usually prefer trains. Two of us are going to Japan April 10–17,
> 2027. Our total budget is USD 4,000 excluding flights.
> I haven’t decided whether to include Kyoto.

Wait for the reply, then click **End this chat**. Closing a browser tab
can leave a conversation open. Ending the chat gives you a way to test
what the Concierge knows without the old conversation in front of it.

## 4. Inspect what was saved

Return to the editor and open **System > Visitors**. Select **alex**.
Read the **Profile**, then open the Japan trip under **Facts**. Check
for the preference for trains, the USD 4,000 budget and the open question
about Kyoto. The exact wording and number of facts can vary.

![Alex’s profile records a preference for trains. The saved Japan trip includes the budget and the question about Kyoto.](trip-visitors.png)

**Don’t see Visitors?** The section appears once the first profile or
fact is saved. Open **System > History** and choose Alex’s chat. If tool
calls are hidden, click **Show the full transcript**. Look for `MemoryUpdateProfile` and
`MemorySave` and check whether they succeeded.

The Concierge also tidies up saved information daily at 03:00 UTC while
the server runs. To try [compaction](../../docs/user/users.md#compaction)
now, open **Concierge > Memory** and click **Run now**. Wait for the pass
to finish. Under **System > Visitors**, click **Refresh visitors**.
You should still find the train preference and one current Japan trip.
Cleanup skips visitors with open chats.

## 5. Come back and change the plan

Open a new chat as `alex` in this project. If the link has expired, repeat
step 3 with the same account ID. Ask the question without giving away
the destination or the amount.

> What were we still deciding about my trip? What was the budget?

Look for Kyoto and USD 4,000. Those details came from the saved trip.

![In a new chat, Alex asks about the unfinished decision and the Concierge recalls Kyoto and the budget.](trip-return.png)

Now make a correction and ask the planners to use it.

> My budget for Japan has gone up to USD 5,000. Can you compare
> three options that include Kyoto?

In **System > History**, open the new chat and show the full transcript.
The Concierge sends one message on `brief`. The Budget, Balanced and
Splurge planners each get a copy. Check the brief for the new budget.
Each planner returns a proposal, and the Concierge compares all three
in one reply. Click **End this chat** when it finishes.

## 6. Switch visitors, then forget the trip

1. Open the **…** dialog again. Create a local sign-in link for `sam`.
   Use **Copy link** and paste it into a private browser window so you
   can keep Alex’s tab separate. Check for **sam** in the header.
2. Choose **Yes, continue** as Sam. Ask *“What trip and travel preferences
   did I save last time?”* Sam should see none of Alex’s details. End Sam’s chat.
3. Back in the original browser, open a fresh chat as `alex`. Ask
   *“What’s my current budget for Japan?”* Expect USD 5,000. Refresh
   **Visitors** to check that the new amount replaced the old one.

Alex has decided to cancel the trip but still likes taking trains.
Ask the Concierge to forget one thing and keep the other.

> Forget my entire Japan trip, but keep my travel preferences.

After the reply, click **End this chat**. Start one last chat as `alex`
and ask *“How do I prefer to travel? What trips are still saved?”*
The rail preference should remain and the Japan trip should be gone.

Forgetting saved facts leaves earlier messages in chat history. As
the admin, you can still [review or delete visitor memory](../../docs/user/users.md#managing-visitors)
after clicking **Stop server**. Press **Ctrl+C** in the terminal to exit.
Next time, run `semagentic serve ~/bots/trip-memory-demo`, click **Start
server** and sign in with the same account ID.
