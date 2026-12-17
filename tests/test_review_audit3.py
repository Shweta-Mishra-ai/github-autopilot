"""
Audit round 3 of the model review (review.py). Each test failed on the code
before its fix.
"""

from unittest.mock import MagicMock, patch

import pytest

from app.core.confidence import ConfidenceGate
from app.handlers import pull_request as pr_mod
from app.handlers.pull_request import review as rv

PATCH = "@@ -1,2 +1,2 @@\n-x = 0\n+x = 1\n"
FILES = [{"filename": "app/a.py", "patch": PATCH, "status": "modified"}]


def _cfg():
    c = MagicMock()
    c.footer = ""
    c.get.return_value = 4
    return c


def _review(batch, files=FILES):
    with patch.object(pr_mod.router, "ask", return_value=(batch, MagicMock())):
        return pr_mod._review_code(
            {"head": {"sha": "s"}}, "o/r", 1, files, "t", _cfg(), ConfidenceGate(None), "",
            MagicMock(),
        )


@pytest.mark.parametrize("bad", [["app/a.py"], {"name": "app/a.py"}])
def test_one_malformed_file_name_does_not_lose_the_review(bad):
    batch = {"files": [
        {"file": bad, "summary": "x", "issues": []},
        {"file": "app/a.py", "summary": "Sets x to one; nothing else changes.", "issues": []},
    ]}
    md, _inline = _review(batch)
    assert "`app/a.py`" in md


class TestTheSameDefectOnAnotherLineIsAnotherFinding:
    HEADLINE = "**MAJOR** — `requests.get` is called without a timeout."

    def _post(self, existing, new):
        posted = []

        def gh_get(path, token):
            return existing if "page=1" in path else []

        def gh_post(path, token, body):
            posted.append(body)

        with patch.object(rv, "gh_get", side_effect=gh_get), \
             patch.object(rv, "gh_post", side_effect=gh_post):
            left = rv._post_inline_review(
                {"head": {"sha": "s"}}, "o/r", 1, "t", _cfg(), new, MagicMock()
            )
        return posted, left

    def _comment(self, line, code):
        return {"path": "app/a.py", "line": line, "side": "RIGHT", "_code": code,
                "body": self.HEADLINE + "\n\nmore", "_fallback_md": "- fallback"}

    def test_a_second_occurrence_is_posted(self):
        existing = [{"user": {"type": "Bot"}, "path": "app/a.py", "body": self.HEADLINE,
                     "diff_hunk": "@@ -1 +1,2 @@\n+r = requests.get(a)"}]
        posted, _ = self._post(existing, [self._comment(9, "s = requests.get(b)")])
        assert len(posted) == 1 and len(posted[0]["comments"]) == 1
        assert "_code" not in posted[0]["comments"][0]

    def test_the_same_occurrence_moved_down_is_still_skipped(self):
        existing = [{"user": {"type": "Bot"}, "path": "app/a.py", "body": self.HEADLINE,
                     "diff_hunk": "@@ -1 +1,2 @@\n+r = requests.get(a)"}]
        posted, left = self._post(existing, [self._comment(30, "r = requests.get(a)")])
        assert posted == [] and left == ""


def test_finding_key_reads_the_commented_line_from_the_hunk():
    assert rv._commented_code({"diff_hunk": "@@ -1 +1,2 @@\n x = 0\n+y = f(x)\n"}) == "y = f(x)"


def test_fetch_file_quotes_the_path():
    from app.handlers.pull_request.context import fetch_file

    seen = []
    fetch_file("o/r", "a b/x.py?ref=main#", "sha", "t", lambda url, tok: seen.append(url))
    assert seen == ["/repos/o/r/contents/a%20b/x.py%3Fref%3Dmain%23?ref=sha"]
