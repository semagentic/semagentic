"""Check the rendered static site, including cross-chapter links."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit


class References(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.anchors = set()
        self.urls = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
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
