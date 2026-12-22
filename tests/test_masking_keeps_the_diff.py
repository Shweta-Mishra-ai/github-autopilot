"""
tests/test_masking_keeps_the_diff.py

mask_secret_lines() hides credentials before a diff leaves for a model
provider. It must hide ALL of each credential and NOTHING else:

  - It replaced every 16+ character run on a flagged line, so the diff marker
    and the variable name went too: `+PAYMENT_API_TOKEN = "…"` reached the
    model as `[REDACTED] = "[REDACTED]"`. The model called that a syntax error
    ("brackets are illegal in variable names", nightly eval 2026-11-27), and
    grounding — which parses the same masked patch — read the line as
    unchanged code, so the true "hardcoded token" finding was published as
    "about unchanged code, not this PR's change".
  - The scanner reports a value once per diff, and only reported lines were
    masked, so the second line holding the same key was sent as it was.
  - A private key's header line was the reported line; the key itself, on the
    lines after it, was sent in full.
"""

from __future__ import annotations

import base64
import os
import secrets

from app.core.redaction import mask_secret_lines, redact
from app.github.patch_parser import commentable_lines, numbered_patch
from app.handlers.pull_request.grounding import GROUNDED, ground_finding

# Built at run time so no file in this repository holds a credential-shaped
# literal (the repository scans itself).
STRIPE = "sk_" + "live_" + secrets.token_hex(16)
OPENROUTER = "sk-or-v1-" + secrets.token_hex(32)


def _patch(*added: str) -> str:
    body = "\n".join("+" + line for line in added)
    return f"@@ -1,2 +1,{2 + len(added)} @@\n import os\n{body}\n x = 1"


class TestTheCodeAroundASecretSurvives:
    def test_the_added_marker_and_a_long_name_survive(self):
        out = mask_secret_lines(_patch(f'PAYMENT_GATEWAY_API_TOKEN = "{OPENROUTER}"'))
        assert OPENROUTER not in out
        assert '+PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"' in out.split("\n")

    def test_the_numbered_view_keeps_the_name(self):
        shown, _ = numbered_patch(_patch(f'PAYMENT_GATEWAY_API_TOKEN = "{OPENROUTER}"'))
        out = mask_secret_lines(shown)
        assert OPENROUTER not in out
        assert '     2 + | PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"' in out.split("\n")

    def test_a_dict_key_and_the_call_around_it_survive(self):
        line = f'client = Client(api_key="{OPENROUTER}", base_url="https://openrouter.ai/api")'
        out = mask_secret_lines(_patch(line))
        assert OPENROUTER not in out
        assert 'client = Client(api_key="[REDACTED]", base_url="https://openrouter.ai/api")' in out

    def test_a_keyword_secret_masks_the_value_not_the_keyword(self):
        value = "Xk9#pQ2vL7mN4wR8tZ"
        out = mask_secret_lines(_patch(f'db_password = "{value}"'))
        assert value not in out
        assert '+db_password = "[REDACTED]"' in out.split("\n")

    def test_a_connection_string_masks_the_password_only(self):
        out = mask_secret_lines(_patch('DATABASE_URL = "postgres://app:Zq8vN2mL5xR7@db.internal:5432/app"'))
        assert "Zq8vN2mL5xR7" not in out
        assert "postgres://app:[REDACTED]@db.internal:5432/app" in out

    def test_a_line_without_a_secret_is_byte_identical(self):
        patch = _patch("PAYMENT_GATEWAY_RETRY_LIMIT = 5", "def handler(event): return event")
        assert mask_secret_lines(patch) == patch


class TestEveryCopyIsMasked:
    def test_a_key_on_two_lines_is_masked_on_both(self):
        out = mask_secret_lines(_patch(f'STRIPE_KEY = "{STRIPE}"', f'backup = "{STRIPE}"'))
        assert STRIPE not in out
        assert out.count("[REDACTED]") == 2

    def test_a_key_repeated_where_no_pattern_would_find_it(self):
        """Found once beside its keyword; later only as a bare argument."""
        value = "Xk9#pQ2vL7mN4wR8tZ"
        out = mask_secret_lines(_patch(f'db_password = "{value}"', f"connect({value!r})"))
        assert value not in out

    def test_a_private_key_body_is_masked_to_its_end_line(self):
        body = base64.b64encode(os.urandom(150)).decode()
        rows = [body[i : i + 64] for i in range(0, len(body), 64)]
        patch = _patch(
            "KEY = '''-----BEGIN RSA PRIVATE KEY-----",
            *rows,
            "-----END RSA PRIVATE KEY-----'''",
            "AFTER_THE_KEY = 1",
        )
        out = mask_secret_lines(patch)
        assert not [row for row in rows if row in out], out
        # What the line is stays readable; what follows the block is untouched.
        assert "-----BEGIN RSA PRIVATE KEY-----" in out
        assert "-----END RSA PRIVATE KEY-----" in out
        assert "+AFTER_THE_KEY = 1" in out.split("\n")

    def test_a_private_key_on_one_line_is_masked(self):
        body = base64.b64encode(os.urandom(120)).decode()
        line = f'KEY = "-----BEGIN PRIVATE KEY-----\\n{body}\\n-----END PRIVATE KEY-----"'
        out = mask_secret_lines(_patch(line))
        assert body not in out and "-----BEGIN PRIVATE KEY-----" in out


class TestGroundingAgreesWithTheModel:
    def test_a_finding_on_a_masked_line_is_grounded_on_the_added_line(self):
        patch = _patch(f'PAYMENT_GATEWAY_API_TOKEN = "{OPENROUTER}"')
        assert commentable_lines(mask_secret_lines(patch))[2] == (
            'PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"',
            True,
        )
        finding = {"line": "2", "code": 'PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"'}
        assert ground_finding(finding, patch) == (GROUNDED, 2)


