# Chat server

A ready-made chat server for Semagentic's chat server channel. It puts a chat
bubble on your website that your visitors can type into. A Semagentic
workflow answers them.

Semagentic includes this package. Choose **Built-in** under **Channels >
Chat server > Hosting** to let Semagentic run it. Select **Chat server** as
the workflow channel and press **Start server**. Use **Open chat** in the
sidebar to open the visitor page or **…** to choose
[local or remote access](../docs/user/users.md#local-and-remote-access).
All visitors to that project share one
[chat server container](../docs/user/users.md#docker-containers). It uses
the agent runtime image and runs separately from the agents. The [user guide](../docs/user/users.md#chat-server)
covers sharing that page and signing in to use memory.

This guide covers **External** hosting. Choose it to run the server on
your website and use your site's login. The folder also runs independently
with just Python's standard library.

- [How it fits together](#how-it-fits-together)
- [What you need](#what-you-need)
- [Set it up](#set-it-up)
- [Try it on your own machine](#try-it-on-your-own-machine)
- [Put the bubble on your pages](#put-the-bubble-on-your-pages)
- [Settings](#settings)
- [What you are responsible for](#what-you-are-responsible-for)
- [Signed-in shoppers](#signed-in-shoppers)

## How it fits together

```
visitor's browser            your website                       Semagentic install
┌──────────────┐  sends ──► ┌──────────────────┐ ◄── asks ──  ┌───────┐
│ chat bubble  │ ◄── asks   │  chat server     │  replies ──► │ relay │ ──► workflow
└──────────────┘            │  chats.sqlite3   │              └───────┘
                            └──────────────────┘
```

- A visitor types into the bubble. The bubble sends the message to the chat
  server, which saves it.
- The Semagentic relay asks the chat server for new messages every few
  seconds, and sends the workflow's replies back to it.
- The bubble asks the chat server for replies, and shows them.

Nothing connects to the Semagentic install. It asks the chat server, so it
can run anywhere, even on a laptop behind a home router.

Everything is kept in one SQLite file. Each visitor gets a chat of their own,
told apart by a random chat id. The design, and the protocol for anyone who
wants to write their own chat server, is in Semagentic's
[docs/design/chat-server.md](../docs/design/chat-server.md).

## What you need

- Python 3.10 or later on your website's server. The chat server uses only
  Python's standard library.
- A web server in front of it that answers on HTTPS, on port 443, such as
  nginx, Apache or Caddy. The Semagentic install connects only to HTTPS on
  port 443, through its egress proxy, as it connects to Discord or Slack.
- Your website and the chat server on the same site, such as
  `https://shop.example/` and `https://shop.example/chat/`. The bubble
  talks only to its own site.

## Set it up

1. **Copy this folder** to your server, for example to `/srv/chat_serv`. Keep
   its name, `chat_serv`: `python3 -m chat_serv` finds it by that name.

2. **Start the chat server.**

   ```
   cd /srv
   python3 -m chat_serv serve --database /srv/chats.sqlite3 --port 8080 \
       --public-url https://shop.example
   ```

   The first time, it makes the **chat server token** and prints it. The relay
   shows the token to prove it is your install. It is printed only that once,
   because the chat server keeps only a hash of it. `python3 -m chat_serv make-token
   --database /srv/chats.sqlite3` makes a new one, and the old one stops
   working.

   It listens on `127.0.0.1:8080`, on plain HTTP. `--public-url` is your
   site's HTTPS address, the one the install reaches the chat server at. The
   chat server cannot find it out, because it listens behind the web server, so
   it is told. It prints the chat server address made from it:
   `https://shop.example/chat/api`. Keep the chat server running with your
   server's usual tool, such as a systemd service.

3. **Pass `/chat/` on to it** from your web server. With nginx:

   ```
   location /chat/ {
       proxy_pass http://127.0.0.1:8080;
       proxy_set_header X-Forwarded-For $remote_addr;
       proxy_read_timeout 40s;
       proxy_buffering off;
       client_max_body_size 16m;
   }
   ```

   Then start the chat server with `--trust-forwarded-for`, so it sees each
   visitor's own address rather than the web server's.

   `client_max_body_size 16m` lets an image reply through: an image of up to
   10 MiB arrives as about 14 MiB of text. Without it, nginx refuses anything
   over 1 MiB, and the workflow's images never reach the chat.

4. **Tell the Semagentic install** where the chat server is. In the editor, open
   **Workflow > Channels > Chat server**:
   - select **External** under **Hosting** while the server is stopped, then
     store the token from step 2 as `CHAT_SERVER_TOKEN` with **Manage secrets**;
   - enter the chat server address, such as `https://shop.example/chat/api`;
   - choose **Chat server** as the workflow's channel, and start the server.

   The channel's status says **Running** once the relay has reached the
   chat server.

## Try it on your own machine

To test the external setup, choose **External** under **Hosting**.
The install reaches the chat server only at a public HTTPS address, as it reaches
Discord or Slack, never at `localhost`. `--demo` gives a chat server on your
machine one: it starts a Cloudflare quick tunnel, which needs no account, and
uses the tunnel's `https://….trycloudflare.com` address.

1. **Get `cloudflared`, once.** On Linux, run `uname -m` and download the
   matching binary as `~/cloudflared`:

   | `uname -m` | Download |
   | --- | --- |
   | `x86_64` | [Linux AMD64](https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64) |
   | `aarch64` | [Linux ARM64](https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64) |

   Make it executable and verify it runs:

   ```
   chmod +x ~/cloudflared
   ~/cloudflared --version
   ```

   For other systems, choose a build for your operating system and CPU from
   the [releases page](https://github.com/cloudflare/cloudflared/releases).

2. **Start the chat server with the demo.**

   ```
   python3 -m chat_serv serve --database ~/.semagentic-chat/chats.sqlite3 --port 8090 \
       --demo --cloudflared ~/cloudflared
   ```

   It prints the chat server token, the first time, and the chat server address, such
   as `https://random-words.trycloudflare.com/chat/api`. It also prints the
   demo page URL, such as `https://random-words.trycloudflare.com/chat/demo`.
   Open that URL in your browser to see the chat server address and the chat bubble.

3. **Copy both into the install:** the token as `CHAT_SERVER_TOKEN` with
   **Manage secrets**, and the address under **Workflow > Channels > Chat
   server > Chat server address**.

4. **Start the install's server**, and chat in the demo page's bubble.

The tunnel's address changes each time the chat server starts, so enter the new
one in the install after a restart; the token stays. While the tunnel runs,
anyone with its address can reach the demo page and chat with the workflow.

## Put the bubble on your pages

Add one line to each page, or to your site's page template:

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

| Attribute | Meaning | Default |
|---|---|---|
| `data-api` | the chat server's address on your site | required |
| `data-title` | the panel's title | `Chat with us` |
| `data-greeting` | a line shown at the top of the panel | none |
| `data-color` | the bubble's colour | System theme (`#2573c7` light, `#378add` dark) |
| `data-side` | `right` or `left` | `right` |
| `data-identity` | a signed note naming the signed-in shopper; see [Signed-in shoppers](#signed-in-shoppers) | none |

The bubble draws itself apart from your page, so your styles do not change
it and its styles do not change your page. It shows the workflow's replies
as text, with simple formatting, and their images: PNG, JPEG, WebP or GIF, up
to 10 MiB each. It never runs anything the workflow writes.

On larger screens, drag the grip in the panel's top corner to resize it,
or focus the grip and use the arrow keys. The **×** hides the panel without
ending the chat. **End chat** clears the panel and tells Semagentic to end the
conversation. The next message starts a fresh conversation without needing a
new invite. Update both the chat server and the Semagentic install to use
this feature.

**Invites.** When the install admits invited visitors only, give a visitor
an invite code from the editor. They type `/invite CODE` into the bubble. Or
send them a link to any page of your site with `?chat_invite=CODE` added, such
as `https://shop.example/?chat_invite=K7P2QX9M`. The bubble opens and sends
the code for them.

## Settings

`python3 -m chat_serv serve` takes:

| Option | Meaning | Default |
|---|---|---|
| `--database` | the SQLite file that holds the chats | required |
| `--host`, `--port` | where it listens | `127.0.0.1`, `8080` |
| `--prefix` | where it is on your site | `/chat` |
| `--max-wait` | longest a request for new messages is held open, 0 to 25 seconds | `25` |
| `--retention-days` | how many days chats are kept | `30` |
| `--messages-per-minute` | how many messages one visitor may send in a minute | `10` |
| `--trust-forwarded-for` | take each visitor's address from `X-Forwarded-For` | off |
| `--demo` | serve a page with the bubble at `PREFIX/demo`; without `--public-url`, also start a quick tunnel and use its address | off |
| `--public-url` | the site's HTTPS address, which the chat server address is made from | none |
| `--cloudflared` | the `cloudflared` program `--demo` runs | the one on `PATH` |

One address may open at most 30 new chats an hour.

**Holding requests open** makes replies appear sooner, and means fewer
requests. Each held request keeps a thread busy for up to 25 seconds. If your
server can't spare that, use `--max-wait 0`: everything still works, a second
or two slower.

## What you are responsible for

- **Keeping the chat server running**, and applying updates to this folder when
  Semagentic publishes them.
- **The chats.** They are your customers' messages, in your database. Decide
  who may read the file, and how long chats are kept.
- **The chat server token.** Anyone who has it can read every visitor's message,
  and post replies as your workflow. If it leaks, make a new one and enter it
  in the install.
- **The identity secret**, if you use one. Anyone who has it can sign in to
  the chat as any shopper. Keep it on your server, never in a page. If it
  leaks, make a new one.
- **HTTPS.** The token and the chats travel over it.
- **Telling visitors** they are talking to an automated assistant, where the
  law asks for it. `data-greeting` is one place to say so.

**Keep the database file.** Message ids carry on from it, and the install
reads each one once. A new file starts them again from 1, which the install
refuses, saying the ids went back. To clear chats, change `--retention-days`
rather than deleting the file. If the file is lost, make a new token and
store it in the install under a new name, as Semagentic's user guide
describes.

Do not add CORS headers for the chat server's paths. The bubble works only on your
own site, and that is what keeps another site from posting as your visitors.

## Signed-in shoppers

The chat server knows a visitor by a random cookie. If your site has accounts,
your site's server can tell the chat server which account is signed in. The
Semagentic install can then remember each shopper across chats, when its
operator turns memory on.

The chat server cannot read your site's login cookie, so your server signs a
short note instead, and the page hands it to the bubble.

1. **Make the secret** the notes are signed with:

   ```
   python3 -m chat_serv make-identity-secret --database /srv/chats.sqlite3
   ```

   It prints the secret. Give it to your site's server, as you would a
   password. Running the command again makes a new secret, and notes signed
   with the old one are refused. The chat server does not need a restart.

2. **Sign a note** for each page you render for a signed-in shopper, and put
   it on the bubble's script tag as `data-identity`. A page for a visitor who
   is not signed in has none.

   A note is `<payload>.<signature>`, both base64url. The payload is JSON:
   `{"sub": "<account id>", "email": "<address>", "exp": <unix seconds>}`.
   `sub` is the account's id on your site, at most 256 characters; use one
   that stays the same when the email address changes. `email` is at most
   254 characters and may be empty. `exp` is when the note expires; make it
   longer than a shopper keeps a page open. The signature is HMAC-SHA256 of
   the payload's base64url text, keyed with the secret. In Python:

   ```python
   import base64, hashlib, hmac, json, time

   def chat_identity(secret: str, account_id: str, email: str) -> str:
       def b64(data: bytes) -> str:
           return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
       payload = b64(json.dumps({"sub": account_id, "email": email,
                                 "exp": int(time.time()) + 4 * 3600}).encode("utf-8"))
       signature = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
       return payload + "." + b64(signature)
   ```

The bubble sends the note with every request, in a `Semagentic-Identity`
header, and the chat server checks it each time.

- A note with a wrong signature or a passed `exp` is refused, and so is any
  note while the chat server has no secret. The bubble asks the shopper to reload
  the page. A refused note is never taken for no note.
- A chat keeps the identity it started with. When another account signs in,
  the shopper signs out, or a visitor who was not signed in signs in, the chat
  ends, and the next message starts a new one.
- The relay receives each message with its chat's account id and email. The
  install keeps them to itself, and never shows them to the workflow's tasks.
