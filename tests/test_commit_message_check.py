"""tests/test_commit_message_check.py — the pull-request commit check."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_commit_messages.py"
_spec = importlib.util.spec_from_file_location("check_commit_messages", _PATH)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def _row(subject: str, parents: int = 1) -> tuple[str, int, str]:
    return ("a" * 40, parents, subject)


class TestWhatFails:
    @pytest.mark.parametrize(
        "subject",
        [
            "Fix security scans that reported unchecked results as clean",  # from #118
            "fix:no space after the colon",
            "fixed: a past-tense type",
            "feature(review): an unknown type",
            "",
        ],
    )
    def test_not_conventional(self, subject):
        assert check.failures([_row(subject)]) == [("a" * 40, subject)]

    @pytest.mark.parametrize(
        "subject",
        [
            "fix(redaction): mask exactly the credential",
            "feat!: drop the v6 config keys",
            "test: a dedup-TTL test that could not fail",
            "chore: regenerate README stats and codebase map",
        ],
    )
    def test_conventional(self, subject):
        assert check.failures([_row(subject)]) == []


class TestWhatIsSkipped:
    def test_a_merge_commit(self):
        assert check.failures([_row("Merge pull request #119 from o/branch", parents=2)]) == []

    def test_githubs_revert_button(self):
        assert check.failures([_row('Revert "fix(pr): keep the report current"')]) == []

    def test_a_single_parent_commit_named_like_a_merge_is_not_skipped(self):
        """`git merge --squash` leaves one parent: a person wrote that subject."""
        assert check.failures([_row("Merge the review fixes onto main")]) != []


def test_it_uses_the_push_handlers_own_definition():
    """One definition: the push handler's issue and this check cannot disagree.

    Compared by where the function is defined, not by identity: test_push.py
    reloads app.handlers.push, which makes new objects of the same code (an
    `is` check here failed under pytest-randomly seed 55)."""
    from app.handlers import push

    fn = check._is_conventional
    assert (fn.__module__, fn.__qualname__) == ("app.handlers.push", "_is_conventional")
    assert check.CONVENTIONAL_TYPES == push.CONVENTIONAL_TYPES


def test_it_reads_subjects_and_parents_from_git(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    git("commit", "-q", "--allow-empty", "-m", "chore: root")
    git("commit", "-q", "--allow-empty", "-m", "fix: a | pipe and a: colon\n\nbody text")
    git("commit", "-q", "--allow-empty", "-m", "Updated stuff")
    monkeypatch.chdir(tmp_path)
    rows = check.commits("HEAD~2..HEAD")
    assert [(p, s) for _sha, p, s in rows] == [(1, "Updated stuff"), (1, "fix: a | pipe and a: colon")]
    assert [s for _sha, s in check.failures(rows)] == ["Updated stuff"]
