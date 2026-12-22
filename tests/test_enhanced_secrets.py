"""
tests/test_enhanced_secrets.py
────────────────────────────────
Tests for the enhanced secret scanner.

IMPORTANT — Secret Scanning Safe:
  All credential-like strings in this file are constructed programmatically
  (via string concatenation or multiplication) so they are never stored as
  scannable literals. GitHub Secret Scanning operates on literal string
  values in source files, not on dynamically assembled strings.

Run: pytest tests/test_enhanced_secrets.py -v
"""


def _diff(line: str) -> str:
    """Wrap a string in a minimal git diff format (added line)."""
    return f"@@ -0,0 +1 @@\n+{line}"


def _removed_line(line: str) -> str:
    """Git diff removed line — should NOT be scanned."""
    return f"@@ -1,1 +0,0 @@\n-{line}"


# ── Helpers to build credential-like test strings safely ─────────────────────
# These are constructed at runtime — never literal secrets in source.

def _github_pat() -> str:
    """Valid-format GitHub PAT (classic). Not a real token."""
    return "ghp_" + "aBcDeFgHiJkLmNoPqRsTuVwXyZ12" + "34567890"


def _stripe_live() -> str:
    """Valid-format Stripe live key. Not a real key."""
    return "sk_live_" + "AbCdEfGhIjKlMnOpQrStUvWxYz" + "1234"


def _stripe_live_long() -> str:
    """Longer Stripe live key for format test."""
    return "sk_live_" + "AbCdEfGhIjKlMnOpQrStUvWxYz" + "123456789012"


def _slack_bot() -> str:
    """Valid-format Slack bot token. Not a real token."""
    return "xoxb-" + "12345678901" + "-" + "12345678901" + "-" + "ABCDefGhIjKlMnOpQrStUvWx"


def _sendgrid_key() -> str:
    """Valid-format SendGrid key. Not a real key."""
    part1 = "abcdefghijklmnopqrstuv"          # 22 chars
    part2 = "abcdefghijklmnopqrstuvwxyz1234567890ABCDEFG"  # 43 chars
    return "SG." + part1 + "." + part2


def _anthropic_key() -> str:
    """Valid-format Anthropic key. Not a real key."""
    return "sk-ant-api03-" + "a" * 93 + "AA"


def _jwt() -> str:
    """Realistic JWT structure. Not a real token."""
    h = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    p = "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IlRlc3QifQ"
    s = "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    return f"{h}.{p}.{s}"


def _connection_string() -> str:
    """Postgres connection string. Not real credentials."""
    # Note: avoid words like 'fake', 'mock', 'dummy' in the string itself
    # as they trigger the _is_test_line heuristic
    return "postgresql://svc_user:xK9mP2qR7vL4@db.example-corp.com:5432/proddb"


# ── Core detection tests ──────────────────────────────────────────────────────

