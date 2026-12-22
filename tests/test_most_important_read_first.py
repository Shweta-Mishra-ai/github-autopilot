"""
When not everything fits, what is read is the most important part.

Three orderings decided what a model was shown or which model was chosen, and
each put the wrong thing first:

- a deleted file outranked an edit, because its deletions counted as churn:
  four large deletions filled the review's four slots and the one file with
  new code in it -- a SQL injection -- was never sent to the model;
- the diff excerpt behind the risk analysis, the PR summary and the
  diff-reading commands dropped the FIRST files in that order when the budget
  was tight, so the largest changes were the ones left out -- and with long
  file names it ran past its own budget;
- model ids compared as text, so `qwen3.9` was chosen over `qwen3.10`.

Each test failed on the code before the fix, except where a docstring says it
guards behaviour that was already right.
"""

import random
import re
from unittest.mock import MagicMock, patch

import pytest

import app.ai.model_catalog as mc
from app.core.confidence import ConfidenceGate
from app.handlers.pull_request.analysis import diff_excerpt_coverage
from app.handlers.pull_request.classify import _review_sort_key
from app.handlers.pull_request.risk import risk_floor

SQLI_LINE = "q = 'SELECT * FROM t WHERE id=' + user_id"


def _deleted(name, n=300):
    body = "".join(f"-old_line_{i} = {i}\n" for i in range(n))
    return {
        "filename": name, "status": "removed", "additions": 0, "deletions": n,
        "patch": f"@@ -1,{n} +0,0 @@\n{body}",
    }


def _edited(name="app/db.py", line=SQLI_LINE):
    return {
        "filename": name, "status": "modified", "additions": 1, "deletions": 1,
        "patch": f"@@ -1,1 +1,1 @@\n-q = None\n+{line}\n",
    }


def _grown(name, n):
    body = "".join(f"+line_{i} = {i}\n" for i in range(n))
    return {
        "filename": name, "status": "modified", "additions": n, "deletions": 0,
        "patch": f"@@ -0,0 +1,{n} @@\n{body}",
    }


def _cfg():
    c = MagicMock()
    c.footer = ""
    c.get.return_value = 4  # max_files_reviewed
    return c


def _review(files):
    """The real review; the fake model records the prompt it was sent."""
    from app.handlers import pull_request as pr_mod

    sent = {}

    def ask(system, user, *a, **k):
        sent["user"] = user
        shown = re.findall(r"### FILE: (.*?)(?: \(|\n)", user)
        answer = [{"file": n, "summary": "Reviewed.", "issues": []} for n in shown]
        return {"files": answer, "confidence": 0.9}, MagicMock()

    with patch.object(pr_mod.router, "ask", side_effect=ask):
        report, _inline = pr_mod._review_code(
            {"head": {"sha": "s"}}, "o/r", 1, files, "t", _cfg(), ConfidenceGate(None), "",
            MagicMock(),
        )
    return sent.get("user", ""), report


class TestADeletedFileGoesLast:

    def test_an_edit_ranks_above_a_larger_deletion(self):
        ranked = sorted([_deleted("app/old.py"), _edited()], key=_review_sort_key, reverse=True)
        assert ranked[0]["filename"] == "app/db.py"

    def test_the_edited_file_reaches_the_model(self):
        files = [_deleted(f"app/legacy_{i}.py") for i in range(4)] + [_edited()]
        prompt, _report = _review(files)
        assert "### FILE: app/db.py" in prompt
        assert SQLI_LINE in prompt

    def test_the_deletion_left_out_is_named(self):
        """Guard (already right): the four slots hold the edit and three
        deletions; the fourth deletion is named, not dropped silently."""
        files = [_deleted(f"app/legacy_{i}.py") for i in range(4)] + [_edited()]
        prompt, report = _review(files)
        left_out = [f["filename"] for f in files if f"### FILE: {f['filename']}" not in prompt]
        assert len(left_out) == 1
        assert "Not reviewed:" in report and f"`{left_out[0]}`" in report

    def test_a_risky_deletion_still_raises_the_risk(self):
        """Guard (already right): going last in the review does not hide what a
        deletion means -- the risk floor reads every file, deleted or not."""
        level, reasons = risk_floor([_deleted("app/core/auth.py"), _edited("app/util.py", "x = 1")])
        assert level == "high", reasons
        level, reasons = risk_floor([_deleted("app/old_helper.py"), _edited("app/util.py", "x = 1")])
        assert level == "medium" and any("deletes" in r for r in reasons), reasons


