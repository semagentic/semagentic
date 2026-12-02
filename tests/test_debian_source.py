import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "sh/build/debian_source.py"
spec = importlib.util.spec_from_file_location("debian_source", SCRIPT)
debian_source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(debian_source)


def write_status(path, *stanzas):
    path.write_text("\n\n".join(stanzas) + "\n", encoding="utf-8")
    return path


def serve(monkeypatch, files):
    """Answer snapshot.debian.org requests for files, a map of (package, version) to {name: bytes}."""
    responses = {}
    for (package, version), contents in files.items():
        hashes = {hashlib.sha1(data).hexdigest(): (name, data) for name, data in contents.items()}
        listing = {
            "result": [{"hash": digest} for digest in hashes],
            "fileinfo": {digest: [{"name": name}] for digest, (name, _) in hashes.items()},
        }
        quoted = version.replace(":", "%3A")
        responses[f"{debian_source.SNAPSHOT}/mr/package/{package}/{quoted}/srcfiles?fileinfo=1"] = json.dumps(listing).encode()
        for digest, (_, data) in hashes.items():
            responses[f"{debian_source.SNAPSHOT}/file/{digest}"] = data
    requested = []

    def fetch(url):
        requested.append(url)
        return responses[url]

    monkeypatch.setattr(debian_source, "fetch", fetch)
    return requested


def test_ships_the_source_of_each_installed_version_of_a_marked_package(tmp_path, monkeypatch):
    packages = tmp_path / "packages.txt"
    packages.write_text(
        "# reviewed\nbash\nmawk  ship  # GPL-2\nlibaudit1 ship\nlibaudit-common ship\nlibcom-err2\n",
        encoding="utf-8",
    )
    runtime = write_status(
        tmp_path / "runtime",
        "Package: mawk\nStatus: install ok installed\nVersion: 1.3.4-1",
        "Package: libaudit1\nStatus: install ok installed\nSource: audit (1:4.0.2-2)\nVersion: 1:4.0.2-2+b1",
        "Package: libaudit-common\nStatus: install ok installed\nSource: audit\nVersion: 1:4.0.2-2",
        "Package: libcom-err2\nStatus: install ok installed\nSource: e2fsprogs\nVersion: 1.47.2-3",
        "Package: bash\nStatus: install ok installed\nVersion: 5.2-1",
    )
    proxy = write_status(tmp_path / "proxy", "Package: mawk\nStatus: install ok installed\nVersion: 1.3.3-9")
    serve(monkeypatch, {
        ("mawk", "1.3.4-1"): {"mawk_1.3.4-1.dsc": b"new dsc", "mawk_1.3.4.orig.tar.gz": b"new tarball"},
        ("mawk", "1.3.3-9"): {"mawk_1.3.3-9.dsc": b"old dsc"},
        ("audit", "1:4.0.2-2"): {"audit_4.0.2-2.dsc": b"audit dsc"},
    })

    out = tmp_path / "out"
    debian_source.main(packages, out, runtime, proxy)

    shipped = {path.relative_to(out).as_posix(): path.read_bytes() for path in out.glob("*/*")}
    assert shipped == {
        "mawk_1.3.4-1/mawk_1.3.4-1.dsc": b"new dsc",
        "mawk_1.3.4-1/mawk_1.3.4.orig.tar.gz": b"new tarball",
        "mawk_1.3.3-9/mawk_1.3.3-9.dsc": b"old dsc",
        "audit_4.0.2-2/audit_4.0.2-2.dsc": b"audit dsc",
    }
    copies = [line.split()[1] for line in (out / "Dockerfile").read_text().splitlines() if line.startswith("COPY ")]
    assert sorted(copies) == ["audit_4.0.2-2/", "mawk_1.3.3-9/", "mawk_1.3.4-1/"]


def test_stops_on_an_unlisted_package_before_downloading(tmp_path, monkeypatch):
    packages = tmp_path / "packages.txt"
    packages.write_text("mawk ship\n", encoding="utf-8")
    status = write_status(
        tmp_path / "status",
        "Package: mawk\nStatus: install ok installed\nVersion: 1.3.4-1",
        "Package: newcomer\nStatus: install ok installed\nVersion: 2.0-1",
    )
    requested = serve(monkeypatch, {})

    with pytest.raises(SystemExit) as raised:
        debian_source.main(packages, tmp_path / "out", status)

    assert "newcomer" in str(raised.value)
    assert requested == []
    assert not (tmp_path / "out").exists()


def test_ignores_packages_that_are_not_installed(tmp_path, monkeypatch):
    packages = tmp_path / "packages.txt"
    packages.write_text("mawk ship\n", encoding="utf-8")
    status = write_status(
        tmp_path / "status",
        "Package: mawk\nStatus: install ok installed\nVersion: 1.3.4-1",
        "Package: removed\nStatus: deinstall ok config-files\nVersion: 1.0-1",
    )
    serve(monkeypatch, {("mawk", "1.3.4-1"): {"mawk_1.3.4-1.dsc": b"dsc"}})

    debian_source.main(packages, tmp_path / "out", status)

    assert [path.name for path in (tmp_path / "out").iterdir() if path.is_dir()] == ["mawk_1.3.4-1"]


def test_rejects_a_file_that_does_not_match_its_hash(tmp_path, monkeypatch):
    serve(monkeypatch, {("mawk", "1.3.4-1"): {"mawk_1.3.4-1.dsc": b"dsc"}})
    original = debian_source.fetch
    monkeypatch.setattr(
        debian_source, "fetch",
        lambda url: b"tampered" if "/file/" in url else original(url),
    )

    with pytest.raises(SystemExit):
        debian_source.download_source("mawk", "1.3.4-1", tmp_path / "mawk")

    assert list((tmp_path / "mawk").iterdir()) == []


@pytest.mark.parametrize("text", ["mawk ship\nmawk\n", "mawk keep\n", "mawk ship extra\n"])
def test_rejects_a_malformed_package_list(tmp_path, text):
    packages = tmp_path / "packages.txt"
    packages.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit):
        debian_source.read_packages(packages)


def test_the_reviewed_list_parses_and_ships_some_source():
    packages = debian_source.read_packages(SCRIPT.with_name("debian-packages.txt"))
    assert any(packages.values())
    assert not all(packages.values())