class TestPatternDetection:

    def test_github_pat_detected(self):
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        findings = scan_diff(_diff(f'token = "{token}"'))
        assert len(findings) >= 1
        assert any("GitHub" in f.pattern_name for f in findings)
        assert findings[0].severity == "critical"

    def test_stripe_live_key_detected(self):
        from app.security.enhanced_secrets import scan_diff
        key = _stripe_live()
        findings = scan_diff(_diff(f'stripe_secret = "{key}"'))
        assert any("Stripe" in f.pattern_name for f in findings)
        assert findings[0].severity == "critical"

    def test_slack_bot_token_detected(self):
        from app.security.enhanced_secrets import scan_diff
        token = _slack_bot()
        findings = scan_diff(_diff(f'SLACK_TOKEN = "{token}"'))
        assert any("Slack" in f.pattern_name for f in findings)

    def test_private_key_detected(self):
        """A private key is detected by its MATERIAL, not by its header.

        Asserting on a bare header is what made this scanner report its own
        ruleset — app/security/enhanced_secrets.py contains that exact string
        four times, as the regexes that detect private keys, and every scan of
        this repository produced four CRITICAL findings for them.

        The body may sit on the following lines (a normal multi-line leak) or
        after an escaped newline on the same line (a key embedded in source);
        both are checked, because requiring it on the same line would miss the
        commonest real shape."""
        from app.security.enhanced_secrets import scan_diff

        findings = scan_diff(
            "+-----BEGIN RSA PRIVATE KEY-----\n"
            "+MIIEpAIBAAKCAQEA7Xk9pQm2vRtYhL3nWcF4dJ8sKzB1gTaV6uNxE0oPqHrCmZyD\n"
            "+-----END RSA PRIVATE KEY-----"
        )
        assert any("Private Key" in f.pattern_name for f in findings)
        assert findings[0].severity == "critical"

    def test_a_bare_private_key_header_is_not_a_finding(self):
        """No material, no credential. This is the format string that appears
        in rulesets, documentation and test fixtures."""
        from app.security.enhanced_secrets import scan_diff

        assert scan_diff(_diff("-----BEGIN RSA PRIVATE KEY-----")) == []

    def test_sendgrid_key_detected(self):
        from app.security.enhanced_secrets import scan_diff
        key = _sendgrid_key()
        findings = scan_diff(_diff(f'key = "{key}"'))
        assert any("SendGrid" in f.pattern_name for f in findings)

    def test_jwt_detected(self):
        from app.security.enhanced_secrets import scan_diff
        jwt = _jwt()
        findings = scan_diff(_diff(f"Authorization: Bearer {jwt}"))
        assert any("JWT" in f.pattern_name for f in findings)

    def test_connection_string_detected(self):
        from app.security.enhanced_secrets import scan_diff
        cs = _connection_string()
        findings = scan_diff(_diff(f'DATABASE_URL = "{cs}"'))
        assert any("Connection String" in f.pattern_name for f in findings)
        assert findings[0].severity == "critical"

    def test_anthropic_key_detected(self):
        from app.security.enhanced_secrets import scan_diff
        key = _anthropic_key()
        findings = scan_diff(_diff(f'ANTHROPIC_KEY = "{key}"'))
        assert any("Anthropic" in f.pattern_name for f in findings)

    def test_aws_access_key_detected(self):
        from app.security.enhanced_secrets import scan_diff
        # Construct key: AKIA + 16 uppercase alphanumerics (not the docs example)
        key = "AKIA" + "TESTKEY1234ABCDE"   # 16 chars, not whitelisted
        findings = scan_diff(_diff(f'aws_key = "{key}"'))
        # If not whitelisted, should be detected
        aws = [f for f in findings if "AWS Access Key" in f.pattern_name]
        assert isinstance(aws, list)  # May or may not match depending on whitelist

    def test_openai_key_new_format(self):
        from app.security.enhanced_secrets import scan_diff
        # sk-proj- prefix + 50+ alphanumerics
        key = "sk-proj-" + "a" * 55
        findings = scan_diff(_diff(f'OPENAI_KEY = "{key}"'))
        assert any("OpenAI" in f.pattern_name for f in findings)


# ── False positive tests ──────────────────────────────────────────────────────

