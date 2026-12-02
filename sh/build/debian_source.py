"""Gathers the Debian source that a release publishes beside its images.

Usage: debian_source.py PACKAGES OUT STATUS...

PACKAGES is debian-packages.txt. Each STATUS is the dpkg database,
/var/lib/dpkg/status, of one image on one platform. The script stops if the
images hold a binary package that PACKAGES does not list. Otherwise, for each
installed package that PACKAGES marks "ship", it downloads from
snapshot.debian.org the version of the source package that the binary was
built from. snapshot.debian.org keeps every version Debian has published, while
the Debian mirrors drop a version once a newer one replaces it.

OUT becomes the build context of the source image. It holds one directory per
source package version, and a Dockerfile that copies each directory in its own
layer. A registry stores a layer once by its digest, so a version that a later
release still ships adds nothing to the registry.
"""

import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SNAPSHOT = "https://snapshot.debian.org"


def read_packages(path):
    """Map each binary package that PACKAGES lists to whether its source ships."""
    packages = {}
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        fields = line.split("#", 1)[0].split()
        if not fields:
            continue
        if fields[1:] not in ([], ["ship"]) or fields[0] in packages:
            raise SystemExit(f"{path}:{number}: give a package name once, optionally followed by ship.")
        packages[fields[0]] = fields[1:] == ["ship"]
    return packages


def installed_packages(path):
    """Return each installed package in a dpkg status file, with the source name and version it was built from."""
    installed = set()
    for stanza in Path(path).read_text(encoding="utf-8").split("\n\n"):
        fields = dict(re.findall(r"^([A-Za-z0-9-]+):[ \t]*(.*)$", stanza, re.MULTILINE))
        if fields.get("Status", "").split()[-1:] != ["installed"]:
            continue
        # A binary built from a different version of its source, such as a
        # rebuild, names that version in parentheses after the source name.
        source, _, version = fields.get("Source", fields["Package"]).partition(" ")
        installed.add((fields["Package"], source, version.strip("()") or fields["Version"]))
    if not installed:
        raise SystemExit(f"{path} lists no installed packages.")
    return installed


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "semagentic-release"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except urllib.error.URLError as error:
        raise SystemExit(f"Could not download {url}: {error}") from error


def download_source(name, version, directory):
    """Download one source package version into directory, checking each file against its SHA-1."""
    quoted = f"{urllib.parse.quote(name, safe='')}/{urllib.parse.quote(version, safe='')}"
    listing = json.loads(fetch(f"{SNAPSHOT}/mr/package/{quoted}/srcfiles?fileinfo=1"))
    directory.mkdir()
    for entry in listing["result"]:
        digest = entry["hash"]
        filename = listing["fileinfo"][digest][0]["name"]
        if Path(filename).name != filename:
            raise SystemExit(f"snapshot.debian.org named a file of {name} {version} {filename!r}.")
        data = fetch(f"{SNAPSHOT}/file/{digest}")
        if hashlib.sha1(data).hexdigest() != digest:
            raise SystemExit(f"{filename} from snapshot.debian.org does not match its SHA-1 {digest}.")
        path = directory / filename
        path.write_bytes(data)
        path.chmod(0o644)


def main(packages_path, out, *status_paths):
    packages = read_packages(packages_path)
    installed = set().union(*(installed_packages(path) for path in status_paths))
    unlisted = sorted({package for package, _, _ in installed} - packages.keys())
    if unlisted:
        raise SystemExit(
            f"The images hold Debian packages that {packages_path} does not list: "
            f"{', '.join(unlisted)}. Review each one's license as that file describes, then add it."
        )
    out = Path(out)
    out.mkdir()
    dockerfile = ["FROM scratch"]
    for name, version in sorted({(source, version) for package, source, version in installed if packages[package]}):
        # Debian leaves the epoch, the part before a colon, out of file names.
        directory = f"{name}_{version.split(':', 1)[-1]}"
        print(f"Downloading the source of {name} {version}", flush=True)
        download_source(name, version, out / directory)
        dockerfile.append(f"COPY {directory}/ /source/{directory}/")
    (out / "Dockerfile").write_text("\n".join(dockerfile) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit("Usage: debian_source.py PACKAGES OUT STATUS...")
    main(*sys.argv[1:])
