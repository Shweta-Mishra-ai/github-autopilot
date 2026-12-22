"""
scripts/check_commit_messages.py — every commit a pull request adds follows
Conventional Commits, checked before it reaches main.

The push handler (app/handlers/push.py) lints commits only after they land:
issue #118 listed 73 non-conventional commits already on main, where they
can no longer be reworded without rewriting history. This runs on the pull
request instead, with the same definition (`_is_conventional`), so the two
can never disagree about what passes.

Skipped, because a tool wrote them, not a person:
  - merge commits (more than one parent), and
  - GitHub's revert button: `Revert "<original subject>"`.

Usage:  python scripts/check_commit_messages.py <base>..<head>
Exit 0 when every checked commit passes, 1 otherwise, 2 on a git error.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.handlers.push import CONVENTIONAL_TYPES, _is_conventional  # noqa: E402

_FIELD, _RECORD = "\x1f", "\x1e"


def commits(rev_range: str) -> list[tuple[str, int, str]]:
    """(sha, number of parents, subject) for each commit in `rev_range`."""
    out = subprocess.run(
        ["git", "log", f"--format=%H{_FIELD}%P{_FIELD}%s{_RECORD}", rev_range],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    rows = []
    for record in out.split(_RECORD):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, subject = record.split(_FIELD, 2)
        rows.append((sha, len(parents.split()), subject))
    return rows


def failures(rows: list[tuple[str, int, str]]) -> list[tuple[str, str]]:
    return [
        (sha, subject)
        for sha, parents, subject in rows
        if parents < 2 and not subject.startswith('Revert "') and not _is_conventional(subject)
    ]


def main(argv: list[str]) -> int:
    if len(argv) != 2 or ".." not in argv[1]:
        print(__doc__.strip().split("Usage:")[1].split("\n")[0].strip(), file=sys.stderr)
        return 2
    try:
        rows = commits(argv[1])
    except subprocess.CalledProcessError as e:
        print(f"git log {argv[1]} failed: {e.stderr.strip()}", file=sys.stderr)
        return 2
    bad = failures(rows)
    if not bad:
        print(f"{len(rows)} commit(s) in {argv[1]}: all follow Conventional Commits.")
        return 0
    types = ", ".join(sorted(CONVENTIONAL_TYPES))
    for sha, subject in bad:
        print(f"::error::{sha[:7]} is not a Conventional Commit: {subject}")
    print(
        f"\n{len(bad)} of {len(rows)} commit(s) need rewording before merge.\n"
        f"Format: type(scope): description  — type is one of: {types}.\n"
        "Reword with `git rebase -i` on your branch; main's history is never rewritten."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