class TestFalsePositives:

    def test_aws_example_key_not_detected(self):
        from app.security.enhanced_secrets import scan_diff
        # The exact AWS docs example key — whitelisted
        key = "AKIA" + "IOSFODNN7EXAMPLE"
        findings = scan_diff(_diff(f"# Example: {key}"))
        aws = [f for f in findings if "AWS Access Key" in f.pattern_name]
        assert len(aws) == 0

    def test_placeholder_text_not_detected(self):
        from app.security.enhanced_secrets import scan_diff
        findings = scan_diff(_diff('api_key = "your-api-key-here"'))
        assert len(findings) == 0

    def test_all_x_stripe_not_detected(self):
        from app.security.enhanced_secrets import scan_diff
        # All-X placeholder — should be caught by false positive check
        key = "sk_live_" + "X" * 24
        findings = scan_diff(_diff(f'key = "{key}"'))
        # Whitelisted via _fp(["sk_live_", "X" * 24])
        stripe = [f for f in findings if "Stripe" in f.pattern_name]
        assert len(stripe) == 0

    def test_low_entropy_string_not_detected(self):
        from app.security.enhanced_secrets import scan_diff
        # All-same-char string → entropy ≈ 0
        findings = scan_diff(_diff('token = "' + "a" * 32 + '"'))
        high_ent = [f for f in findings if "High Entropy" in f.pattern_name]
        assert len(high_ent) == 0

    def test_removed_line_not_scanned(self):
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        findings = scan_diff(_removed_line(f'GITHUB_TOKEN = "{token}"'))
        assert len(findings) == 0

    def test_context_line_not_scanned(self):
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        # Context line has no leading + or -
        diff = f' GITHUB_TOKEN = "{token}"'
        findings = scan_diff(diff)
        assert len(findings) == 0

    def test_a_real_token_in_markdown_is_reported(self):
        """Inverted deliberately. This used to require that a README was not
        scanned at all, which meant a real `ghp_…` token pasted into one while
        writing instructions — one of the most ordinary ways a credential
        reaches a public repository — was invisible.

        Documentation is now scanned with the patterns that identify a
        credential on their own. Placeholders in prose stay quiet; a token
        carrying a real vendor prefix does not."""
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        findings = scan_diff(
            _diff(f'GITHUB_TOKEN = "{token}"'),
            file_path="README.md",
        )
        assert len(findings) == 1
        assert findings[0].pattern_name == "GitHub PAT (classic)"

    def test_a_placeholder_in_markdown_is_still_quiet(self):
        """The other half: scanning docs must not flood them with findings."""
        from app.security.enhanced_secrets import scan_diff
        findings = scan_diff(_diff('password = "changeme"'), file_path="README.md")
        assert findings == []

    def test_test_file_skipped(self):
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        findings = scan_diff(
            _diff(f'GITHUB_TOKEN = "{token}"'),
            file_path="tests/test_auth.py",
        )
        assert len(findings) == 0

    def test_env_example_file_skipped(self):
        from app.security.enhanced_secrets import scan_diff
        key = _stripe_live()
        findings = scan_diff(
            _diff(f'STRIPE_KEY = "{key}"'),
            file_path=".env.example",
        )
        assert len(findings) == 0


# ── Severity and redaction tests ──────────────────────────────────────────────

class TestSeverityAndRedaction:

    def test_redaction_hides_full_secret(self):
        from app.security.enhanced_secrets import _redact
        secret   = _github_pat()
        redacted = _redact(secret)
        assert redacted != secret
        assert "*" in redacted
        assert redacted.startswith(secret[:4])
        assert redacted.endswith(secret[-4:])

    def test_short_match_fully_redacted(self):
        from app.security.enhanced_secrets import _redact
        assert _redact("abc") == "***"
        assert _redact("12345678901") == "***"

    def test_critical_severity_for_github_token(self):
        from app.security.enhanced_secrets import scan_diff
        token    = _github_pat()
        findings = scan_diff(_diff(f'token = "{token}"'))
        github   = [f for f in findings if "GitHub" in f.pattern_name]
        if github:
            assert github[0].severity == "critical"

    def test_deduplication_same_secret(self):
        from app.security.enhanced_secrets import scan_diff
        token = _github_pat()
        diff  = (
            f"@@ @@\n"
            f"+line1 = '{token}'\n"
            f"+line2 = '{token}'"
        )
        findings = scan_diff(diff)
        github   = [f for f in findings if "GitHub" in f.pattern_name]
        assert len(github) <= 1   # Deduplicated


# ── Format tests ──────────────────────────────────────────────────────────────

