# Add a Semagentic chat bubble to your website

With **External** hosting, you run `chat_serv` behind your website's HTTPS
server. Visitors chat on your site. Semagentic connects to your site to
collect messages and post replies. You don't need to expose the editor or
open an inbound port on the machine running the workflow.

**What goes on your website?** Download **`semagentic-chat-server-<version>.zip`**
from the [Semagentic release](https://github.com/semagentic/semagentic/releases)
that runs your workflow. **The versions must match exactly**, including
the patch number and any prerelease or build suffix. Unpack the ZIP on the
server, outside your public web directory. It contains one `chat_serv/`
folder with the Python service, browser script, demo, example and
instructions. Your host needs Python 3.10 or later with SQLite. It can run
this service without installing Semagentic, Docker, pip packages or Cloudflare.

Only one line goes into your public page template. Add it before `</body>`
after [setting up the service](#set-it-up). The service delivers the script
at the URL below.

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
```

- **Setting up a site?** [Deploy the server](#set-it-up), then [customise the bubble](#put-the-bubble-on-your-pages).
- **Trying it first?** [Run a demo](#try-it-on-your-own-machine) with a temporary HTTPS address.
- **Designing your own interface?** Start with the [standalone HTML example](examples/custom-bubble.html) and the [visitor API](#build-your-own-bubble).
- **Using your site's login?** [Identify signed-in visitors](#signed-in-shoppers). Guests can chat without a login.
- **Already running the service?** See [upgrades](#upgrade-the-service), [settings](#settings), [token rotation](#what-you-are-responsible-for) and [troubleshooting](#troubleshooting).

For the Chat viewer hosted by Semagentic, see
[Built-in hosting](../docs/user/users.md#built-in-hosting). The external bubble
supports formatted text and static images. Interactive maps and Chat viewer
settings are available with built-in hosting.

## How it fits together

```text
Visitor's browser  ── sends messages, reads replies ──►  Your website
                                                       /chat/api
Semagentic relay   ── reads messages, sends replies ──►  chat_serv + SQLite
```

The website owner runs the chat service and embeds the bubble. The **admin**
(also called the **workflow author**) configures the workflow and connects
it to the service. If these are different people, share the **API address**
and **chat server token** privately with the admin. **Visitors** use the
bubble to chat with the running workflow.

| Value | Example | Where it goes |
|---|---|---|
| Website origin | `https://shop.example` | Server option `--public-url` |
| Browser API path | `/chat/api` | Bubble's `data-api` |
| Full API address | `https://shop.example/chat/api` | Editor's **Chat server address** |
| Chat server token | Generated once per database | **Manage secrets** under the name `CHAT_SERVER_TOKEN` |

**Keep the token out of the website's HTML and JavaScript.** The browser uses
a chat cookie. Only the relay needs the token.

## What you need

- A site served over HTTPS on port 443. Replace `shop.example` with your
  actual website hostname, including `www` if your pages use it.
- Python 3.10 or later, a persistent writable directory for SQLite, and
  permission to run a service and forward `/chat/` to it. The standalone
  server uses only the Python standard library.
- A Semagentic workflow with an interactive task and a configured model.

The page and API must have the [same origin](https://developer.mozilla.org/en-US/docs/Web/Security/Defenses/Same-origin_policy)
(scheme, hostname and port). A separate chat subdomain won't work with the
supplied bubble. Forward the path through the website's server. Keep CORS
disabled on the chat routes.

## Set it up

If you're building from a source checkout, run `python3 sh/build/chat_server.py`
at the repository root and use the ZIP in `dist/`. Otherwise, use the
[release download](https://github.com/semagentic/semagentic/releases).

### 1. Start the website's chat service

Upload the ZIP to the host. For a first install, extract it into `/srv`.
Use your downloaded filename in place of the example.

```bash
python3 -m zipfile -e semagentic-chat-server-0.1.0.zip /srv
```

This creates `/srv/chat_serv/`. Keep the extracted folder together. Create a
separate `/srv/chat-data/` directory that only the service account can read
and write. Keep both folders outside the public web root. Run the following
as that unprivileged account from the **parent** of `chat_serv/`.

```bash
cd /srv
python3 -m chat_serv serve --database /srv/chat-data/chats.sqlite3 \
    --public-url https://shop.example --trust-forwarded-for
```

The first start prints a **chat server token** and the **API address**.
Save the token privately. The server stores only its hash and won't show
it again. Keep the process running, then use your service manager to run
the same command on startup with the same working directory and database.

The service listens on `127.0.0.1:8080` over HTTP. The example assumes a
reverse proxy on the same machine that overwrites `X-Forwarded-For` as
shown below. Omit `--trust-forwarded-for` unless you control that header.

### 2. Forward the chat routes over HTTPS

For nginx, add this inside the existing HTTPS `server` block for your site.

```nginx
location ^~ /chat/ {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_read_timeout 40s;
    proxy_buffering off;
    client_max_body_size 16m;
}
```

Keep [`proxy_pass`](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_pass)
as shown, without a trailing slash, to preserve `/chat/`. The timeout allows
for 25-second polls. The [body limit](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size)
accommodates a 10 MiB image after base64 encoding. If you use another proxy,
preserve the same path, cookies, request headers and limits. Exclude the API
from shared caching and login-page redirects.

Check the configuration and reload nginx.

```bash
sudo nginx -t && sudo nginx -s reload
```

Open `https://shop.example/chat/semagentic-chat.js`. You should see
JavaScript. Then check that the visitor API returns JSON.

```bash
curl -fsS -H 'Semagentic-Chat-Server: 0.1.0' https://shop.example/chat/api/visitor/chat
```

A request without a chat cookie returns an empty `items` list and the
protocol version. This checks the website even before Semagentic connects.

### 3. Connect the workflow

1. In the Semagentic editor, stop the workflow server if it's running.
   Leave the website's Python service running.
2. In **Workflow > Settings**, set **Channel** to **Chat server** and click
   **Configure**. Under **Workflow > Channels > Chat server**, choose
   **External** for **Hosting**.
3. In **Manage secrets**, save the generated token as `CHAT_SERVER_TOKEN`.
   Put the name `CHAT_SERVER_TOKEN` in **Token name** and the full address
   `https://shop.example/chat/api` in **Chat server address**.
4. Review **Who can use this bot** and **Max concurrent chats**. New chat
   servers accept anyone by default. Choose **Invited visitors only** for a
   private test.
5. On the task that answers visitors, set **Agent > Interaction** to
   **Yes — agent chats with visitors** or [enable memory](../docs/user/users.md#turning-memory-on).
   Press **Start server** and wait for **Status** to show **Running**.

**Send your first test message after the channel is running.** On its first
connection the relay starts at the latest message ID and skips older messages.
On later restarts it resumes from the saved ID. Changing the API address or
token **name** resets that position.

## Put the bubble on your pages

Use the one-line embed above or this customised version. Include the script
once per page. It creates the button and panel inside a shadow root.

```html
<script src="/chat/semagentic-chat.js"
        data-api="/chat/api"
        data-title="Shop support"
        data-greeting="I'm an automated assistant. How can I help?"
        data-color="#17634f"
        data-side="right"
        defer></script>
```

| Attribute | What it controls | Default |
|---|---|---|
| `data-api` | Same-origin API path | Required |
| `data-title` | Panel heading | `Chat with us` |
| `data-greeting` | Opening text inside the panel | None |
| `data-color` | Accent colour, any valid CSS colour | System light or dark theme |
| `data-side` | Button position, `left` or `right` | `right` |
| `data-identity` | [Signed account information](#signed-in-shoppers) supplied by your backend | Anonymous |

Open a page, click the button and ask a question. With **Invited visitors only**,
click **Create invite** in the editor and send the displayed `/invite CODE`
command in the bubble first. The supplied bubble also accepts a private link
to the page with `?chat_invite=CODE`. It removes the parameter from the
address bar and submits the command. Give each visitor their own invite.

Check that the workflow answers. **×** hides the chat. **End chat** clears
the panel and ends the conversation. The next message in that browser starts
a fresh conversation with the same admission. On larger screens, resize the
panel by dragging its corner or focusing the grip and using the arrow keys.

## Build your own bubble

Copy [`examples/custom-bubble.html`](examples/custom-bubble.html) into your
website as a normal page, for example `https://shop.example/support.html`.
Open it after [connecting the workflow](#3-connect-the-workflow). The Python
service only serves its own routes, so your website serves the example.
The example uses plain HTML, CSS and JavaScript. Change `--accent` for the
button colour, the `<summary>` for its label, and `display()` for the message
layout. It works independently of `semagentic-chat.js`. Use one interface
per page. For invite-only access, type `/invite CODE` into the custom bubble.

Your frontend only needs the following paths under `/chat/api`. Keep requests
on the page's origin so the browser sends the `semagentic_chat` cookie.
Use `Semagentic-Chat-Server: 0.1.0` on JSON requests for this release and
`Content-Type: application/json` when sending JSON. Update the version header
in a custom bubble whenever you upgrade the service.

| Request | Behaviour |
|---|---|
| `GET /visitor/chat` | Load up to 50 recent items in order. A new visitor gets an empty list. |
| `POST /visitor/messages` | Send `{"text":"Hello"}` (up to 8,000 characters). The first message sets the cookie. The response acknowledges the message with an ID. |
| `GET /visitor/chat?after=ID&wait=25` | Read up to 100 items after the last displayed ID. Repeat after empty responses. |
| `GET /visitor/images/ID` | Load a reply image with an `<img>` using the chat cookie. |
| `POST /visitor/end` | End the conversation. Clear the display and resume after the returned ID if present. |

Treat IDs as strings. Advance the read position as you process items, including
your own messages. Each item has `from` (`visitor` or `agent`) and `text`,
or is an end marker with `type: "end"`. Clear the log on an end marker.
Render text as text nodes and use the local image endpoint for items with
`image`. The example uses plain text. The supplied bubble also formats Markdown.

The `/relay/` routes are for Semagentic. If you need to replace the Python
backend too, see the [full protocol](../docs/design/chat-server.md#the-protocol).

## Try it on your own machine

Install [cloudflared](https://github.com/cloudflare/cloudflared/releases)
for your OS and CPU. On Linux, run `uname -m`. Use
[AMD64](https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64)
for `x86_64` or [ARM64](https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64)
for `aarch64`. If you saved it as `~/cloudflared`, run `chmod +x ~/cloudflared`
and append `--cloudflared ~/cloudflared` to the command below. Otherwise the
server looks for `cloudflared` on your `PATH`.

Extract the same website ZIP into a local folder and open a terminal in
that folder, one level above `chat_serv/`. You can also use the repository
root. Start a temporary demo with the following command.

```bash
python3 -m chat_serv serve --database ~/.semagentic-chat/demo.sqlite3 --port 8090 --demo
```

Without `--public-url`, `--demo` starts a temporary
[Cloudflare Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).
Anyone with the address can open the demo page. Use test data and limit
admission if needed. Follow [Connect the workflow](#3-connect-the-workflow)
using the printed **API address** ending in `/chat/api`. Open the **demo page**
ending in `/chat/demo` in your browser. The demo already includes the bubble.

Press **Ctrl+C** to stop the demo and tunnel. Update the API address after
each restart. The token stays the same if you keep the database. If you
already have an HTTPS proxy, combine `--demo` with `--public-url` to serve
the demo there without starting a tunnel.

## Signed-in shoppers

The bubble works anonymously by default. To associate chats with your site's
accounts, have your backend sign a short-lived identity note for each signed-in
visitor. [Visitor memory](../docs/user/users.md#memory) is a separate setting.
Guests can still chat without memory. To restrict access to members, enforce
your site's login on visitor routes as well as the page, or use invitations.

**Generate a separate signing secret** on the chat server, using the same
database as `serve`.

```bash
cd /srv
python3 -m chat_serv make-identity-secret --database /srv/chat-data/chats.sqlite3
```

Store the printed value on your website's backend. Keep it separate from
`CHAT_SERVER_TOKEN`. Running this command again invalidates existing notes
immediately. Update your backend and have visitors reload their pages.

**Sign the current account on the server.** Take the stable account ID from
your authenticated session. This Python example creates a four-hour note.

```python
import base64
import hashlib
import hmac
import json
import time

def chat_identity(secret: str, account_id: str, email: str = "") -> str:
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    claims = {"sub": account_id, "email": email, "exp": int(time.time()) + 4 * 3600}
    payload = b64(json.dumps(claims, ensure_ascii=False).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256)
    return payload + "." + b64(signature.digest())
```

**Render only the note** into the page. Replace `{{ chat_note }}` in your
server-side template with the function's return value. Omit `data-identity`
for guests. In the custom example, put the attribute on `<details id="shop-chat">`.

```html
<script src="/chat/semagentic-chat.js" data-api="/chat/api"
        data-identity="{{ chat_note }}" defer></script>
```

- The note is signed and readable by the visitor. Use a nonempty `sub` of
  up to 256 characters. Include `email` as an empty string unless needed
  (maximum 254 characters). The whole note must fit in 2,048 characters.
- Keep personalised pages out of shared caches. Render a fresh page after
  sign-in, sign-out or account changes. The next visitor API request with
  a different account ends the old chat.
- Both examples send the note in `Semagentic-Identity` on JSON requests.
  A missing signing secret, invalid note or expired `exp` causes HTTP 403.
  Image requests use the chat cookie alone.

## Settings

Run `python3 -m chat_serv serve --help` from the parent of `chat_serv`.

| Option | Purpose | Default |
|---|---|---|
| `--database` | Persistent SQLite file | Required |
| `--host`, `--port` | HTTP listener behind the proxy | `127.0.0.1`, `8080` |
| `--prefix` | URL path for the service | `/chat` |
| `--public-url` | HTTPS origin used to print the API address | None |
| `--trust-forwarded-for` | Use the last address in the proxy's `X-Forwarded-For` header | Off |
| `--max-wait` | Maximum seconds per long poll, 0–25. Set to 0 to disable waiting. | `25` |
| `--retention-days` | Days to retain messages, at least 1 | `30` |
| `--messages-per-minute` | Visitor message limit per chat, at least 1 | `10` |
| `--demo` | Serve a sample page at `PREFIX/demo` | Off |
| `--cloudflared` | Executable for the demo tunnel | `cloudflared` on `PATH` |

If you set `--prefix /support`, also change the proxy path to `/support/`,
the script URL to `/support/semagentic-chat.js`, `data-api` to `/support/api`
and the editor address to `https://shop.example/support/api`.

## Upgrade the service

1. Download the website ZIP for the exact Semagentic version you plan to
   run and unpack it into an empty directory.
2. Stop the service and back up the entire database directory. If you kept
   data or local customisations inside the code folder, move them out first.
3. Replace only `/srv/chat_serv/` with the new `chat_serv/`. Keep the same
   database path, API address, token name and token. The script updates with
   the service. Leave the embed on your website in place.
4. Restart the service, run the [connection checks](#2-forward-the-chat-routes-over-https)
   and send a message after the workflow is running. Existing visitors can
   continue their chats and the relay resumes from its saved message ID.

## What you are responsible for

- Run the service continuously and update Semagentic, the server and the
  bubble together.
- Protect the database directory and backups. The database contains chat
  messages, images, a hash of the relay token and the identity signing
  secret if you created one. **End chat** clears the conversation from view.
  Stored messages age out according to `--retention-days`.
- Keep the same database across restarts and upgrades. Its message IDs let
  Semagentic resume reading. Replacing it can cause an **IDs went back** error.
- Tell visitors how you handle their messages and that replies are automated.
  Use `data-greeting` to put a short notice inside the bubble.

**To rotate a lost or exposed token**, run the following from the service host.

```bash
cd /srv
python3 -m chat_serv make-token --database /srv/chat-data/chats.sqlite3
```

The previous token stops working immediately. Replace the value of
`CHAT_SERVER_TOKEN` in **Manage secrets** and restart the workflow. Keep
the token name unchanged to preserve the relay's position.

## Troubleshooting

| Symptom | Check |
|---|---|
| No button | Open the script URL and check the browser console. Verify that `data-api` matches the page's origin, including `www`. |
| A 404 or HTML instead of JSON | Check the proxy path and prefix. The base `/chat/` is not a page. Test `/chat/api/visitor/chat` with the version header. |
| Channel stuck on **Connecting…** | Verify that Semagentic can reach the public HTTPS address on port 443. Use the API address ending in `/api`, without credentials, query or fragment. |
| HTTP 400 with `incompatible_version` | Compare the response's `version` with the caller's `Semagentic-Chat-Server` header. Install the matching release and reload any open chat pages. |
| HTTP 401 from the relay endpoints | Check the token value against the running database and make sure the proxy forwards `Authorization`. |
| Message appears but no reply | Wait for **Running**, then send a new message. Check admission and the workflow's interactive task. |
| **Sender is not allowed** | Send a valid `/invite CODE` from the same browser, then repeat the question. |
| Repeated requests to reload | Check the identity secret, note expiry and server clock. Render a fresh note for the current account. |
| Images fail or HTTP 413 | Allow 16 MiB through every proxy for image replies. Supported images are PNG, JPEG, WebP and GIF up to 10 MiB each. |
| HTTP 429 | Check the per-chat message limit and the limit of 30 new chats per IP address per hour. Verify that the proxy supplies the visitor's address. |
| **IDs went back** | Restore the original database. If starting over, generate a token in the new database, save it under a new name such as `CHAT_SERVER_TOKEN_NEW`, and update **Token name** with the workflow stopped. |
