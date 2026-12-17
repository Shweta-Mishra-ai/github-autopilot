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
