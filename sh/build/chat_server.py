"""Build the standalone website chat server from the working tree."""

import argparse
from pathlib import Path
import re
import runpy
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
CHAT = ROOT / "chat_serv"

# Ship only the website service, its optional demo, and the browser integration.
# Never collect a directory recursively. It may contain a site's live database.
FILES = (
    "__init__.py",
    "__main__.py",
    "core/__init__.py",
    "core/app.py",
    "core/store.py",
    "external/__init__.py",
    "external/server.py",
    "external/demo.py",
    "external/demo.html",
    "shared/semagentic-chat.js",
    "sharing/__init__.py",
    "sharing/tunnel.py",
    "examples/custom-bubble.html",
    "README.md",
)


def build(out_dir: Path) -> Path:
    release = runpy.run_path(str(ROOT / "semagentic" / "__init__.py"))
    version = release["__version__"]
    protocol = release["CHAT_PROTOCOL_VERSION"]
    if not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise ValueError("Invalid release version in semagentic/__init__.py")
    source = f"https://github.com/semagentic/semagentic/blob/v{version}/"
    out_dir.mkdir(parents=True, exist_ok=True)
    output = out_dir / f"semagentic-chat-server-{version}.zip"
    files = [CHAT / name for name in FILES] + [ROOT / "LICENSE", ROOT / "NOTICE.md"]
    with ZipFile(output, "w") as archive:
        for path in files:
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"Expected a regular file at {path}")
            name = path.relative_to(CHAT) if path.is_relative_to(CHAT) else Path(path.name)
            data = path.read_bytes()
            if name == Path("__init__.py"):
                data = f"PROTOCOL_VERSION = {protocol!r}\n".encode()
            elif name.name == "README.md":
                data = data.replace(b"](../docs/", f"]({source}docs/".encode())
                data = re.sub(rb"semagentic-chat-server-[0-9][\w.+-]*\.zip", output.name.encode(), data)
                data = re.sub(rb"(Semagentic-Chat-Server: )[0-9][\w.+-]*", lambda m: m[1] + protocol.encode(), data)
            elif name.name == "custom-bubble.html":
                data = data.replace(b"__CHAT_PROTOCOL_VERSION__", protocol.encode())
            elif name.name == "NOTICE.md":
                data = re.sub(rb"\]\((chat_serv/|sh/|docs/)", lambda m: b"](" + source.encode() + m[1], data)
            # Fixed timestamps and modes keep builds independent of checkout metadata.
            entry = ZipInfo("chat_serv/" + name.as_posix())
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    print(build(parser.parse_args().out_dir))
