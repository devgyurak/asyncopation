"""``tools.release``: what lets a tag become a release (issue #26)."""

import pytest

from tests.support.readme import README, relative_links
from tools import release
from tools.release import (
    ReleaseError,
    check_dist,
    main,
    pypi_readme,
    release_notes,
    version_of_tag,
)

CHANGELOG = """# Changelog

## [Unreleased]

### Added
- later

## [1.2.0] - 2027-01-02

### Added
- `alist()`

### Fixed
- a leak

## [1.1.0] - 2027-01-01

- first

## [1.0.0] - 2026-12-31

## [0.9.0] - 2026-12-30

"""
CHANGELOG += "x" * 100_001


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v0.1.0", "0.1.0"),
        ("v10.2.33", "10.2.33"),
        ("v1.0.0rc1", "1.0.0rc1"),
        ("v1.0.0a2", "1.0.0a2"),
    ],
)
def test_a_release_tag_names_its_version(tag, version):
    # when
    named = version_of_tag(tag)
    # then
    assert named == version


@pytest.mark.parametrize(
    "tag",
    [
        "1.2.3",
        "v1.2",
        "v1.2.3.4",
        "v01.2.3",
        "v1.2.3-rc1",
        "v1.2.3rc",
        "vnext",
        "v1.2.3\n",
        "v0.0.0",
    ],
)
def test_any_other_tag_is_refused(tag):
    # when / then
    with pytest.raises(ReleaseError, match="is not a release tag"):
        version_of_tag(tag)


def test_the_notes_are_the_section_of_the_version():
    # when
    notes = release_notes("1.2.0", CHANGELOG)
    # then
    assert notes == "### Added\n- `alist()`\n\n### Fixed\n- a leak"


@pytest.mark.parametrize(
    ("version", "message"),
    [
        pytest.param("9.9.9", "has 0 sections", id="no-section"),
        pytest.param("1.0.0", "is empty", id="empty-section"),
        pytest.param("0.9.0", "has 100001 characters", id="too-long-for-a-github-release"),
    ],
)
def test_a_version_without_notes_is_refused(version, message):
    # when / then
    with pytest.raises(ReleaseError, match=message):
        release_notes(version, CHANGELOG)


def test_the_wheel_and_the_sdist_of_the_version_are_accepted(tmp_path):
    # given
    (tmp_path / "django_asyncopation-1.2.0.tar.gz").touch()
    (tmp_path / "django_asyncopation-1.2.0-py3-none-any.whl").touch()
    (tmp_path / ".gitignore").touch()  # uv writes one
    # when
    code = main(["check-dist", "1.2.0", str(tmp_path)])
    # then
    assert code == 0


@pytest.mark.parametrize(
    "files",
    [
        pytest.param([], id="nothing"),
        pytest.param(["django_asyncopation-1.2.0.tar.gz"], id="no-wheel"),
        pytest.param(
            ["django_asyncopation-0.0.0.tar.gz", "django_asyncopation-0.0.0-py3-none-any.whl"],
            id="the-version-of-pyproject",
        ),
    ],
)
def test_other_files_are_refused(files):
    # when / then
    with pytest.raises(ReleaseError, match="expected"):
        check_dist("1.2.0", files)


def test_the_command_reports_a_refusal_with_exit_code_1(capsys):
    # when
    code = main(["version", "latest"])
    # then
    assert (code, "is not a release tag" in capsys.readouterr().err) == (1, True)


def test_the_package_reports_the_installed_version():
    # given
    from importlib.metadata import version

    import asyncopation

    # when / then
    assert asyncopation.__version__ == version("django-asyncopation")


def test_a_copy_that_is_not_installed_has_no_version(monkeypatch):
    # given
    from importlib import metadata

    import asyncopation

    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    # when
    known = hasattr(asyncopation, "__version__")
    # then
    assert known is False


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (
            "docs/guide/setup.md",
            "https://github.com/devgyurak/asyncopation/blob/v1.2.0/docs/guide/setup.md",
        ),
        ("a.md#b", "https://github.com/devgyurak/asyncopation/blob/v1.2.0/a.md#b"),
        ("https://example.com/a.md", "https://example.com/a.md"),
        ("#quick-start", "#quick-start"),
        ("mailto:someone@example.com", "mailto:someone@example.com"),
        (
            'a.md "A page"',
            'https://github.com/devgyurak/asyncopation/blob/v1.2.0/a.md "A page"',
        ),
    ],
)
def test_the_readme_for_pypi_has_no_relative_link(link, expected):
    # when
    readme = pypi_readme("1.2.0", f"See [this]({link}).")
    # then
    assert readme == f"See [this]({expected})."


def test_the_command_leaves_no_relative_link_in_the_readme(monkeypatch, tmp_path):
    # given
    copy = tmp_path / "README.md"
    copy.write_text(README.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(release, "README", copy)
    # when
    code = main(["readme", "1.2.0"])
    # then
    assert (code, relative_links(copy.read_text(encoding="utf-8"))) == (0, [])
