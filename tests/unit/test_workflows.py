"""The shape of the CI, release and spec-drift workflows.

Actions are pinned to a commit SHA with the tag in a trailing comment: a tag
can be moved to different code, a SHA cannot, and Dependabot moves SHA and
comment together. The release job refuses a tag that is not on main or does
not match pyproject.toml before it installs or publishes anything. Spec drift
runs the generator and the tests in a job that holds no credentials, and opens
the PR from a second job that runs neither.

Text checks on purpose: no YAML parser is a dependency of this package.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / ".github" / "workflows"
FILES = sorted(p.name for p in DIR.glob("*.y*ml"))

USES = re.compile(r"^\s*(- )?uses:")
LOCAL = re.compile(r"uses:\s*(\./|docker://)")
PINNED = re.compile(r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # \S+$")


def _read(name: str) -> str:
    return (DIR / name).read_text(encoding="utf-8")


def _job(src: str, name: str) -> str:
    """The text of one job: from its header to the next job header or the end."""
    start = src.index(f"\n  {name}:\n") + 1
    rest = src[start:]
    nxt = re.search(r"\n {2}[\w-]+:\n", rest[1:])
    return rest[: nxt.start() + 1] if nxt else rest


def test_finds_the_workflows() -> None:
    assert {"ci.yml", "release.yml", "spec-drift.yml"} <= set(FILES)


@pytest.mark.parametrize("name", FILES)
def test_every_action_is_pinned_to_a_commit_sha(name: str) -> None:
    uses = [ln for ln in _read(name).splitlines() if USES.match(ln) and not LOCAL.search(ln)]
    assert uses
    assert [ln for ln in uses if not PINNED.search(ln)] == []


@pytest.mark.parametrize("name", FILES)
def test_top_level_permissions(name: str) -> None:
    assert re.search(r"^permissions:\n {2}contents: read\n", _read(name), re.M)


@pytest.mark.parametrize("name", ["ci.yml", "mutation.yml"])
def test_test_workflows_never_ask_for_write(name: str) -> None:
    assert not re.search(r":\s*write\b", _read(name))


def test_dependabot_groups_the_action_bumps() -> None:
    cfg = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    actions = cfg[cfg.index("package-ecosystem: github-actions") :]
    assert re.search(r'groups:\n\s+actions:\n\s+patterns:\n\s+- "\*"', actions)


def test_release_checks_the_tag_before_installing_or_publishing() -> None:
    release = _read("release.yml")
    on_main = release.index('git merge-base --is-ancestor "$COMMIT" origin/main')
    matches = release.index('if [ "$TAG" != "$PKG" ]; then')
    assert release.index("fetch-depth: 0") < on_main
    assert (
        release.index("git fetch --no-tags origin '+refs/heads/main:refs/remotes/origin/main'")
        < on_main
    )
    assert "tomllib.load(open('pyproject.toml', 'rb'))['project']['version']" in release
    for check in (on_main, matches):
        assert check < release.index("pip install")
        assert check < release.index("gh-action-pypi-publish")


def test_spec_drift_keeps_its_triggers() -> None:
    assert re.search(
        r"^on:\n {2}schedule:\n {4}- cron: '23 6 \* \* \*'\n {2}workflow_dispatch:\n",
        _read("spec-drift.yml"),
        re.M,
    )


def test_spec_drift_generates_without_credentials() -> None:
    regenerate = _job(_read("spec-drift.yml"), "regenerate")
    for cmd in ("pip install -e '.[dev]'", "python scripts/regenerate.py", "pytest tests/live -v"):
        assert f"run: {cmd}" in regenerate
    assert re.search(r"permissions:\n {6}contents: read\n {4}\S", regenerate)
    assert "secrets." not in regenerate
    assert "persist-credentials: false" in regenerate
    assert re.search(
        r"upload-artifact@\S+ # \S+\n[\s\S]*path: themeparks/_generated/models\.py\n"
        r"\s+if-no-files-found: error",
        regenerate,
    )


def test_spec_drift_opens_the_pr_without_running_repository_code() -> None:
    open_pr = _job(_read("spec-drift.yml"), "open-pr")
    assert "needs: regenerate" in open_pr
    assert "private-key: ${{ secrets.DRIFT_APP_PRIVATE_KEY }}" in open_pr
    assert not re.search(r"\b(pip|python|pytest)\b", open_pr)
    # The only shell in this job: the one-file copy, and the final red exit.
    assert len(re.findall(r"^\s+run:", open_pr, re.M)) == 2
    # Unpacked outside the checkout; exactly one named file is copied in.
    assert re.search(
        r"download-artifact@\S+ # \S+\n[\s\S]*?"
        r"path: \$\{\{ runner\.temp \}\}/spec-drift-generated",
        open_pr,
    )
    assert 'install -m 0644 "$GENERATED/models.py" themeparks/_generated/models.py' in open_pr


def test_spec_drift_still_reports_and_goes_red() -> None:
    open_pr = _job(_read("spec-drift.yml"), "open-pr")
    assert "- regenerate: ${{ needs.regenerate.outputs.regen }}" in open_pr
    assert "if: needs.regenerate.outputs.regen == 'failure'" in open_pr
    assert "if: needs.regenerate.outputs.smoke == 'failure'" in open_pr
    assert "filename: .github/DRIFT_REGEN_FAILURE.md" in open_pr
    assert "filename: .github/SMOKE_FAILURE.md" in open_pr
    assert open_pr.endswith("exit 1\n")