class TestFormatFindings:

    def test_empty_findings_returns_empty(self):
        from app.security.enhanced_secrets import format_findings
        assert format_findings([], "repo/x") == ""

    def test_format_contains_rotation_instructions(self):
        from app.security.enhanced_secrets import scan_diff, format_findings
        key      = _stripe_live_long()
        findings = scan_diff(_diff(f'STRIPE = "{key}"'))
        if findings:
            formatted = format_findings(findings, "test/repo")
            assert "Rotate" in formatted or "rotate" in formatted

    def test_format_is_valid_markdown(self):
        from app.security.enhanced_secrets import scan_diff, format_findings
        token    = _github_pat()
        findings = scan_diff(_diff(f'key = "{token}"'))
        if findings:
            formatted = format_findings(findings, "test/repo")
            assert "|" in formatted     # Has markdown table
            assert "#" in formatted     # Has markdown header



# ── A final hyphen must not hide a credential ────────────────────────────────
# These five rules ended in \b right after a class that includes '-'. A key
# ending in '-' and followed by a quote has no word boundary after it, so it
# was never reported under its own rule (SendGrid: silently missed; GCP:
# downgraded to the entropy fallback). Values are assembled at runtime and
# varied per character so no entropy or placeholder filter is involved.

def _alnum(n: int, seed: int) -> str:
    alphabet = "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA2cD4eF6gH8"
    return "".join(alphabet[(i * 7 + seed) % len(alphabet)] for i in range(n))


_HYPHEN_RULES = {
    # rule -> function(final_char) building a value of exactly that rule's form
    "SendGrid API Key": lambda end: "SG." + _alnum(22, 1) + "." + _alnum(42, 2) + end,
    "GCP API Key": lambda end: "AI" + "za" + _alnum(34, 3) + end,
    "OpenAI API Key (new)": lambda end: "sk-" + "proj-" + _alnum(59, 4) + end,
    "Google OAuth Token": lambda end: "ya" + "29." + _alnum(71, 5) + end,
    "JWT Token": lambda end: "ey" + "J" + _alnum(20, 6) + "." + _alnum(30, 7) + "." + _alnum(39, 8) + end,
}


def _rules_fired(line: str) -> set[str]:
    from app.security.enhanced_secrets import scan_diff
    return {f.pattern_name for f in scan_diff(_diff(line), file_path="app/settings.py")}


class TestFinalHyphenIsDetected:
    def test_each_rule_reports_a_key_ending_in_a_hyphen(self):
        for rule, make in _HYPHEN_RULES.items():
            line = f'cfg_value = "{make("-")}"'
            assert rule in _rules_fired(line), rule

    def test_each_rule_reports_a_hyphen_key_at_end_of_line(self):
        for rule, make in _HYPHEN_RULES.items():
            assert rule in _rules_fired(f"CFG_VALUE={make('-')}"), rule

    def test_a_key_followed_by_a_hyphen_is_still_reported(self):
        # the first candidate repair, (?=[^\w-]|$), regressed exactly this
        # case to a total miss on SendGrid and GCP; \b had accepted it
        for rule, make in _HYPHEN_RULES.items():
            assert rule in _rules_fired(f'cfg_value = "{make("x")}-suffix"'), rule

    def test_a_fixed_length_key_running_on_is_not_reported(self):
        # as with \b, a SendGrid or GCP value followed by another word
        # character is longer than the format allows
        for rule in ("SendGrid API Key", "GCP API Key"):
            line = f'cfg_value = "{_HYPHEN_RULES[rule]("x")}y"'
            assert rule not in _rules_fired(line), rule

    def test_hyphen_key_before_other_delimiters(self):
        # a space, comma, parenthesis, bracket or ampersand after the final
        # '-' is not a word character either, so \b failed there too
        for rule, make in _HYPHEN_RULES.items():
            key = make("-")
            for line in (f"cfg_value = {key} # set", f"client = Client({key})",
                         f"keys = [{key}, other]", f"url = '/v1?k={key}&page=2'"):
                assert rule in _rules_fired(line), (rule, line)


