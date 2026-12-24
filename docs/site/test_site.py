"""Tests for the standalone docs build. No application or Zensical install required."""

from pathlib import Path

import pytest

pytest.importorskip("tomllib", reason="The documentation builder requires Python 3.11 or newer")

from docs.site import build
from docs.site.check import check_site


def test_public_chapters_and_examples(tmp_path):
    build.stage(tmp_path)
    docs = tmp_path / "docs"
    assert (docs / "quickstart/index.md").is_file()
    assert (docs / "guide/index.md").is_file()
    assert not (docs / "architecture").exists()
    assert not (docs / "assets/01-reference-architecture.svg").exists()
    assert not (docs / "chat-server").exists()
    assert not (docs / "guide/chat-server.md").exists()
    assert not list(docs.rglob("custom-bubble*"))
    assert (docs / "examples/map_nav.yaml").read_bytes() == (
        build.ROOT / "playbook/map_nav.yaml"
    ).read_bytes()
    assert not list(docs.rglob("*.zip"))
    assert not list(docs.rglob("*.py"))


def test_chat_server_links_keep_their_text_and_skip_code_examples(monkeypatch):
    markdown = (
        "# Guide\n\nSee [chat](#chat-server) and [other topics](#other).\n\n"
        "## Chat server\n\n### Hosting\n\nOmitted instructions.\n\n"
        "## Other\n\nUse [built-in hosting](#hosting). Example: `[link](#hosting)`."
    )
    monkeypatch.setattr(build, "read", lambda source: markdown)
    overview, other = build.chapters(build.GUIDE, "guide")
    assert "See chat and [other topics](#other)." in overview.text
    assert "#chat-server" not in overview.text
    assert "Use built-in hosting. Example: `[link](#hosting)`." in other.text


def test_examples_are_not_interpreted_as_pages_or_attachments(tmp_path, monkeypatch):
    example = "```markdown\n## Demo\n![Example](private.png)\n```"
    markdown = f"# Guide\n\n## Chapter\n\n{example}\n\n### Topic\n\n`[link](private.md)`"
    monkeypatch.setattr(build, "read", lambda source: markdown)
    _, page = build.chapters(build.GUIDE, "guide")
    build.render(page, {}, tmp_path)
    chapter = (tmp_path / page.path).read_text()
    assert example in chapter
    assert "## Topic" in chapter
    assert "`[link](private.md)`" in chapter


def test_nested_sample_keeps_its_indentation():
    nested = "1. Set up\n\n   ```yaml\n   model:\n     name: demo\n   ```\n\n   Check it.\n2. Run"
    assert build.list_indents(nested) == (
        "1. Set up\n\n    ```yaml\n    model:\n      name: demo\n    ```\n\n    Check it.\n\n2. Run"
    )


def test_unlisted_repository_files_stay_private(tmp_path):
    page = build.Page(build.GUIDE, Path("guide/index.md"), "[source](../../semagentic/__init__.py)")
    with pytest.raises(ValueError, match="unknown public target"):
        build.render(page, {}, tmp_path)
    assert not list(tmp_path.rglob("*"))


def test_check_resolves_relative_links_and_rejects_missing_anchors_and_assets(tmp_path):
    (tmp_path / "chapter").mkdir()
    (tmp_path / "chapter/index.html").write_text('<a href="../#start">Back</a><img src="../figure.svg">')
    (tmp_path / "index.html").write_text('<a href="chapter/">Next</a>')
    with pytest.raises(ValueError, match="#start") as error:
        check_site(tmp_path)
    assert "figure.svg" in str(error.value)
    (tmp_path / "index.html").write_text('<a id="start" href="chapter/">Next</a>')
    (tmp_path / "figure.svg").touch()
    check_site(tmp_path)
