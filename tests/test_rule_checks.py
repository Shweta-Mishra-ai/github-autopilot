"""
tests/test_rule_checks.py — deterministic checks on a PR's added Python lines.

The planted `requests.post(...)` without a timeout went unreported by the
review model on 5 of 7 nightly evals. These rules must find that class every
time, and — since they publish without a model's judgement — say nothing
whenever they cannot see the whole call.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.core.confidence import ConfidenceGate
from app.handlers import pull_request as pr_mod
from app.handlers.pull_request.errors import SectionUnavailable
from app.handlers.pull_request.rule_checks import already_reported, check_patch


def _patch(*added: str, context_after: str = "x = 1") -> str:
    body = "\n".join("+" + line for line in added)
    return f"@@ -8,2 +8,{2 + len(added)} @@ def notify(url, payload):\n     headers = {{}}\n{body}\n {context_after}"


def _rules(patch: str, filename: str = "app/integrations/webhook.py") -> list[tuple[str, int]]:
    return [(f.rule, f.line) for f in check_patch(filename, patch)]


class TestMissingTimeout:
    def test_the_nightly_eval_case(self):
        """evals/cases/review_cases.json: review-request-without-timeout."""
        patch = (
            "@@ -8,3 +8,4 @@ def notify(url, payload):\n"
            '     headers = {"Content-Type": "application/json"}\n'
            "+    return requests.post(url, json=payload, headers=headers)\n"
        )
        [finding] = check_patch("app/integrations/webhook.py", patch)
        assert (finding.rule, finding.line, finding.severity) == ("http-call-without-timeout", 9, "major")
        assert "requests.post" in finding.issue and "timeout" in finding.fix

    @pytest.mark.parametrize("verb", ["get", "post", "put", "patch", "delete", "head", "options"])
    def test_every_verb(self, verb):
        assert _rules(_patch(f"r = requests.{verb}(url)")) == [("http-call-without-timeout", 9)]

    def test_requests_request(self):
        assert _rules(_patch('r = requests.request("GET", url)')) == [("http-call-without-timeout", 9)]

    def test_a_timeout_on_a_later_line_of_the_call_counts(self):
        patch = _patch("r = requests.post(", "    url,", "    json=payload,", "    timeout=5,", ")")
        assert _rules(patch) == []

    def test_a_call_split_over_lines_without_a_timeout(self):
        patch = _patch("r = requests.post(", "    url,", "    json=payload,", ")")
        assert _rules(patch) == [("http-call-without-timeout", 9)]

    def test_timeout_in_a_string_is_not_a_timeout(self):
        assert _rules(_patch('r = requests.get("https://x.test/?timeout=5")')) == [
            ("http-call-without-timeout", 9)
        ]

    def test_kwargs_may_carry_a_timeout_so_say_nothing(self):
        assert _rules(_patch("r = requests.get(url, **opts)")) == []

    def test_two_calls_on_two_lines(self):
        patch = _patch("a = requests.get(u1)", "b = requests.get(u2, timeout=3)", "c = requests.get(u3)")
        assert _rules(patch) == [("http-call-without-timeout", 9), ("http-call-without-timeout", 11)]


class TestSilence:
    def test_unchanged_code_is_not_reported(self):
        patch = "@@ -1,2 +1,3 @@\n r = requests.get(url)\n+x = 1\n y = 2"
        assert _rules(patch) == []

    def test_removed_code_is_not_reported(self):
        patch = "@@ -1,2 +1,1 @@\n-r = requests.get(url)\n y = 2"
        assert _rules(patch) == []

    def test_not_python(self):
        assert _rules(_patch("r = requests.get(url)"), filename="docs/usage.md") == []

    def test_a_session_or_dict_get_is_not_guessed_at(self):
        assert _rules(_patch("r = session.get(url)", "v = cfg.get('k')", "w = my_requests.get(url)")) == []

    def test_a_commented_out_call(self):
        assert _rules(_patch("# r = requests.get(url)")) == []

    def test_a_call_that_does_not_close_in_the_diff(self):
        """The rest of the call is outside the hunk: unknown, so silent."""
        patch = "@@ -1,1 +1,2 @@\n a = 1\n+r = requests.post(\n"
        assert _rules(patch) == []

    def test_a_call_cannot_continue_into_a_later_hunk(self):
        patch = (
            "@@ -1,1 +1,2 @@\n a = 1\n+r = requests.post(url,\n"
            "@@ -40,1 +41,1 @@\n timeout=5)\n"
        )
        assert _rules(patch) == []


class TestTlsVerification:
    def test_verify_false(self):
        [finding] = check_patch("app/x.py", _patch("r = requests.get(url, timeout=5, verify=False)"))
        assert (finding.rule, finding.severity) == ("tls-verification-disabled", "critical")

    def test_httpx_client(self):
        assert _rules(_patch("c = httpx.Client(verify=False)")) == [("tls-verification-disabled", 9)]

    def test_verify_with_a_ca_bundle_is_fine(self):
        assert _rules(_patch('r = requests.get(url, timeout=5, verify="/etc/ca.pem")')) == []


class TestDeduplicationWithTheModel:
    def test_a_model_finding_naming_the_same_defect_on_the_line(self):
        [finding] = check_patch("app/x.py", _patch("r = requests.get(url)"))
        assert already_reported(finding, [{"line": "9", "issue": "No timeout: the call can hang"}])

    def test_a_different_defect_on_the_line_is_not_the_same(self):
        [finding] = check_patch("app/x.py", _patch("r = requests.get(url)"))
        assert not already_reported(finding, [{"line": "9", "issue": "url is user-controlled (SSRF)"}])

    def test_the_same_words_on_another_line_do_not_count(self):
        [finding] = check_patch("app/x.py", _patch("r = requests.get(url)"))
        assert not already_reported(finding, [{"line": "12", "issue": "missing timeout"}])


# ── In the review ────────────────────────────────────────────────────────────

_HTTP = (
    "@@ -8,3 +8,4 @@ def notify(url, payload):\n"
    '     headers = {"Content-Type": "application/json"}\n'
    "+    return requests.post(url, json=payload, headers=headers)\n"
)
_FILES = [{"filename": "app/integrations/webhook.py", "patch": _HTTP, "status": "modified"}]


def _cfg():
    c = MagicMock()
    c.footer = ""
    c.get.return_value = 4
    return c


def _review(batch, gate=None, files=_FILES):
    with patch.object(pr_mod.router, "ask", return_value=(batch, MagicMock())):
        return pr_mod._review_code(
            {"head": {"sha": "s"}}, "o/r", 1, files, "t", _cfg(),
            gate or ConfidenceGate(None), "", MagicMock(),
        )


def _clean(name="app/integrations/webhook.py"):
    return {"file": name, "summary": "Posts the payload.", "issues": []}


class TestInTheReview:
    def test_the_model_saying_nothing_does_not_hide_the_rule(self):
        md, inline = _review({"files": [_clean()]})
        [c] = inline
        assert (c["path"], c["line"]) == ("app/integrations/webhook.py", 9)
        assert "without a timeout" in c["body"] and "rule-based check, not the model" in c["body"]
        assert "1 major" in md and "No issues found" not in md

    def test_a_model_finding_of_the_same_defect_is_not_posted_twice(self):
        model = {
            "file": "app/integrations/webhook.py", "summary": "s",
            "issues": [{
                "severity": "major", "line": "9",
                "code": "    return requests.post(url, json=payload, headers=headers)",
                "issue": "No timeout: the request can hang forever", "fix": "add timeout=10",
            }],
        }
        _md, inline = _review({"files": [model]})
        assert len(inline) == 1 and "rule-based" not in inline[0]["body"]

    def test_a_demoted_model_review_does_not_demote_the_rule(self):
        gate = MagicMock()
        gate.evaluate.return_value = {"auto_apply": False, "confidence_score": 0.3}
        _md, inline = _review({"files": [_clean()]}, gate=gate)
        assert len(inline) == 1 and "rule-based check" in inline[0]["body"]

    def test_the_rule_raises_the_risk(self):
        with patch("app.core.guardrails.raise_pr_risk", return_value=True) as raised:
            md, _ = _review({"files": [_clean()]})
        raised.assert_called_once()
        assert "Risk raised to HIGH" in md

    def test_a_file_the_model_did_not_answer_still_gets_its_rule_findings(self):
        other = {"filename": "app/other.py", "patch": "@@ -1 +1,2 @@\n a = 1\n+b = 2\n", "status": "modified"}
        md, inline = _review({"files": [_clean("app/other.py")]}, files=[*_FILES, other])
        assert [c["path"] for c in inline] == ["app/integrations/webhook.py"]
        assert "rule-based checks only" in md and "the model did NOT review" in md

    def test_no_model_answer_at_all_is_still_a_failed_section(self):
        """Rules must not turn a failed model review into a passing section:
        the pipeline retries failed sections, and would then never retry."""
        with pytest.raises(SectionUnavailable):
            _review({"files": [{"file": "invented.py", "summary": "x", "issues": []}]})


class TestStringsAndCommentsAreNotCode:
    """The rules read code only. Text that mentions a call is not a call."""

    @staticmethod
    def _found(*added: str) -> list[tuple[str, int]]:
        body = "".join(f"+{line}\n" for line in added)
        return [
            (f.rule, f.line) for f in check_patch("a.py", f"@@ -0,0 +1,{len(added)} @@\n{body}")
        ]

    def test_call_in_a_docstring_example_is_not_reported(self):
        assert (
            self._found(
                "def fetch(url):",
                '    """Fetch a page.',
                "",
                "        requests.get(url)",
                '    """',
                "    return fetch_page(url)",
            )
            == []
        )

    def test_call_in_a_string_is_not_reported(self):
        assert self._found('HELP = "call requests.get(url) with a timeout"') == []
        assert self._found("HELP = 'pass verify=False to requests.get(u)'") == []

    def test_call_in_a_comment_is_not_reported(self):
        assert self._found("x = 1  # requests.get(url) would hang here") == []

    def test_hash_inside_a_string_does_not_hide_a_later_call(self):
        assert self._found('sep = "#"; r = requests.get(url)') == [("http-call-without-timeout", 1)]

    def test_timeout_inside_a_url_is_not_a_timeout_argument(self):
        assert self._found('r = requests.get("https://h/?timeout=3")') == [
            ("http-call-without-timeout", 1)
        ]

    def test_code_after_a_closing_docstring_is_still_checked(self):
        assert self._found('x = """a', "requests.get(u) is text", '"""; requests.get(v)') == [
            ("http-call-without-timeout", 3)
        ]

    def test_prefixed_strings_are_text_too(self):
        assert self._found("msg = f'requests.get({u})'", "raw = rb'requests.get(u)'") == []
