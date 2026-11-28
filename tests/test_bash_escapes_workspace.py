"""What `Bash` can still reach, asserted rather than commented.

`WorkspacePath` resolves a path and confirms it stays under the root, which is
a real guardrail for `ReadFiles`/`WriteFiles`/`Edit`/`ListFiles`/`Glob`/`Grep`. `Bash` does not
go through it: it sets `cwd` and hands the string to a shell (architecture
§2.2). Absolute paths, `..`, and every other way out are therefore open, and
the process runs with the user's own privileges.

**These tests assert the insecure behaviour on purpose** (§8.2). They run
`Bash` uncontained, and they are a marker, not an endorsement: the path check
is not what confines `Bash`, the container is. The security suite asserts that
against a real container.

So: if one of these fails, do not fix the test. Find out what confined `Bash`,
and if that was deliberate, invert the assertions and move them into the
security suite.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.errors import SandboxError  # noqa: E402
from semagentic.runtime.tools.bash import BashTool  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402

SECRET = "workspace-escape-marker"


def _read_command(path) -> str:
    """The shell's own way to print a file, since `Bash` picks the shell."""
    if os.name == "nt":
        return f'Get-Content -Raw "{path}"'
    return f'cat "{path}"'


@pytest.fixture
def rooted(tmp_path, monkeypatch):
    """A workspace root with a secret parked just outside it."""
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text(SECRET, encoding="utf-8")

    # Process-wide class attribute, so it is restored rather than left set.
    monkeypatch.setattr(WorkspacePath, "root", root.resolve())
    return root, outside


def test_workspace_path_blocks_what_bash_does_not(rooted):
    """The contrast that makes the rest of this file worth reading.

    The guardrail is real for the tools that consult it, which is why its
    absence from `Bash` is a gap rather than an oversight nobody noticed.
    """
    _, outside = rooted
    with pytest.raises(SandboxError):
        WorkspacePath.check(str(outside))


def test_bash_escapes_workspace(rooted):
    """`Bash` reads a file the path check would have refused."""
    _, outside = rooted
    out = BashTool().call({"command": _read_command(outside)})
    assert SECRET in out, "Bash no longer reads outside the workspace — see this module's docstring"


def test_bash_escapes_workspace_by_relative_path(rooted):
    """`cwd` is the root, but `..` walks straight out of it."""
    _, outside = rooted
    out = BashTool().call({"command": _read_command(Path("..") / outside.name)})
    assert SECRET in out, "Bash no longer escapes via '..' — see this module's docstring"


def test_bash_writes_outside_workspace(rooted):
    """Reading out is half of it; the write side is open too."""
    _, outside = rooted
    target = outside.parent / "written-by-bash.txt"
    if os.name == "nt":
        command = f'Set-Content -Path "{target}" -Value "{SECRET}"'
    else:
        command = f'echo "{SECRET}" > "{target}"'

    BashTool().call({"command": command})
    assert target.exists(), "Bash no longer writes outside the workspace — see this module's docstring"
    assert SECRET in target.read_text(encoding="utf-8")


def test_bash_reads_the_user_environment(rooted, monkeypatch):
    """The environment is inherited whole, which is what §4.3 has to undo.

    Today `Bash` runs in this process's environment. Once the runtime is a
    container the list in §4.3 is exhaustive, and a planted variable like this
    one cannot be there to find.
    """
    monkeypatch.setenv("ESCAPE_MARKER", SECRET)
    command = (
        "echo $env:ESCAPE_MARKER"
        if os.name == "nt"
        else "echo $ESCAPE_MARKER"
    )
    out = BashTool().call({"command": command})
    assert SECRET in out, "Bash no longer inherits the environment — see this module's docstring"


@pytest.mark.skipif(os.name == "nt", reason="reads stdin with a POSIX command")
def test_a_command_cannot_read_what_arrives_on_the_runtimes_stdin(rooted):
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.write(write_end, b"frame for the runtime\n")
    os.dup2(read_end, 0)
    try:
        out = BashTool().call({"command": "head -n 1", "timeout": 5})
        os.set_blocking(0, False)
        left = os.read(0, 64)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert "frame" not in out
    assert left == b"frame for the runtime\n"
