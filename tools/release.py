"""Checks and values of a release (`.github/workflows/release.yml`, issue #26).

    python -m tools.release version v1.2.3            # 1.2.3, or an error for a tag that is no version
    python -m tools.release notes 1.2.3               # the CHANGELOG section of that version
    python -m tools.release readme 1.2.3              # README.md with links that work on PyPI, in place
    python -m tools.release check-dist 1.2.3 dist     # one wheel and one sdist, both of that version

A tag is `v` and the version as it is published: `X.Y.Z`, or `X.Y.Z` with `a`, `b` or `rc` and a number.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
README = ROOT / "README.md"
_FILES = "https://github.com/devgyurak/asyncopation/blob"
_NUMBER = r"(?:0|[1-9]\d*)"
_TAG = re.compile(rf"v({_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:(?:a|b|rc){_NUMBER})?)")

# GitHub takes 125,000 characters; the generated list of pull requests is added to the section. Checked
# before the version is on PyPI, where it cannot be taken back.
_LONGEST_NOTES = 100_000


class ReleaseError(Exception):
    """The release must not go on."""


def version_of_tag(tag: str) -> str:
    match = _TAG.fullmatch(tag)
    if match is None or match[1] == "0.0.0":  # the placeholder of pyproject.toml
        raise ReleaseError(f"{tag!r} is not a release tag: vX.Y.Z, vX.Y.ZaN, vX.Y.ZbN or vX.Y.ZrcN")
    return match[1]


def release_notes(version: str, changelog: str) -> str:
    """The text below `## [<version>]`, up to the next second-level heading."""
    lines = changelog.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(f"## [{version}]")]
    if len(starts) != 1:
        raise ReleaseError(f"CHANGELOG.md has {len(starts)} sections '## [{version}]', needs one")
    body = lines[starts[0] + 1 :]
    end = next((i for i, line in enumerate(body) if line.startswith("## ")), len(body))
    notes = "\n".join(body[:end]).strip()
    if not notes:
        raise ReleaseError(f"the CHANGELOG.md section of {version} is empty")
    if len(notes) > _LONGEST_NOTES:
        raise ReleaseError(
            f"the CHANGELOG.md section of {version} has {len(notes)} characters, at most"
            f" {_LONGEST_NOTES} fit in a GitHub release with the generated notes"
        )
    return notes


def pypi_readme(version: str, readme: str) -> str:
    """The README with its relative links pointing at the files of the version's tag: PyPI shows it
    without the repository around it."""
    return re.sub(r"\]\((?!https?://|#)([^)\s]+)\)", rf"]({_FILES}/v{version}/\1)", readme)


def check_dist(version: str, files: list[str]) -> None:
    """Raise unless `files` are exactly the wheel and the sdist of `version`."""
    name = f"django_asyncopation-{version}"
    expected = [f"{name}-py3-none-any.whl", f"{name}.tar.gz"]
    if sorted(files) != sorted(expected):
        raise ReleaseError(f"built {sorted(files)}, expected {sorted(expected)}")


def main(argv: list[str]) -> int:
    try:
        match argv:
            case ["version", tag]:
                print(version_of_tag(tag))
            case ["notes", version]:
                print(release_notes(version, CHANGELOG.read_text(encoding="utf-8")))
            case ["readme", version]:
                text = README.read_text(encoding="utf-8")
                README.write_text(pypi_readme(version, text), encoding="utf-8")
            case ["check-dist", version, folder]:
                files = [p.name for p in Path(folder).iterdir() if not p.name.startswith(".")]
                check_dist(version, files)
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except ReleaseError as error:
        print(f"release: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