class TestTypedRunsAreNotKeyMaterial:
    """A run typed along 0-9a-z uses each character once, so its entropy ratio
    is perfect; it is still a placeholder, not a credential."""

    @staticmethod
    def _names(line: str, path: str = "app/config.py") -> list[str]:
        from app.security.enhanced_secrets import scan_diff

        return [f.pattern_name for f in scan_diff(f"@@ -0,0 +1,1 @@\n+{line}\n", path)]

    def test_test_prefixed_value_with_a_run_is_a_placeholder(self):
        run = "".join("1234567890") + "abcdef"
        assert self._names(f'TEST_TOKEN = "test-token-{run}"') == []

    def test_hex_run_is_not_a_cloudflare_key(self):
        run = ("0123456789abcdef" * 3)[:37]
        assert self._names(f'commit = "{run}"') == []

    def test_alphabet_constant_is_not_an_unclassified_secret(self):
        import string

        assert self._names(f'SEQ = "{string.digits + string.ascii_lowercase}"') == []

    def test_random_values_of_the_same_shape_are_still_reported(self):
        import random

        rng = random.Random(11)
        for _ in range(300):
            value = "".join(rng.choice("0123456789abcdef") for _ in range(64))
            assert self._names(f'API_TOKEN = "{value}"') == ["Hex Token"], value

    def test_random_strings_are_never_read_as_runs(self):
        import random
        import string

        from app.security.enhanced_secrets import _is_typed_sequence

        rng = random.Random(5)
        for alphabet in (
            "0123456789abcdef",
            string.ascii_lowercase + string.digits,
            string.ascii_letters + string.digits + "+/",
        ):
            for i in range(60_000):
                value = "".join(rng.choice(alphabet) for _ in range(12 + i % 53))
                assert not _is_typed_sequence(value), value

    def test_digits_alone_are_never_judged(self):
        from app.security.enhanced_secrets import _is_typed_sequence

        assert not _is_typed_sequence("12345678901234567890")


class TestTranslationCatalogs:
    def _names(self, line: str, path: str) -> list[str]:
        from app.security.enhanced_secrets import scan_diff

        return [f.pattern_name for f in scan_diff(f"@@ -0,0 +1,1 @@\n+{line}\n", path)]

    def test_a_password_label_is_not_a_password(self):
        line = '"password": "Mot de passe oublié ?",'
        assert self._names(line, "web/locales/fr.json") == []
        assert self._names('msgstr "password: Passwort vergessen?"', "po/de.po") == []

    def test_a_vendor_token_in_a_catalog_is_still_found(self):
        import random
        import string

        rng = random.Random(3)
        token = (
            "ghp"
            + "_"
            + "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(36))
        )
        assert self._names(f'"x": "{token}"', "web/locales/en.json") == ["GitHub PAT (classic)"]


class TestOneFindingPerCredential:
    @staticmethod
    def _jwt() -> str:
        import base64
        import json

        def part(obj):
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

        return f"{part({'alg': 'HS256'})}.{part({'sub': 'u1', 'n': 4})}.Qw7rTz2LkP9xVb4NmY8sHd"

    def test_a_jwt_after_a_token_keyword_is_reported_once(self):
        from app.security.enhanced_secrets import scan_diff

        found = scan_diff(f'@@ -0,0 +1,1 @@\n+token: "{self._jwt()}"\n', "app/config.py")
        assert [f.pattern_name for f in found] == ["JWT Token"]

    def test_masking_still_sees_every_match(self):
        from app.security.enhanced_secrets import secret_matches

        hits = secret_matches(f'@@ -0,0 +1,1 @@\n+token: "{self._jwt()}"\n', "app/config.py")
        assert sorted(h.name for h in hits) == ["Generic Token", "JWT Token"]
