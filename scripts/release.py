"""Prepare a release, and write the notes for its page on GitHub.

``prepare`` is the editing half of ``make release VERSION=2.1.0``: it sets the
version everywhere it is written, gives the changelog's unreleased section its
version and date, updates the lock files and the generated docs, and stops if
the old version is still written somewhere. It commits nothing.

``notes`` prints the release page's text from that version's changelog
section. The image workflow runs it, so this file uses the standard library
only.
"""

from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/alenjosesr/mcp-gateway"
IMAGE = "ghcr.io/alenjosesr/mcp-gateway"

#: Where the version is the only thing on its line that may change.
VERSION_LINES = {
    "pyproject.toml": r'(?m)^version = "{}"$',
    "src/mcpgw/__init__.py": r'(?m)^__version__ = "{}"$',
}
#: Files whose examples name the current version. A new one is found by ``leftovers``.
VERSION_FILES = (
    "README.md",
    "deploy/README.md",
    "deploy/base/kustomization.yaml",
    "site/src/content/docs/guides/deploy-compose.mdx",
    "site/src/content/docs/guides/deploy-kubernetes.mdx",
    "site/src/content/docs/guides/deploy-openshift.mdx",
    "site/src/content/docs/guides/hardening.mdx",
    "site/src/content/docs/guides/notifications.mdx",
    "site/src/content/docs/reference/mcp-endpoint.mdx",
    "site/src/content/docs/reference/webhooks.mdx",
    "ui/src/pages/Settings.test.tsx",
)
#: History, examples with made-up versions, and other packages' versions.
MAY_NAME_OLD_VERSIONS = (
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "docs",
    "site/src/content/docs/project",
    "site/src/content/docs/guides/upgrade-to-2.md",  # made from docs/upgrading.md
    "tests/unit/test_release.py",
    ".github",
    "pyproject.toml",
    "uv.lock",
    "site/package.json",
    "site/package-lock.json",
    "ui/package.json",
    "ui/package-lock.json",
    "ui/tools/package-lock.json",
)

_NUMBER = r"(?:0|[1-9][0-9]*)"
_VERSION = re.compile(rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})(?:-([0-9A-Za-z.-]+))?")
_HEADING = re.compile(r"^## (.+)$", re.M)
_UNRELEASED = re.compile(r"(?i)^unreleased$|\(unreleased\)$")


class ReleaseError(Exception):
    """Something to fix before this version can be released."""


def _order(version: str) -> tuple:
    """Sort key: pre-releases come before their release, and rc.10 after rc.9."""
    match = _VERSION.fullmatch(version)
    if not match:
        raise ReleaseError(f"'{version}' is not a version like 2.1.0 or 2.1.0-rc.1 (no 'v')")
    major, minor, patch, pre = match.groups()
    parts = [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in (pre or "").split(".")]
    return int(major), int(minor), int(patch), pre is None, parts


def check_version(current: str, new: str) -> None:
    """Refuse a malformed version, and one that isn't higher than ``current``."""
    if _order(new) <= _order(current):
        raise ReleaseError(f"{new} is not higher than the current version, {current}")


def current_version(root: Path) -> str:
    """The version in the package."""
    text = (root / "src/mcpgw/__init__.py").read_text()
    match = re.search(r'(?m)^__version__ = "(.+)"$', text)
    if not match:
        raise ReleaseError("src/mcpgw/__init__.py has no __version__ line")
    return match[1]


def _mentions(version: str) -> re.Pattern[str]:
    """``version`` on its own: not inside 12.0.0, 2.0.01 or 2.0.0-rc.1."""
    return re.compile(rf"(?<![\d.]){re.escape(version)}(?!\.?\d|-[0-9A-Za-z])")


def set_version(root: Path, old: str, new: str) -> None:
    """Write ``new`` wherever this project's own version is ``old``."""
    for name, pattern in VERSION_LINES.items():
        text = (root / name).read_text()
        text, count = re.subn(
            pattern.format(re.escape(old)), lambda m: m[0].replace(old, new), text
        )
        if count != 1:
            raise ReleaseError(f"{name} should have one version line with {old}, found {count}")
        (root / name).write_text(text)
    for name in VERSION_FILES:
        text = (root / name).read_text()
        (root / name).write_text(_mentions(old).sub(new, text))


