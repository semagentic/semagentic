# Build and publish Semagentic docs

The site at [docs.semagentic.dev](https://docs.semagentic.dev/) uses
[Zensical](https://zensical.org/) and
[Cloudflare Pages Direct Upload](https://developers.cloudflare.com/pages/get-started/direct-upload/).
The repository can stay private. Readers can browse and search the site
without a GitHub account.

## Edit the documentation

Edit the Markdown directly. Each build takes its content from these files.

| Public section | Source |
| --- | --- |
| [Quick start](https://docs.semagentic.dev/quickstart/) | [Quick start](../user/quickstart.md) |
| [User guide](https://docs.semagentic.dev/guide/) | [User guide](../user/users.md) |
| [Playbooks](https://docs.semagentic.dev/playbooks/) | [Catalog](../../playbook/README.md) and the walkthrough in each public playbook folder |
| [Architecture](https://docs.semagentic.dev/architecture/) | [Architecture](../design/semagentic-architecture.md) and its four [SVG figures](../design/diagrams/) |

The builder splits the user guide and architecture at `##` headings.
The sidebar lists the chapters, so the user guide needs no manual table
of contents. The architecture file keeps its contents for the repository
and PDF. The site skips that list and links numbered section references
to the corresponding chapters. Renaming a chapter can change its public
URL. Check incoming links and the homepage when changing headings.

Keep each playbook in `playbook/<name>/` with `<name>.yaml`, a `README.md`
walkthrough and any drawings specific to the workflow. Link to shared guide
images with relative paths. To publish a playbook, link its walkthrough
from the catalog, add its folder name and URL slug to `PLAYBOOKS` in
[build.py](../site/build.py) and list its drawings in `PLAYBOOK_IMAGES`.
Link the YAML from the walkthrough. The download URL is `/examples/<name>.yaml`.
The [Discord Trip Planner](../../playbook/trip_planner/README.md) stays in
the repository. The catalog features the version with visitor memory.

The site publishes only the listed guides. The build, release and internal
design guides stay in the repository. Only referenced user guide images,
approved architecture figures, playbook illustrations, examples, fonts
and site assets accompany the guides. List new figures in `FIGURES` in
[build.py](../site/build.py). Review examples and screenshots for private
data before merging.

The [Chat server chapter](../user/users.md#chat-server) is part of the
public user guide. The [hosting and protocol reference](../design/chat-server.md)
and the [standalone chat server README](../../chat_serv/README.md) stay
in the repository. The public architecture links to the user guide for
built-in hosting. The site renders links to the README as plain text and
excludes the archive, example HTML, browser scripts and server code.
See [the release guide](release.md).

## Update the social preview

All pages share [one preview image](../site/social.png). Each link keeps
its own page title and URL. To change the image, edit
[the layout](../site/social.html) and capture it from the repository root
with Playwright and Chromium. Only the PNG goes on the site.

```bash
playwright screenshot --viewport-size 1200,630 docs/site/social.html docs/site/social.png
```

## Preview locally

From the repository root, use [uv](https://docs.astral.sh/uv/) to run the
builder in its own Python environment.

```bash
uv run docs/site/build.py
python3 -m http.server 8754 --bind 127.0.0.1 --directory build/docs
```

Open [the preview](http://127.0.0.1:8754/). Rebuild after editing Markdown
and refresh the browser. Stop the server with Ctrl-C. The build checks
the generated links, anchors and images before replacing `build/docs/`.

To run the builder tests and preview the site in Cloudflare's local runtime,
use Python 3.12 and Node.js 22 or later.

```bash
uv run --no-project --python 3.12 --with pytest python -m pytest -q docs/site/test_site.py
npx --yes wrangler@4.177.0 pages dev build/docs --ip 127.0.0.1 --port 8755
```

## Publish for the first time

The [Documentation workflow](../../.github/workflows/docs.yml) on `main`
builds the site and uploads it to Cloudflare Pages. It needs two GitHub
Actions repository secrets. Keep DNS at Porkbun throughout setup.

If [the Pages site](https://semagentic-docs.pages.dev/) already loads,
skip to [Connect the custom domain](#5-connect-the-custom-domain).
To change credentials, see [Replace an API token](#replace-an-api-token).

### 1. Copy the Cloudflare account ID

1. Sign in to the [Cloudflare dashboard](https://dash.cloudflare.com/)
   and select the account that will host the docs.
2. Click **Search** or press **Ctrl+K** (**Command+K** on a Mac).
3. Type `Copy account ID` and select that result. The ID is now on your
   clipboard.

You can also open [Workers & Pages](https://dash.cloudflare.com/?to=/:account/workers-and-pages)
and click the copy icon beside **Account ID** under **Account Details**.
These [account ID lookup methods](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/)
work without adding `semagentic.dev` to Cloudflare.

### 2. Save the account ID in GitHub

1. Open [Actions secrets for semagentic/semagentic](https://github.com/semagentic/semagentic/settings/secrets/actions).
   You can also reach this page from the repository under
   **Settings → Secrets and variables → Actions**.
2. On the **Secrets** tab, click **New repository secret**.
3. Enter `CLOUDFLARE_ACCOUNT_ID` in **Name**. Paste the account ID into
   **Secret** and click **Add secret**.
4. Leave this tab open to save the token in step 4.

### 3. Create a Cloudflare account API token

1. In the same Cloudflare account, open [Account API tokens](https://dash.cloudflare.com/?to=/:account/settings/api-tokens).
   To get there from the dashboard, click **Manage account → Settings**.
   Under **Account settings**, open **Access management → Account API tokens**.
2. Click **Create token** and name it `semagentic-docs-deploy`.
3. Under **Permission policies**, click **Start from scratch**. If asked
   for a policy type, choose **Start with an Account policy**.
4. Choose **Entire Account** as the scope. Search for `Pages` and give
   **Cloudflare Pages** the **Edit** access level. Leave every other
   permission unselected. **Account Custom Pages** is a different service.
5. Leave **Client IP address filtering** empty for GitHub-hosted runners.
   Choose a token expiration and schedule a reminder to replace it before
   it expires.
6. Click **Review token** (or **Continue to summary**). Check that the
   summary lists only **Cloudflare Pages → Edit** for the correct account.
7. Click **Create token**. Copy the token immediately. Cloudflare shows
   it only once. Paste it directly into GitHub in the next step. Keep it
   out of chat, screenshots, source files and logs.

If **Create token** is missing, ask a Cloudflare Super Administrator
or a member with API Token Provisioning access to [create the token](https://developers.cloudflare.com/fundamentals/api/get-started/account-owned-tokens/).
The [Pages Edit permission](https://developers.cloudflare.com/fundamentals/api/reference/permissions/#account-permissions)
allows changes to all Pages projects in that account. This deployment
needs no DNS or Workers permissions.

### 4. Save the token and run the deployment

1. Return to [GitHub Actions secrets](https://github.com/semagentic/semagentic/settings/secrets/actions).
   Click **New repository secret**.
2. Enter `CLOUDFLARE_API_TOKEN` in **Name**, paste the token into **Secret**
   and click **Add secret**. Confirm both `CLOUDFLARE_ACCOUNT_ID` and
   `CLOUDFLARE_API_TOKEN` appear under **Repository secrets**.
3. Open [Actions → Documentation](https://github.com/semagentic/semagentic/actions/workflows/docs.yml).
   Click **Run workflow** and choose the `main` branch.
4. Check **Create the Cloudflare Pages project before the first deployment**
   only if `semagentic-docs` does not exist in **Workers & Pages**.
   Leave it unchecked for an existing project, including retries after
   project creation succeeded.
5. Click **Run workflow**. Open the run, select the **docs** job and
   check that **Deploy to Cloudflare Pages** succeeded.
6. Open [semagentic-docs.pages.dev](https://semagentic-docs.pages.dev/)
   in a signed-out browser. Check that the home page and Quick start load.

### 5. Connect the custom domain

**Add the domain to the Pages project before creating the CNAME.**
Cloudflare needs to [associate the hostname with the project](https://developers.cloudflare.com/pages/configuration/custom-domains/#add-a-custom-domain)
to serve requests for it.

1. In [Workers & Pages](https://dash.cloudflare.com/?to=/:account/workers-and-pages),
   select **semagentic-docs → Custom domains → Set up a custom domain**.
2. Enter `docs.semagentic.dev` and click **Continue**. Keep the existing
   Porkbun nameservers.
3. In Porkbun, open **Domain Management**. Under `semagentic.dev`, click
   **DNS → Add Record**. Enter the following [DNS record](https://kb.porkbun.com/article/231-how-to-add-dns-records-on-porkbun).

| Field | Value |
| --- | --- |
| Type | `CNAME` |
| Host | `docs` |
| Answer / Value | `semagentic-docs.pages.dev` |
| TTL | Leave the default |

Use the production hostname exactly as shown. Omit `https://`, any path
and the deployment-specific prefix that appears in some workflow links.
Save the record, then return to **Custom domains** in Cloudflare.
Once the domain is active, open [docs.semagentic.dev](https://docs.semagentic.dev/)
in a signed-out browser. Try search, a playbook download and a chapter link.

## Replace an API token

If a token is exposed, [invalidate it immediately](https://developers.cloudflare.com/fundamentals/account/account-security/secure-a-compromised-account/).

1. Open [Account API tokens](https://dash.cloudflare.com/?to=/:account/settings/api-tokens).
   Next to `semagentic-docs-deploy`, choose **… → Roll** and confirm.
   This invalidates the old value and preserves the permissions. If **Roll**
   is unavailable, revoke the token and [create a replacement](#3-create-a-cloudflare-account-api-token).
2. Copy the new token. In [GitHub Actions secrets](https://github.com/semagentic/semagentic/settings/secrets/actions),
   edit `CLOUDFLARE_API_TOKEN`, paste the replacement and click **Update secret**.
   Keep `CLOUDFLARE_ACCOUNT_ID` unchanged for the same account.
3. The published site stays online. To verify the new token, run
   **Documentation** on `main` with the project creation box unchecked.

## Publish updates

Pull requests run the tests and build without deployment credentials.
Changes to the published sources on `main` rebuild and deploy automatically.
Only `build/docs/` is uploaded. To roll back a documentation change,
revert it on `main`. A manual deployment requires both secrets.
The canonical URL is in [zensical.toml](../site/zensical.toml).
