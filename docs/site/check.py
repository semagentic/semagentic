"""Check the rendered static site, including cross-chapter links."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit


class References(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.anchors = set()
        self.urls = []
        self.canonical = None
        self.meta = {}
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "link" and ("rel", "canonical") in attrs:
            self.canonical = dict(attrs).get("href")
        elif tag == "meta":
            fields = dict(attrs)
            self.meta[fields.get("property") or fields.get("name")] = fields.get("content", "")
        for key, value in attrs:
            if key == "id" or (key == "name" and tag == "a"):
                self.anchors.add(value)
            elif key in ("src", "href") and value:
                self.urls.append(value)


def check_site(site):
    pages = {
        path.relative_to(site): References(path.read_text(encoding="utf-8")) for path in site.rglob("*.html")
    }
    errors = set()
    for page, refs in pages.items():
        if refs.canonical:
            host = urlsplit(refs.canonical).netloc
            for key in ("og:image", "twitter:image"):
                link = refs.meta.get(key, "")
                url = urlsplit(link)
                image = site / unquote(url.path).lstrip("/")
                if url.scheme != "https" or url.netloc != host or not image.is_file():
                    errors.add(f"{page} -> {key} {link!r}")
        for link in refs.urls:
            url = urlsplit(urljoin("/" + page.as_posix(), link))
            if url.scheme or url.netloc:
                continue
            path = Path(unquote(url.path).lstrip("/"))
            if (site / path).is_dir():
                path /= "index.html"
            if not (site / path).is_file() or (
                url.fragment and path in pages and unquote(url.fragment) not in pages[path].anchors
            ):
                errors.add(f"{page} -> {link}")
    if errors:
        raise ValueError("Broken documentation links:\n" + "\n".join(sorted(errors)))
    print(f"Checked links across {len(pages)} HTML pages.")