def leftovers(root: Path, old: str) -> list[str]:
    """Lines in tracked files that still name ``old``, as ``file:line:text``."""
    listed = subprocess.run(
        ["git", "grep", "-nIF", "-e", old, "--", ".", *(f":!{p}" for p in MAY_NAME_OLD_VERSIONS)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if listed.returncode > 1:  # 1 means no match
        raise ReleaseError(f"git grep failed: {listed.stderr.strip()}")
    found = _mentions(old)
    return [x for x in listed.stdout.splitlines() if found.search(x.split(":", 2)[2])]


def _sections(changelog: str) -> list[tuple[str, int, int, int]]:
    """Each ``##`` section: its title, and where its heading, text and end are."""
    heads = list(_HEADING.finditer(changelog))
    ends = [h.start() for h in heads[1:]] + [len(changelog)]
    return [(h[1].strip(), h.start(), h.end(), end) for h, end in zip(heads, ends, strict=True)]


def date_changelog(changelog: str, version: str, date: str) -> str:
    """Give the unreleased section its version and date."""
    sections = _sections(changelog)
    if any(re.match(rf"{re.escape(version)} \(\d", title) for title, *_ in sections):
        raise ReleaseError(f"CHANGELOG.md already has a dated section for {version}")
    waiting = [s for s in sections if _UNRELEASED.search(s[0])]
    if not waiting:
        raise ReleaseError(
            "CHANGELOG.md has no unreleased section: add '## Unreleased' above the last "
            "release and say what changed"
        )
    if len(waiting) > 1:
        raise ReleaseError("CHANGELOG.md has more than one unreleased section")
    _, start, text, end = waiting[0]
    if not changelog[text:end].strip():
        raise ReleaseError("CHANGELOG.md's unreleased section is empty: say what changed")
    return f"{changelog[:start]}## {version} ({date}){changelog[text:]}"


def _unwrap(text: str) -> str:
    """Join wrapped lines: GitHub shows every line break on a release page."""
    out: list[str] = []
    code = joinable = False
    for line in text.splitlines():
        fence = line.lstrip().startswith("```")
        starts = re.match(r"\s*(?:$|[-*+] |\d+[.)] |#{1,6} |[|>])", line)
        if joinable and not (code or fence or starts):
            out[-1] += " " + line.strip()
            continue
        out.append(line)
        code ^= fence
        joinable = not (code or fence) and not re.match(r"\s*(?:$|#{1,6} |\|)", line)
    return "\n".join(out)


def notes(changelog: str, version: str) -> str:
    """The release page for ``version``: its changelog section, and how to get the images."""
    for title, _, text, end in _sections(changelog):
        if title.split(" ")[0] == version and not _UNRELEASED.search(title):
            section = changelog[text:end].strip()
            break
    else:
        raise ReleaseError(f"CHANGELOG.md has no dated section for {version}")
    if not section:
        raise ReleaseError(f"CHANGELOG.md's section for {version} is empty")
    blob = f"{REPO}/blob/v{version}"
    section = re.sub(r"\]\(#", f"]({blob}/CHANGELOG.md#", section)
    section = re.sub(r"\]\((?![a-z]+:)", f"]({blob}/", section)
    return f"""{_unwrap(section)}

### Images

For `linux/amd64` and `linux/arm64`, signed, with an SBOM and build provenance:

```sh
podman pull {IMAGE}:{version}
```

[How to verify them]({blob}/README.md#verifying-images)
"""


def prepare(version: str) -> None:
    """Make every edit a release needs. Checks come first, so a refusal changes nothing."""
    old = current_version(ROOT)
    check_version(old, version)
    changelog = ROOT / "CHANGELOG.md"
    dated = date_changelog(changelog.read_text(), version, datetime.date.today().isoformat())

    changelog.write_text(dated)
    set_version(ROOT, old, version)
    for command, folder in (
        (["uv", "lock", "--quiet"], ROOT),
        (["npm", "version", version, "--no-git-tag-version"], ROOT / "ui"),
        (["uv", "run", "--quiet", "python", "scripts/gen_docs_reference.py"], ROOT),
    ):
        subprocess.run(command, cwd=folder, check=True, stdout=subprocess.DEVNULL)

    left = leftovers(ROOT, old)
    if left:
        raise ReleaseError(
            f"{old} is still written here. Add the file to VERSION_FILES in scripts/release.py, "
            "or to MAY_NAME_OLD_VERSIONS if it should stay:\n  " + "\n  ".join(left)
        )
    print(f"{old} -> {version}")


def main() -> None:
    """Run the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("prepare", "set the version everywhere and date the changelog"),
        ("notes", "print the release page's text"),
    ):
        commands.add_parser(name, help=text).add_argument("version", help="like 2.1.0")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.version)
        else:
            print(notes((ROOT / "CHANGELOG.md").read_text(), args.version), end="")
    except (ReleaseError, subprocess.CalledProcessError) as error:
        sys.exit(f"Not ready to release: {error}")


if __name__ == "__main__":
    main()
