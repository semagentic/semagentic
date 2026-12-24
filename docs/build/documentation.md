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

The builder splits the user guide at `##` headings and rewrites links
between chapters. Renaming a chapter can change its public URL. Check
incoming links and the homepage when changing headings.

Keep each playbook in `playbook/<name>/` with `<name>.yaml`, a `README.md`
walkthrough and any drawings specific to the workflow. Link to shared guide
images with relative paths. To publish a playbook, link its walkthrough
from the catalog, add its folder name and URL slug to `PLAYBOOKS` in
[build.py](../site/build.py) and list its drawings in `PLAYBOOK_IMAGES`.
Link the YAML from the walkthrough. The download URL is `/examples/<name>.yaml`.
The [Discord Trip Planner](../../playbook/trip_planner/README.md) stays in
the repository. The catalog features the version with visitor memory.

The [architecture document](../design/semagentic-architecture.md) and its
diagrams stay in the repository, along with the
[Chat server chapter](../user/users.md#chat-server),
[website setup](../../chat_serv/README.md) and
[hosting and protocol reference](../design/chat-server.md).
The public guide keeps the text of links to the Chat server documentation.

Only referenced guide images, the playbook illustrations and example files listed in
[build.py](../site/build.py), fonts and site assets accompany the guides.
Review examples and screenshots for private data before merging. The
standalone Chat server ZIP stays on GitHub Releases and follows the
repository's access rules. See [the release guide](release.md).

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

1. Merge the [Documentation workflow](../../.github/workflows/docs.yml)
   into `main`. Without the Cloudflare secrets the first push only
   builds and checks the site.
2. Follow [Cloudflare's Pages setup for CI](https://developers.cloudflare.com/pages/how-to/use-direct-upload-with-continuous-integration/)
   to get the account ID and create an API token with
   **Account → Cloudflare Pages → Edit** for the deploying account.
3. On GitHub, open **Settings → Secrets and variables → Actions**.
   Add the repository secrets `CLOUDFLARE_ACCOUNT_ID` and
   `CLOUDFLARE_API_TOKEN`. Keep the token out of source files and logs.
4. Choose **Actions → Documentation → Run workflow** on `main`.
   Select **Create the Cloudflare Pages project** on the first run only.
   This creates `semagentic-docs` with production branch `main` and
   publishes the site. If the project already exists, leave the box clear.
5. In Cloudflare, open **Workers & Pages → semagentic-docs → Custom
   domains**. [Add the subdomain](https://developers.cloudflare.com/pages/configuration/custom-domains/#add-a-custom-subdomain)
   `docs.semagentic.dev` **before** creating the DNS record. Copy the
   project's production hostname ending in `.pages.dev` from Cloudflare.
6. Keep the existing Porkbun nameservers. In
   [Porkbun's DNS settings](https://kb.porkbun.com/article/231-how-to-add-dns-records-on-porkbun)
   for `semagentic.dev`, add a **CNAME** with host `docs` and the
   production hostname as its answer. Omit `https://` and any path.
   Use the actual hostname Cloudflare supplied, which may include a suffix.
7. Once the custom domain is active, open [the site](https://docs.semagentic.dev/)
   in a signed-out browser. Try search, an example download and a chapter link.

## Publish updates

Pull requests run the tests and build without deployment credentials.
Changes to the published sources on `main` rebuild and deploy automatically.
Only `build/docs/` is uploaded. To roll back a documentation change,
revert it on `main`. A manual deployment requires both secrets.
The canonical URL is in [zensical.toml](../site/zensical.toml).
