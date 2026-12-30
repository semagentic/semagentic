# Add a Semagentic chat bubble to your website

With **External** hosting, you run `chat_serv` behind your website's HTTPS
server. Visitors chat on your site. Semagentic connects to your site to
collect messages and post replies. You don't need to expose the editor or
open an inbound port on the machine running the workflow.

**What goes on your website?** Download **`semagentic-chat-server-<version>.zip`**
from a [Semagentic release](https://github.com/semagentic/semagentic/releases)
with **the same major version** as the workflow server. The version check
ignores minor and patch numbers and prerelease or build suffixes. During
0.x development, check the release notes for breaking changes.

Unpack the ZIP on the server, outside your public web directory. It contains one `chat_serv/`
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

This creates `/srv/chat_serv/`. Use a dedicated service account, called
`semagentic-chat` in this example. Give it read access to the code and
create a separate `/srv/chat-data/` directory that only this account can
read and write. Keep both directories outside the public web root.

Run the following as the service account from the **parent** of `chat_serv/`.
Replace `https://shop.example` with your website's origin.

```bash
cd /srv
python3 -m chat_serv serve --database /srv/chat-data/chats.sqlite3 --port 8080 \
    --public-url https://shop.example --trust-forwarded-for
```

On the first start, the service creates the database and prints a
**chat server token** and the **API address**. Save both for the workflow
admin. The service stores only a hash of the token and won't show it
again. If you lose it, [generate a replacement](#what-you-are-responsible-for).

The service listens on `127.0.0.1:8080` over HTTP. The example assumes a
reverse proxy on the same machine that overwrites `X-Forwarded-For` as
shown in step 2. Omit `--trust-forwarded-for` unless you control that header.

#### Run the service with systemd

To keep the service running after you log out or restart the host,
press **Ctrl+C** to stop the manual run. On Linux with systemd, save
the following unit as `/etc/systemd/system/semagentic-chat.service`.
Use the same account, Python executable, working directory, database
and website origin as in the manual run.

```ini
[Unit]
Description=Semagentic chat server
After=network.target

[Service]
User=semagentic-chat
WorkingDirectory=/srv
ExecStart=/usr/bin/python3 -m chat_serv serve --database /srv/chat-data/chats.sqlite3 --port 8080 --public-url https://shop.example --trust-forwarded-for
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Enable the service at boot and start it now.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now semagentic-chat
sudo systemctl status semagentic-chat
```

If you use another service manager, configure it to run the same command
at startup. Leave the service running for the following checks.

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

| Directive | Why it matters |
|---|---|
| [`proxy_pass`](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_pass) | Leave off the trailing slash to preserve the `/chat/` path. |
| `proxy_set_header` | Pass the visitor's address so the service can apply its limit of 30 new chats per IP address per hour. |
| `proxy_read_timeout` | Allow more than 25 seconds for a long poll to complete. |
| `proxy_buffering off` | Forward replies as they arrive. |
| [`client_max_body_size`](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size) | Allow 16 MiB for requests carrying a 10 MiB image after base64 encoding. |

If you use another proxy, preserve the same path, cookies, request headers
and limits. Exclude the API from shared caching and login-page redirects.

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

Privately share the token and full API address from step 1 with the
workflow admin. Use a public HTTPS address on port 443, such as
`https://shop.example/chat/api`, without credentials, a query or a fragment.
Keep the service running.

The workflow admin [connects Semagentic to the website](../docs/user/users.md#connect-semagentic-to-the-website)
using **External** hosting. The admin saves the token in **Manage secrets**
as `CHAT_SERVER_TOKEN` and enters the API address in **Chat server address**.
Wait for the workflow's status to show **Running** before sending your
first test message. Semagentic skips messages sent before it first connects.

## Put the bubble on your pages

Use the one-line embed above or this customised version. Include the script
once per page, just before `</body>`. By default a round button appears in
the bottom-right corner. The script creates the button and panel inside a
shadow root.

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

The bubble displays simple Markdown and static images, including maps.
Semagentic splits long replies into messages of up to 16,000 characters.

## Build your own bubble

Copy [`examples/custom-bubble.html`](examples/custom-bubble.html) from the
website ZIP into your site as a normal page, for example
`https://shop.example/support.html`. The build fills in the version header.
Open it after [connecting the workflow](#3-connect-the-workflow). The Python
service only serves its own routes, so your website serves the example.
The example uses plain HTML, CSS and JavaScript. Change `--accent` for the
button colour, the `<summary>` for its label, and `display()` for the message
layout. It works independently of `semagentic-chat.js`. Use one interface
per page. For invite-only access, type `/invite CODE` into the custom bubble.

Your frontend only needs the following paths under `/chat/api`. Keep requests
on the page's origin so the browser sends the `semagentic_chat` cookie.
Use `Semagentic-Chat-Server: 0.1.0` on JSON requests for this release and
`Content-Type: application/json` when sending JSON. A custom bubble sends
the full protocol version it implements. The server checks only the major
number, so a minor upgrade alone requires no header change.

| Request | Behaviour |
|---|---|
| `GET /visitor/chat` | Load up to 50 recent items in order. A new visitor gets an empty list. |
| `POST /visitor/memory` | For a signed-in visitor, submit `{"token":"…","allowed":true}` or use `false` to continue without memory. |
| `POST /visitor/messages` | Send `{"text":"Hello"}` (up to 8,000 characters). The first message sets the cookie. The response acknowledges the message with an ID. |
| `GET /visitor/chat?after=ID&wait=25` | Read up to 100 items after the last displayed ID. Repeat after empty responses. |
| `GET /visitor/images/ID` | Load a reply image with an `<img>` using the chat cookie. |
| `POST /visitor/end` | End the conversation. Clear the display and resume after the returned ID if present. |

The custom example is anonymous. A signed-in frontend must also handle
the optional `memory` object in chat responses. When `allowed` is null,
show `message` as plain text and get an explicit choice before sending a
message. Send the account's identity note and the returned `token` when
saving the choice. Let visitors change it in Chat settings. See
[Memory consent](../docs/dev/api.md#memory-consent) for the complete contract.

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

The bubble works anonymously by default. The chat service can't read your
website's login cookie. Have your backend sign a short-lived identity note
for each signed-in visitor. The workflow admin can then
[enable visitor memory](../docs/user/users.md#turning-memory-on).
Guests can still chat without memory. To restrict access to members, enforce
your site's login on visitor routes as well as the page, or use invitations.

When memory is enabled, the bubble asks signed-in shoppers whether the
assistant may remember their preferences across chats. They choose
**Yes, continue** or **No** before their first message. The **Chat settings**
link opens settings without answering the question. Both choices are stored
in the chat database for the verified account. Updating the consent
message in the workflow editor asks returning shoppers again.

Deploy the service and its matching browser script together. Forward
`POST /chat/api/visitor/memory` and authenticated
`POST /chat/api/relay/memory` alongside the other chat routes. Keep the
SQLite database across upgrades so returning shoppers keep their choices.

**Generate a separate signing secret** on the chat server, using the same
database as `serve`.

```bash
cd /srv
python3 -m chat_serv make-identity-secret --database /srv/chat-data/chats.sqlite3
```

Store the printed value on your website's backend. Keep it separate from
`CHAT_SERVER_TOKEN`. Running this command again invalidates existing notes
immediately. Update your backend and have visitors reload their pages.
The chat service can keep running.

**Sign the current account on the server.** Take the account ID from your
authenticated session. The note has the form `<payload>.<signature>`.
Encode the JSON payload as UTF-8, then as unpadded base64url. Sign that
encoded text with HMAC-SHA256 using the signing secret as UTF-8. Encode
the signature as unpadded base64url. The entire note must fit in 2,048
characters and is readable by the visitor.

| Field | Value |
|---|---|
| `sub` | A nonempty account ID of up to 256 characters. Use an ID that stays the same if the visitor changes their email address. |
| `email` | The email address, up to 254 characters. Use an empty string if you don't need it. |
| `exp` | The expiry time in Unix seconds. The visitor must reload the page to get a new note after it expires. |

This Python example creates a four-hour note.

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

- Keep personalised pages out of shared caches. Render a fresh page after
  sign-in, sign-out or account changes. The next visitor API request with
  a different account ends the old chat.
- Both examples send the note in `Semagentic-Identity` on JSON requests.
  A missing signing secret, invalid note or expired `exp` causes HTTP 403.
  The bubble asks the visitor to reload the page. Image requests use the
  chat cookie alone.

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

1. Download a website ZIP with the same major version as Semagentic
   and unpack it into an empty directory.
2. Stop the service and back up the entire database directory. If you kept
   data or local customisations inside the code folder, move them out first.
3. Replace only `/srv/chat_serv/` with the new `chat_serv/`. Keep the same
   database path, API address, token name and token. The script updates with
   the service. Leave the embed on your website in place.
4. Restart the service, run the [connection checks](#2-forward-the-chat-routes-over-https)
   and send a message after the workflow is running. Existing visitors can
   continue their chats and the relay resumes from its saved message ID.

## What you are responsible for

- Run the service continuously. Coordinate major upgrades across Semagentic,
  the service and any custom bubble. Starting with v1.0.0, you can upgrade
  them independently within the same major version.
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
| HTTP 400 with `incompatible_version` | Compare the major number in the response's `version` with the one in the caller's `Semagentic-Chat-Server` header. Use the same major version on both sides and reload open chat pages. |
| HTTP 401 from the relay endpoints | Check the token value against the running database and make sure the proxy forwards `Authorization`. |
| Message appears but no reply | Wait for **Running**, then send a new message. Check admission and the workflow's interactive task. |
| **Sender is not allowed** | Send a valid `/invite CODE` from the same browser, then repeat the question. |
| Repeated requests to reload | Check the identity secret, note expiry and server clock. Render a fresh note for the current account. |
| Images fail or HTTP 413 | Allow 16 MiB through every proxy for image replies. Supported images are PNG, JPEG, WebP and GIF up to 10 MiB each. |
| HTTP 429 | Check the per-chat message limit and the limit of 30 new chats per IP address per hour. Verify that the proxy supplies the visitor's address. |
| **IDs went back** | Restore the original database. If starting over, generate a token in the new database, save it under a new name such as `CHAT_SERVER_TOKEN_NEW`, and update **Token name** with the workflow stopped. |