def test_a_hardcoded_key_under_a_long_name_is_reported_on_its_line():
    """End to end through the PR handler. The same flow with OPENROUTER_KEY
    (tests/test_secrets_round4.py) passed only because that name is 14
    characters: from 15 on, the mask took the "+" with it and the finding was
    published as "about unchanged code"."""
    from unittest.mock import MagicMock, patch

    import app.handlers.pull_request as prh
    from app.ai.router import router as real_router
    from app.core.config import Config

    files = [{
        "filename": "app/cfg.py", "status": "modified", "additions": 1, "deletions": 0,
        "patch": f'@@ -1,1 +1,2 @@\n import os\n+PAYMENT_GATEWAY_API_TOKEN = "{OPENROUTER}"\n',
    }]
    sent, inline, bodies = [], [], []

    def ask(system, user, **kw):
        shown = real_router._sanitize(user, 100_000)
        sent.append(shown)
        return {
            "type": "security", "risk_level": "high", "risk_reason": "key committed",
            "summary": "Adds a key.", "review_focus": [], "confidence": 0.9, "has_gaps": False,
            "files": [{"file": "app/cfg.py", "summary": "Hardcoded key.", "issues": [{
                "severity": "critical", "line": "2",
                "code": 'PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"',
                "issue": "Hardcoded API key",
                "fix": 'PAYMENT_GATEWAY_API_TOKEN = os.environ["PAYMENT_GATEWAY_API_TOKEN"]',
            }]}],
        }, MagicMock(total_tokens=0)

    with patch.object(prh, "get_installation_token", return_value="t"), \
         patch.object(prh, "load_config", return_value=Config({})), \
         patch.object(prh, "gh_get", return_value={"archived": False}), \
         patch("app.github.helpers.pr_files", return_value=files), \
         patch("app.ai.gatekeeper.is_substantive", return_value=(True, "")), \
         patch("app.ai.router.router.ask", side_effect=ask), \
         patch("app.ai.router.router.ask_text", return_value=("Adds a key.", MagicMock())), \
         patch("app.handlers.pull_request.review._posted_findings", return_value=set()), \
         patch.object(prh, "_post_inline_review",
                      side_effect=lambda *a, **k: inline.extend(a[5]) or ""), \
         patch("app.handlers.pull_request.gaps._in_repository_tests", return_value=False), \
         patch.object(prh, "update_sticky_if_present",
                      side_effect=lambda *a: bodies.append(a[4]) or {"id": 1}), \
         patch.object(prh, "upsert_sticky", side_effect=lambda *a: bodies.append(a[4]) or {"id": 1}):
        prh.handle({
            "action": "synchronize", "repository": {"full_name": "o/r"}, "installation": {"id": 1},
            "pull_request": {"number": 7, "title": "cfg", "body": "", "user": {"login": "dev"},
                             "head": {"sha": "abc"}, "base": {"ref": "main"}},
        })
    review_prompts = [u for u in sent if "Review each changed file" in u]
    assert review_prompts and all(OPENROUTER not in u for u in sent)
    assert '2 + | PAYMENT_GATEWAY_API_TOKEN = "[REDACTED]"' in review_prompts[0]
    assert any("Hardcoded API key" in c["body"] and c["line"] == 2 for c in inline), bodies
    assert not any("about unchanged code" in b for b in bodies)


class TestTheReviewPromptExplainsItself:
    """Standing instructions go in the SYSTEM prompt: in the user prompt they
    took the diffs' room and pushed a four-file PR's fourth file out."""

    def _system(self):
        import contextlib
        from unittest.mock import MagicMock, patch

        import app.handlers.pull_request as pr_mod
        from app.core.config import Config
        from app.core.confidence import ConfidenceGate
        from app.handlers.pull_request.errors import SectionUnavailable

        sent = []
        files = [{"filename": "app/x.py", "status": "modified", "patch": "@@ -1 +1,2 @@\n a\n+b = 1\n"}]
        with patch.object(pr_mod.router, "ask",
                          side_effect=lambda s, u, **k: (sent.append(s), ({"files": []}, MagicMock()))[1]), \
             contextlib.suppress(SectionUnavailable):
            pr_mod._review_code({"head": {"sha": "s"}}, "o/r", 1, files, "t", Config({}),
                                ConfidenceGate(None), "", MagicMock())
        return sent[0]

    def test_it_says_what_the_mask_means(self):
        assert '`X = "[REDACTED]"` is a credential hardcoded in the code' in self._system()

    def test_it_defines_each_severity(self):
        system = self._system()
        for word in ("critical:", "major:", "minor:"):
            assert word in system
        assert "at most minor" in system

    def test_the_router_sends_it_unchanged(self):
        """The router masks and injection-filters the system prompt too; neither
        may touch these instructions."""
        from app.ai.router import router as real_router
        from app.ai.routing_policy import MAX_SYSTEM_CHARS
        from app.handlers.pull_request.review import _REVIEW_SYSTEM

        assert real_router._sanitize(_REVIEW_SYSTEM, MAX_SYSTEM_CHARS) == _REVIEW_SYSTEM


class TestMemoryRedactionToo:
    def test_a_repeated_key_is_masked_in_memory_text(self):
        """On two lines: only the first was reported, so only it was masked."""
        out = redact(f"rotated {STRIPE} today.\nThe old {STRIPE} is revoked.")
        assert STRIPE not in out and "is revoked" in out

    def test_a_long_name_in_memory_text_survives(self):
        out = redact(f'PAYMENT_GATEWAY_API_TOKEN = "{OPENROUTER}" was committed in PR 12')
        assert OPENROUTER not in out and "PAYMENT_GATEWAY_API_TOKEN" in out
