"""The release command: versions, the changelog section, and the notes on the release page."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("release", ROOT / "scripts" / "release.py")
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)

CHANGELOG = """# Changelog

What changed.

## Unreleased

A short intro that is
wrapped. See [upgrading](docs/upgrading.md#the-order) and
[the site](https://example.com/a).

### Fixes

- **One thing.** It was
  wrong, see [above](#fixes).
- Another.

```sh
first line
second line
```

## 0.7.0 (2026-01-02)

Older text.
"""


def test_the_unreleased_section_gets_its_version_and_date():
    text = release.date_changelog(CHANGELOG, "0.8.0", "2026-02-03")
    assert "## 0.8.0 (2026-02-03)\n" in text
    assert "nreleased" not in text
    assert "## 0.7.0 (2026-01-02)\n" in text


def test_a_planned_version_marked_unreleased_works_too():
    text = release.date_changelog(
        CHANGELOG.replace("## Unreleased", "## 0.8.0 (unreleased)"), "0.8.0", "2026-02-03"
    )
    assert "## 0.8.0 (2026-02-03)\n" in text


@pytest.mark.parametrize(
    ("changelog", "says"),
    [
        (CHANGELOG.replace("## Unreleased", "## 0.7.5 (2026-01-09)"), "no unreleased section"),
        ("# Changelog\n\n## Unreleased\n\n## 0.7.0 (2026-01-02)\n\nOld.\n", "empty"),
        (CHANGELOG.replace("0.7.0", "0.8.0"), "already has"),
    ],
)
def test_a_changelog_that_is_not_ready_stops_the_release(changelog, says):
    with pytest.raises(release.ReleaseError, match=says):
        release.date_changelog(changelog, "0.8.0", "2026-02-03")


@pytest.mark.parametrize("new", ["0.8.0-rc.1", "0.8.0", "0.7.1", "1.0.0"])
def test_a_higher_version_is_accepted(new):
    release.check_version("0.7.0", new)


def test_a_release_follows_its_own_pre_releases():
    release.check_version("0.8.0-rc.1", "0.8.0-rc.2")
    release.check_version("0.8.0-rc.9", "0.8.0-rc.10")
    release.check_version("0.8.0-rc.2", "0.8.0")


@pytest.mark.parametrize("new", ["0.7.0", "0.6.9", "0.7.0-rc.1", "v0.8.0", "0.8", "0.08.0", ""])
def test_a_lower_or_malformed_version_is_refused(new):
    with pytest.raises(release.ReleaseError):
        release.check_version("0.7.0", new)


def test_notes_hold_one_section_with_links_that_work_outside_the_repository():
    dated = release.date_changelog(CHANGELOG, "0.8.0", "2026-02-03")
    notes = release.notes(dated, "0.8.0")
    blob = "https://github.com/alenjosesr/mcp-gateway/blob/v0.8.0"
    assert f"]({blob}/docs/upgrading.md#the-order)" in notes
    assert f"]({blob}/CHANGELOG.md#fixes)" in notes
    assert "](https://example.com/a)" in notes
    assert "Older text" not in notes
    assert "## 0.8.0" not in notes
    assert "ghcr.io/alenjosesr/mcp-gateway:0.8.0" in notes


def test_notes_are_unwrapped_because_github_keeps_line_breaks_there():
    notes = release.notes(release.date_changelog(CHANGELOG, "0.8.0", "2026-02-03"), "0.8.0")
    assert "A short intro that is wrapped. See [upgrading]" in notes
    assert "- **One thing.** It was wrong, see [above]" in notes
    assert "\n- Another.\n" in notes
    assert "first line\nsecond line\n" in notes


def test_notes_for_a_version_without_a_section_stop():
    with pytest.raises(release.ReleaseError, match=r"0\.9\.0"):
        release.notes(CHANGELOG, "0.9.0")


def test_this_repository_has_notes_for_its_own_version():
    """What the publish job checks before it pushes anything."""
    current = release.current_version(ROOT)
    assert release.notes((ROOT / "CHANGELOG.md").read_text(), current)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_only_this_projects_version_changes(tmp_path):
    files = dict.fromkeys(release.VERSION_FILES, "image:0.7.0 v0.7.0, not 10.7.0 or 0.7.01\n")
    files["pyproject.toml"] = 'version = "0.7.0"\ndependencies = ["other==0.7.0"]\n'
    files["src/mcpgw/__init__.py"] = '__version__ = "0.7.0"\n'
    root = _repo(tmp_path, files)
    release.set_version(root, "0.7.0", "0.8.0")
    assert (root / "pyproject.toml").read_text() == (
        'version = "0.8.0"\ndependencies = ["other==0.7.0"]\n'
    )
    assert release.current_version(root) == "0.8.0"
    assert (root / "README.md").read_text() == "image:0.8.0 v0.8.0, not 10.7.0 or 0.7.01\n"


def test_an_old_version_left_somewhere_is_found(tmp_path):
    root = _repo(
        tmp_path,
        {
            "CHANGELOG.md": "## 0.7.0 (2026-01-02)\n",
            "docs/upgrading.md": "From 0.7.0.\n",
            "uv.lock": 'version = "0.7.0"\n',
            "site/new-page.mdx": "ok\nimage:0.7.0\n",
        },
    )
    assert release.leftovers(root, "0.7.0") == ["site/new-page.mdx:2:image:0.7.0"]
