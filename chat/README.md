# Chat service

A ready-made chat service for Semagentic's chat server channel. It puts a chat
bubble on your website that your visitors can type into. A Semagentic
workflow answers them.

This is for whoever runs the website. It is not part of the Semagentic
install, and it is not installed with it. You run it on your website's
server, and the Semagentic install connects to it.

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
│ chat bubble  │ ◄── asks   │  chat service    │  replies ──► │ relay │ ──► workflow
└──────────────┘            │  chats.sqlite3   │              └───────┘
                            └──────────────────┘
```

- A visitor types into the bubble. The bubble sends the message to the chat
  service, which saves it.
- The Semagentic relay asks the chat service for new messages every few
  seconds, and sends the workflow's replies back to it.
- The bubble asks the chat service for replies, and shows them.

Nothing connects to the Semagentic install. It asks the chat service, so it
can run anywhere, even on a laptop behind a home router.

Everything is kept in one SQLite file. Each visitor gets a chat of their own,
told apart by a random chat id. The design, and the protocol for anyone who
wants to write their own service, is in Semagentic's
[docs/design/chat-server.md](../docs/design/chat-server.md).

## What you need

- Python 3.10 or later on your website's server. The service uses only
  Python's standard library.
- A web server in front of it that answers on HTTPS, on port 443, such as
  nginx, Apache or Caddy. The Semagentic install connects only to HTTPS on
  port 443, through its egress proxy, as it connects to Discord or Slack.
- Your website and the chat service on the same site, such as
  `https://shop.example/` and `https://shop.example/chat/`. The bubble
  talks only to its own site.

## Set it up

1. **Copy this folder** to your server, for example to `/srv/chat`.

2. **Start the service.**

   ```
   cd /srv
   python3 -m chat serve --database /srv/chats.sqlite3 --port 8080 \
       --public-url https://shop.example
   ```

   The first time, it makes the **service token** and prints it. The relay
   shows the token to prove it is your install. It is printed only that once,
   because the service keeps only a hash of it. `python3 -m chat make-token
   --database /srv/chats.sqlite3` makes a new one, and the old one stops
   working.

   It listens on `127.0.0.1:8080`, on plain HTTP. `--public-url` is your
   site's HTTPS address, the one the install reaches the service at. The
   service cannot find it out, because it listens behind the web server, so
   it is told. It prints the service address made from it:
   `https://shop.example/chat/api`. Keep the service running with your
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

   Then start the service with `--trust-forwarded-for`, so it sees each
   visitor's own address rather than the web server's.

   `client_max_body_size 16m` lets an image reply through: an image of up to
   10 MiB arrives as about 14 MiB of text. Without it, nginx refuses anything
   over 1 MiB, and the workflow's images never reach the chat.

4. **Tell the Semagentic install** where the service is. In the editor, open
   **Workflow > Channels > Chat server**:
   - store the token from step 2 as `CHAT_SERVER_TOKEN` with **Manage secrets**;
   - enter the service address, such as `https://shop.example/chat/api`;
   - choose **Chat server** as the workflow's channel, and start the server.

   The channel's status says **Running** once the relay has reached the
   service.

## Try it on your own machine

The install reaches the service only at a public HTTPS address, as it reaches
Discord or Slack, never at `localhost`. `--demo` gives a service on your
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

2. **Start the service with the demo.**

   ```
   python3 -m chat serve --database ~/.semagentic-chat/chats.sqlite3 --port 8090 \
       --demo --cloudflared ~/cloudflared
   ```

   It prints the service token, the first time, and the service address, such
   as `https://random-words.trycloudflare.com/chat/api`. It also prints the
   demo page URL, such as `https://random-words.trycloudflare.com/chat/demo`.
   Open that URL in your browser to see the service address and the chat bubble.

3. **Copy both into the install:** the token as `CHAT_SERVER_TOKEN` with
   **Manage secrets**, and the address under **Workflow > Channels > Chat
   server > Service address**.

4. **Start the install's server**, and chat in the demo page's bubble.

The tunnel's address changes each time the service starts, so enter the new
one in the install after a restart; the token stays. While the tunnel runs,
anyone with its address can reach the demo page and chat with the workflow.

## Put the bubble on your pages

Add one line to each page, or to your site's page template:

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

| Attribute | Meaning | Default |
|---|---|---|
| `data-api` | the chat service's address on your site | required |
| `data-title` | the panel's title | `Chat with us` |
| `data-greeting` | a line shown at the top of the panel | none |
| `data-color` | the bubble's colour | `#2f6fed` |
| `data-side` | `right` or `left` | `right` |

The bubble draws itself apart from your page, so your styles do not change
it and its styles do not change your page. It shows the workflow's replies
as text, with simple formatting, and their images: PNG, JPEG, WebP or GIF, up
to 10 MiB each. It never runs anything the workflow writes.

On larger screens, drag the grip in the panel's top corner to resize it,
or focus the grip and use the arrow keys. The **×** hides the panel without
ending the chat. **End chat** clears the panel and tells Semagentic to end the
conversation. The next message starts a fresh conversation without needing a
new invite. Update both the chat service and the Semagentic install to use
this feature.

**Invites.** When the install admits invited visitors only, give a visitor
an invite code from the editor. They type `/invite CODE` into the bubble. Or
send them a link to any page of your site with `?chat_invite=CODE` added, such
as `https://shop.example/?chat_invite=K7P2QX9M`. The bubble opens and sends
the code for them.

## Settings

`python3 -m chat serve` takes:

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
| `--public-url` | the site's HTTPS address, which the service address is made from | none |
| `--cloudflared` | the `cloudflared` program `--demo` runs | the one on `PATH` |

One address may open at most 30 new chats an hour.

**Holding requests open** makes replies appear sooner, and means fewer
requests. Each held request keeps a thread busy for up to 25 seconds. If your
server can't spare that, use `--max-wait 0`: everything still works, a second
or two slower.

## What you are responsible for

- **Keeping the service running**, and applying updates to this folder when
  Semagentic publishes them.
- **The chats.** They are your customers' messages, in your database. Decide
  who may read the file, and how long chats are kept.
- **The service token.** Anyone who has it can read every visitor's message,
  and post replies as your workflow. If it leaks, make a new one and enter it
  in the install.
- **HTTPS.** The token and the chats travel over it.
- **Telling visitors** they are talking to an automated assistant, where the
  law asks for it. `data-greeting` is one place to say so.

**Keep the database file.** Message ids carry on from it, and the install
reads each one once. A new file starts them again from 1, which the install
refuses, saying the ids went back. To clear chats, change `--retention-days`
rather than deleting the file. If the file is lost, make a new token and
store it in the install under a new name, as Semagentic's user guide
describes.

Do not add CORS headers for the service's paths. The bubble works only on your
own site, and that is what keeps another site from posting as your visitors.

## Signed-in shoppers

The service knows a visitor by a random cookie. If your site has accounts,
you can use the account instead, so a shopper keeps one chat on every device
and the workflow knows who they are. Change `ChatService._visitor_chat` in
`app.py` to return a chat id made from the account, such as `account:1234`,
and pass the shopper's name to `Store.add_message`. A chat id is 1 to 128
letters, digits, `_`, `:` or `-`.
