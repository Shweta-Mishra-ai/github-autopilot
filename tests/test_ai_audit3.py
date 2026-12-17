"""
Audit round 3 of app/ai. Each test failed on the code before its fix.
"""

from unittest.mock import MagicMock, patch

from app.ai.validator import prompt_examples, strip_copied_examples
from app.core.sanitizer import wrap_user_content

TEMPLATE = """Return JSON:
{"severity": "critical|major|minor", "issue": "what is wrong"}"""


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
    with (
        patch.object(R.router, "_select_provider", return_value=R.router._groq_70b),
        patch.object(R.router, "_call_provider", return_value=meta),
        patch("app.core.guardrails.raise_pr_risk", return_value=True) as raised,
    ):
        md, _ = pr_mod._review_code(
            {"head": {"sha": "s"}},
            "o/r",
            1,
            files,
            "t",
            cfg,
            ConfidenceGate(None),
            "",
            MagicMock(),
        )
    assert "1 critical" in md
    assert raised.called


class TestGatekeeperJudgesOnlyWhatItSaw:
    def _ask(self, files, verdict="TRIVIAL"):
        from app.ai import gatekeeper as gk

        provider = MagicMock()
        provider.call_raw.return_value = MagicMock(text=verdict)
        with (
            patch.object(gk, "enabled", return_value=True),
            patch("app.ai.providers.ollama.OllamaProvider", return_value=provider),
        ):
            return gk.is_substantive(files, "t"), provider.call_raw.called

    def test_logic_past_what_the_model_was_shown_is_not_skipped(self):
        # Four doc patches of 590 characters leave 140 of the 2,500; the logic
        # change is longer than that, so the model saw only its start.
        docs = [
            {"filename": f"docs/{i}.md", "patch": "@@ -1 +1 @@\n-a\n+b\n" + "x" * 572}
            for i in range(4)
        ]
        logic = {
            "filename": "app/auth.py",
            "patch": "@@ -1,9 +1,9 @@\n" + " ctx = 1\n" * 20 + "-return check(u)\n+return True",
        }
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
        (substantive, _), asked = self._ask(
            [{"filename": "README.md", "patch": "@@ -1 +1 @@\n-teh\n+the"}]
        )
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


# ── Gemini: a content block is not an outage; split answers are whole ─────────


def _gemini_reply(payload):
    from unittest.mock import MagicMock

    m = MagicMock()
    m.status_code = 200
    m.json.return_value = payload
    m.raise_for_status = lambda: None
    return m


def _call_gemini(payload, monkeypatch):
    from unittest.mock import patch

    from app.ai.circuit_breaker import get_breaker
    from app.ai.providers.gemini import GeminiProvider

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    breaker = get_breaker("gemini")
    breaker.record_success()
    with patch("app.ai.providers.gemini.http_requests.post", return_value=_gemini_reply(payload)):
        resp = GeminiProvider().call_raw("sys", "user", 100, 0.1, 5)
    return resp, breaker


class TestGeminiResponses:
    def test_a_safety_block_does_not_charge_the_breaker(self, monkeypatch):
        payload = {"candidates": [{"finishReason": "SAFETY", "safetyRatings": []}]}
        for _ in range(3):
            resp, breaker = _call_gemini(payload, monkeypatch)
            assert resp.error and "blocked" in resp.error and "SAFETY" in resp.error
        assert breaker._failures == 0
        assert breaker.is_available()

    def test_a_blocked_prompt_is_reported_as_blocked(self, monkeypatch):
        resp, breaker = _call_gemini({"promptFeedback": {"blockReason": "OTHER"}}, monkeypatch)
        assert "blocked" in resp.error and "OTHER" in resp.error
        assert breaker._failures == 0

    def test_an_answer_split_across_parts_is_returned_whole(self, monkeypatch):
        payload = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "planning...", "thought": True},
                            {"text": '{"a": '},
                            {"text": "1}"},
                        ]
                    },
                }
            ]
        }
        resp, _ = _call_gemini(payload, monkeypatch)
        assert resp.error is None
        assert resp.text == '{"a": 1}'

    def test_a_reply_with_no_text_is_still_a_malformed_response(self, monkeypatch):
        payload = {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]}
        resp, breaker = _call_gemini(payload, monkeypatch)
        assert resp.error and "Unexpected response format" in resp.error
        assert breaker._failures == 1


# ── Ollama: a missing model is configuration, not an outage ───────────────────


class TestOllamaConfiguration:
    def _call(self, monkeypatch, status, body):
        from unittest.mock import MagicMock, patch

        from app.ai.circuit_breaker import get_breaker
        from app.ai.providers.ollama import OllamaProvider

        monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
        reply = MagicMock()
        reply.status_code = status
        reply.json.return_value = body

        def boom():
            raise RuntimeError(f"{status} Client Error")

        reply.raise_for_status = boom
        breaker = get_breaker("ollama")
        breaker.record_success()
        with patch("app.ai.providers.ollama.http_requests.post", return_value=reply):
            resp = OllamaProvider(min_timeout=0).call_raw("s", "u", 50, 0.1, 5)
        return resp, breaker

    def test_a_model_that_was_never_pulled_does_not_open_the_circuit(self, monkeypatch):
        from app.ai.providers.base import CONFIG_ERROR_PREFIX

        for _ in range(3):
            resp, breaker = self._call(
                monkeypatch, 404, {"error": "model 'llama9:70b' not found, try pulling it first"}
            )
        assert resp.error.startswith(CONFIG_ERROR_PREFIX)
        assert "does not serve the model" in resp.error
        assert breaker._failures == 0
        assert breaker.is_available()

    def test_the_model_is_read_per_call_not_at_import(self, monkeypatch):
        from app.ai.providers.ollama import OllamaProvider

        provider = OllamaProvider()
        monkeypatch.setenv("OLLAMA_MODEL", "qwen-local:7b")
        assert provider.model_name == "qwen-local:7b"
        assert OllamaProvider("pinned:1b").model_name == "pinned:1b"


def test_budget_names_the_substituted_model_not_the_retired_one():
    from app.ai import model_catalog
    from app.ai.metrics import _model_labels
    from app.ai.providers.gemini import gemini_model

    model_catalog.clear_substitutions()
    try:
        with model_catalog._sub_lock:
            model_catalog._substitutions["gemini"] = {
                "from": gemini_model(),
                "to": "gemini-next-flash",
                "provider": "gemini",
                "at": 0,
            }
        label = _model_labels()["gemini"]
        assert "gemini-next-flash" in label and f"substituted for {gemini_model()}" in label
    finally:
        model_catalog.clear_substitutions()
