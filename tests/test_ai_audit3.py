"""
Audit round 3 of app/ai. Each test failed on the code before its fix.
"""

from unittest.mock import MagicMock, patch

from app.ai.validator import prompt_examples, strip_copied_examples
from app.core.sanitizer import wrap_user_content

TEMPLATE = '''Return JSON:
{"severity": "critical|major|minor", "issue": "what is wrong"}'''


class TestExamplesComeFromTheTemplateOnly:
    def test_the_diff_does_not_supply_examples(self):
        diff = wrap_user_content('+RULE = {"severity": "critical", "file": "app/a.py"}', "DIFF")
        examples = prompt_examples(diff + "\n" + TEMPLATE)
        assert "critical" not in examples.get("severity", set())
        assert "file" not in examples

    def test_a_copied_template_value_is_still_removed(self):
        answer, removed = strip_copied_examples({"issue": "What is wrong."}, TEMPLATE)
        assert answer == {} and removed == ["issue"]

    def test_a_real_severity_survives_a_diff_that_spells_it(self):
        prompt = wrap_user_content('+X = {"severity": "critical"}', "DIFF") + "\n" + TEMPLATE
        answer, removed = strip_copied_examples({"severity": "critical"}, prompt)
        assert answer == {"severity": "critical"} and removed == []


def test_review_of_a_diff_spelling_a_severity_keeps_the_critical_finding():
    from app.ai import router as R
    from app.ai.providers.base import LLMResponse
    from app.core.confidence import ConfidenceGate
    from app.handlers import pull_request as pr_mod

    patch_ = (
        '@@ -1,2 +1,3 @@\n-x = 0\n+RULE = {"severity": "critical", "id": 1}\n'
        '+q = "SELECT * FROM t WHERE id=" + uid\n'
    )
    files = [{"filename": "app/a.py", "patch": patch_, "status": "modified"}]
    cfg = MagicMock()
    cfg.footer = ""
    cfg.get.return_value = 4
    answer = (
        '{"files":[{"file":"app/a.py","summary":"Builds SQL from request input.",'
        '"issues":[{"severity":"critical","line":"3",'
        '"code":"q = \\"SELECT * FROM t WHERE id=\\" + uid",'
        '"issue":"SQL injection via concatenation","fix":"use params"}]}],"confidence":0.9}'
    )
    meta = LLMResponse(text=answer, provider="groq", model="m", provider_key="groq_70b")
    with patch.object(R.router, "_select_provider", return_value=R.router._groq_70b), \
         patch.object(R.router, "_call_provider", return_value=meta), \
         patch("app.core.guardrails.raise_pr_risk", return_value=True) as raised:
        md, _ = pr_mod._review_code(
            {"head": {"sha": "s"}}, "o/r", 1, files, "t", cfg, ConfidenceGate(None), "",
            MagicMock(),
        )
    assert "1 critical" in md
    assert raised.called


class TestGatekeeperJudgesOnlyWhatItSaw:
    def _ask(self, files, verdict="TRIVIAL"):
        from app.ai import gatekeeper as gk

        provider = MagicMock()
        provider.call_raw.return_value = MagicMock(text=verdict)
        with patch.object(gk, "enabled", return_value=True), \
             patch("app.ai.providers.ollama.OllamaProvider", return_value=provider):
            return gk.is_substantive(files, "t"), provider.call_raw.called

    def test_logic_past_what_the_model_was_shown_is_not_skipped(self):
        # Four doc patches of 590 characters leave 140 of the 2,500; the logic
        # change is longer than that, so the model saw only its start.
        docs = [{"filename": f"docs/{i}.md", "patch": "@@ -1 +1 @@\n-a\n+b\n" + "x" * 572}
                for i in range(4)]
        logic = {"filename": "app/auth.py",
                 "patch": "@@ -1,9 +1,9 @@\n" + " ctx = 1\n" * 20 + "-return check(u)\n+return True"}
        (substantive, reason), asked = self._ask([*docs, logic])
        assert substantive and not asked

    def test_more_files_than_listed_is_not_skipped(self):
        files = [{"filename": f"d{i}.md", "patch": "@@ -1 +1 @@\n-a\n+b"} for i in range(13)]
        (substantive, _), _asked = self._ask(files)
        assert substantive

    def test_a_file_without_a_patch_is_not_skipped(self):
        (substantive, _), _ = self._ask([{"filename": "app/big.py", "patch": ""}])
        assert substantive

    def test_a_small_whole_change_can_still_be_skipped(self):
        (substantive, _), asked = self._ask([{"filename": "README.md", "patch": "@@ -1 +1 @@\n-teh\n+the"}])
        assert asked and not substantive


class TestDegradedSaysWhy:
    def _run(self, exc):
        from app.ai import guarded as g
        from app.ai.router import router

        with patch.object(router, "ask", side_effect=exc):
            payload, _ = g.guarded_ask("s", "u", task="standard")
        return payload, g.degraded_comment(payload, "fix")

    def test_a_spent_budget_is_not_a_parse_failure(self):
        from app.core.guardrails import AIBudgetExceeded

        payload, text = self._run(AIBudgetExceeded("Today's AI budget for o/r is spent."))
        assert payload["_reason"] == "budget"
        assert "could not be parsed" not in text and "budget" in text

    def test_rejected_input_says_so(self):
        from app.core.sanitizer import InjectionRejected

        payload, text = self._run(InjectionRejected("critical"))
        assert payload["_reason"] == "input_rejected"
        assert "prompt-injection" in text and "could not be parsed" not in text
