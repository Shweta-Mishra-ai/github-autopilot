"""tests/test_regex_backtracking.py — no regular expression run on diff text may
backtrack catastrophically.

Every added line of a pull request goes through the secret scanner, the
masking layer and the rule-based checks. A pattern whose alternatives or
quantifiers can read the same character two ways takes exponential (or
cubic) time on the line that defeats it, and one such line stalls the whole
review. Two did: `_STRING_LITERAL` in the scanner, on an unclosed string full
of escapes (found by the real-value study, on escaped JSON in public code),
and `_GUTTER` in the masking layer, on a long run of spaces.

Each regex below is run on inputs built to make an ambiguous pattern
explode. A linear pattern finishes each in milliseconds; the limit is a full
second so that a slow CI machine cannot make this flaky.
"""

from __future__ import annotations

import importlib
import re
import signal

import pytest

MODULES = (
    "app.security.enhanced_secrets",
    "app.core.redaction",
    "app.handlers.pull_request.rule_checks",
)

ADVERSARIAL = {
    "letters": "a" * 3000,
    "alnum": "aA0" * 1000,
    "backslashes": "\\" * 1500,
    "unclosed string of escapes": '"' + "\\a" * 800,
    "unclosed string of escaped quotes": "'" + "\\'" * 800,
    "spaces then text": " " * 3000 + "x",
    "equals": "=" * 3000,
    "dashes": "-" * 3000 + "!",
    "key and mixed run": "key=" + "A1-_." * 400,
    "underscores": "_" * 3000 + "!",
    "dotted": "a." * 1500 + "!",
    "base64-ish": "QUJD" * 750 + "!",
    "pem header": "-----BEGIN " + "A" * 3000,
    "userinfo": "https://" + "a:" * 1000 + "@",
    "escaped json": '{"k": "' + '\\"' * 800,
}


def _regexes():
    out = []
    for name in MODULES:
        mod = importlib.import_module(name)
        short = name.rsplit(".", 1)[-1]
        out += [(f"{short}.{k}", v) for k, v in vars(mod).items() if isinstance(v, re.Pattern)]
        for rule in getattr(mod, "PATTERNS", ()):
            out.append((f"{short}.PATTERNS[{rule[0]}]", re.compile(rule[1])))
    return out


class _Slow(Exception):
    pass


def _alarm(*_):
    raise _Slow


@pytest.mark.parametrize(("name", "rx"), _regexes(), ids=lambda v: v if isinstance(v, str) else "")
def test_linear_enough_on_adversarial_lines(name, rx):
    old = signal.signal(signal.SIGALRM, _alarm)
    try:
        for label, text in ADVERSARIAL.items():
            for line in (text, "+" + text):
                signal.setitimer(signal.ITIMER_REAL, 1.0)
                try:
                    list(rx.finditer(line))
                except _Slow:
                    pytest.fail(f"{name} took over a second on {label!r} ({len(line)} chars)")
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
    finally:
        signal.signal(signal.SIGALRM, old)


def test_the_list_is_not_empty():
    """A rename must not turn the test above into a test of nothing."""
    names = {n for n, _ in _regexes()}
    assert "enhanced_secrets._STRING_LITERAL" in names and "redaction._GUTTER" in names
    assert len(names) > 50


class TestTheFixesKeepTheirMeaning:
    def test_string_literals_are_still_found_and_escapes_still_skipped(self):
        from app.security.enhanced_secrets import _STRING_LITERAL

        def strip(s):
            return _STRING_LITERAL.sub(" ", s)

        assert strip("a = \"x\" + 'y'") == "a =   +  "
        assert strip('q = "say \\"hi\\""') == "q =  "
        assert strip("p = 'it\\'s'") == "p =  "
        assert strip('r = "a\\\\" + "b"') == "r =   +  "
        assert strip('u = "unterminated') == 'u = "unterminated'

    def test_a_marker_word_inside_a_string_is_not_a_test_marker(self):
        from app.security.enhanced_secrets import _is_test_line

        assert not _is_test_line('password = "MoCK#9f2!x"')
        assert _is_test_line('token = "abc"  # mock')

    @pytest.mark.parametrize(
        ("line", "gutter"),
        [
            ("    42 + | key = 1", "    42 + | "),
            ("       - | key = 1", "       - | "),
            ("     3   | key = 1", "     3   | "),
            ("1234567 + | key = 1", "1234567 + | "),
            ("+key = 1", "+"),
            ("-key = 1", "-"),
            (" key = 1", " "),
            ("key = 1", ""),
            ("+   12 + | not a gutter twice", "+"),
        ],
    )
    def test_the_gutter_is_what_numbered_patch_writes(self, line, gutter):
        from app.core.redaction import _split_gutter

        assert _split_gutter(line) == (gutter, line[len(gutter) :])

    def test_numbered_patch_lines_round_trip(self):
        from app.core.redaction import _split_gutter
        from app.github.patch_parser import numbered_patch

        shown, _ = numbered_patch("@@ -1,2 +1,2 @@\n-old = 1\n+new = 2\n same = 3\n")
        for ln in shown.split("\n")[1:]:
            gutter, content = _split_gutter(ln)
            assert gutter.endswith("| ") and content in {"old = 1", "new = 2", "same = 3"}