class TestTheExcerptKeepsTheMostImportant:

    def test_the_largest_changes_are_the_ones_shown(self):
        files = [_grown(f"app/m{i:02d}.py", 10 + i * 10) for i in range(30)]
        excerpt, shown, total = diff_excerpt_coverage(files, 2000)
        shown_names = re.findall(r"### (app/m\d+\.py)", excerpt)
        assert 0 < shown < total == 30
        # The shown files are the largest ones -- every shown file is larger
        # than every file left out.
        sizes = {f["filename"]: f["additions"] for f in files}
        left_out = [f["filename"] for f in files if f["filename"] not in shown_names]
        assert min(sizes[n] for n in shown_names) > max(sizes[n] for n in left_out)

    @pytest.mark.parametrize("n_deleted,budget", [(30, 2000), (30, 4000), (60, 6000)])
    def test_an_edit_is_shown_beside_many_deletions(self, n_deleted, budget):
        """Guard: this passed on the old code only because two wrong orderings
        cancelled out -- deletions ranked first, and the excerpt dropped the
        first files. Fixing the ranking alone made the edit the file dropped."""
        files = [_deleted(f"app/legacy_{i}.py") for i in range(n_deleted)] + [_edited()]
        excerpt, _shown, _total = diff_excerpt_coverage(files, budget)
        assert "### app/db.py" in excerpt
        assert SQLI_LINE in excerpt

    def test_every_file_is_shown_or_counted_and_the_budget_holds(self):
        """Never over budget, and the shown count is exactly the files with a
        diff header. The old code went over budget in 128 of these 500 cases:
        the room kept for the "not shown" note was decided from the diffs'
        minimum alone, without the `### name` headers, so with long names
        files were dropped and the note had no room."""
        rng = random.Random(7)
        for _ in range(500):
            files = []
            for i in range(rng.randint(0, 40)):
                size = rng.randint(1, 3000)
                files.append({
                    "filename": "app/" + "x" * rng.randint(1, 150) + f"{i}.py",
                    "status": rng.choice(["modified", "removed", "added"]),
                    "additions": size, "deletions": 0, "patch": "@@\n" + "+a\n" * (size // 3),
                })
            budget = rng.randint(400, 8000)
            excerpt, shown, total = diff_excerpt_coverage(files, budget)
            assert len(excerpt) <= budget
            assert total == len(files)
            assert shown == excerpt.count("### app/")
            if shown < total:
                assert f"diff not shown for {total - shown} file(s)" in excerpt


class TestANewerVersionWins:

    @pytest.fixture(autouse=True)
    def _clean(self):
        mc.clear_cache()
        mc.clear_substitutions()
        yield
        mc.clear_cache()
        mc.clear_substitutions()

    @staticmethod
    def _served(provider, models):
        return patch.object(mc, "available_models", lambda p, **k: models if p == provider else [])

    def test_qwen_3_10_over_3_9(self):
        with self._served("groq", ["qwen/qwen3.9-32b", "qwen/qwen3.10-32b", "llama-guard-4"]):
            assert mc.best_model("groq", "quality") == "qwen/qwen3.10-32b"

    def test_gemini_2_10_over_2_5(self):
        with self._served("gemini", ["gemini-2.5-flash", "gemini-2.10-flash"]):
            assert mc.best_model("gemini", "quality") == "gemini-2.10-flash"

    def test_ids_of_any_shape_can_be_ordered(self):
        """A property of the new key, which did not exist before: text and
        numbers sit at the same positions in every key, so no two ids ever
        compare a number with text."""
        ids = ["7b-model", "llama-3.3-70b", "llama3-70b", "gpt-oss-120b", "", "x", "3", "a1b2c3"]
        ordered = sorted(ids, key=mc._version_order)
        assert sorted(ordered, key=mc._version_order) == ordered
