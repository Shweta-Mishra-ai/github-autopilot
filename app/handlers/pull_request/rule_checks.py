"""
app/handlers/pull_request/rule_checks.py
Deterministic checks on the Python lines a pull request adds.

The review model finds most real bugs, but not reliably the ones that read as
harmless: `requests.post(url, json=payload)` looks finished, and the nightly
eval's planted missing timeout went unreported on 5 of 7 nights
(2026-11-25 to 2026-12-01). A defect whose evidence is purely syntactic is
better found by a rule — every time, at no cost — and published as a rule's
finding, not the model's.

A rule here must be near-certain on what it reads. Each one:
  - reads only ADDED lines of `.py` files, so it never reports code the PR
    did not write;
  - follows a call across lines to its closing parenthesis, so a keyword on
    a later line is seen;
  - stays silent when it cannot see every argument (`**kwargs` may carry
    the keyword it looks for).

Pure: no I/O, no state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.github.patch_parser import commentable_lines

# How a rule's finding is labelled wherever it is published.
RULE_LABEL = "rule-based check"

# A call is followed over at most this many lines to find its closing paren.
_MAX_CALL_LINES = 20


@dataclass(frozen=True)
class RuleFinding:
    rule: str
    line: int  # new-file line number of the added line the call starts on
    code: str  # that line's text
    severity: str
    issue: str
    fix: str


# `requests.get(`, `requests.request(` … — module-qualified only. A
# `session.get(` cannot be told from a dict's `.get(` without types, and httpx
# has a default timeout, so neither is reported.
_REQUESTS_CALL = re.compile(
    r"(?<![\w.])requests\.(get|post|put|patch|delete|head|options|request)\s*\("
)
_HTTP_CALL = re.compile(r"(?<![\w.])(?:requests|httpx)\.\w+\s*\(")
_TIMEOUT_KW = re.compile(r"(?<![\w.])timeout\s*=")
_VERIFY_FALSE = re.compile(r"(?<![\w.])verify\s*=\s*False\b")


def _call_args(rows: list[str], numbers: list[int], start: int, col: int) -> str | None:
    """
    The argument list of the call whose "(" is at rows[start][col], up to its
    matching ")", joined across lines — as code only: string contents and
    comments are dropped, so a URL holding "timeout=" or "**" is not read as
    an argument. None when the call does not close within _MAX_CALL_LINES of
    consecutive lines (a hunk ended first, or the code is cut).
    """
    depth, out, quote = 0, [], ""
    for r in range(start, min(len(rows), start + _MAX_CALL_LINES)):
        if r > start and numbers[r] != numbers[r - 1] + 1:
            return None  # the next row is in a later hunk, not the next line
        text = rows[r]
        i = col if r == start else 0
        while i < len(text):
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if text.startswith(quote, i):
                    out.append(quote)
                    i += len(quote)
                    quote = ""
                    continue
                i += 1
                continue
            if ch in "\"'":
                quote = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else ch
                out.append(quote)
                i += len(quote)
                continue
            if ch == "#":
                break
            out.append(ch)
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return "".join(out)
            i += 1
        out.append("\n")
    return None


_STRING_PREFIX = re.compile(r"[rRbBuUfF]{0,2}$")


def _code_only(rows: list[str], numbers: list[int]) -> list[str]:
    """
    Each row with string literals (quotes included) and comments blanked to
    spaces, so columns are unchanged and only code is left to match.

    The rules used to search the raw line with only a `#` split off, so
    `requests.get(url)` written in a docstring's usage example or in a help
    string was reported as a call without a timeout, and a `#` inside a string
    (`"#"` or a URL fragment) cut off a real call later on the line.

    A triple-quoted string is followed onto the next row while rows are
    consecutive lines; at a gap between hunks the state is unknown and is
    reset to code, which is what the rules assumed before.
    """
    out: list[str] = []
    quote = ""
    for r, text in enumerate(rows):
        if r and numbers[r] != numbers[r - 1] + 1:
            quote = ""
        buf = list(text)
        i = 0
        while i < len(text):
            if quote:
                if text[i] == "\\":
                    buf[i : i + 2] = [" "] * len(buf[i : i + 2])
                    i += 2
                    continue
                if text.startswith(quote, i):
                    buf[i : i + len(quote)] = [" "] * len(quote)
                    i += len(quote)
                    quote = ""
                    continue
                buf[i] = " "
                i += 1
                continue
            ch = text[i]
            if ch == "#":
                buf[i:] = [" "] * (len(text) - i)
                break
            if ch in "\"'":
                quote = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else ch
                # Blank a string prefix too (f"", rb''), so it is not left as a
                # stray name next to the call.
                m = _STRING_PREFIX.search(text, 0, i)
                start = (
                    m.start()
                    if m
                    and (
                        m.start() == 0
                        or not (text[m.start() - 1].isalnum() or text[m.start() - 1] == "_")
                    )
                    else i
                )
                buf[start : i + len(quote)] = [" "] * (i + len(quote) - start)
                i += len(quote)
                continue
            i += 1
        if len(quote) == 1:
            quote = ""  # a one-quote string cannot continue onto the next line
        out.append("".join(buf))
    return out


def _calls(rows: list[str], numbers: list[int], added: list[bool], pattern: re.Pattern):
    """(row index, match, argument code) for each call matching `pattern`
    that starts on an added row. Matching runs on code only, never on the
    contents of a string or a comment."""
    code_rows = _code_only(rows, numbers)
    for r, code in enumerate(code_rows):
        if not added[r]:
            continue
        for m in pattern.finditer(code):
            args = _call_args(code_rows, numbers, r, m.end() - 1)
            if args is not None:
                yield r, m, args


def check_patch(filename: str, patch: str) -> list[RuleFinding]:
    """Every rule's findings on the added lines of one file's diff."""
    if not filename.endswith(".py") or not patch:
        return []
    lines = commentable_lines(patch)
    numbers = sorted(lines)
    rows = [lines[n][0] for n in numbers]
    added = [lines[n][1] for n in numbers]
    found: list[RuleFinding] = []

    for r, m, args in _calls(rows, numbers, added, _REQUESTS_CALL):
        if _TIMEOUT_KW.search(args) or "**" in args:
            continue
        name = f"requests.{m.group(1)}"
        found.append(
            RuleFinding(
                rule="http-call-without-timeout",
                line=numbers[r],
                code=rows[r],
                severity="major",
                issue=(
                    f"`{name}` is called without a timeout. If the server accepts the "
                    "connection and never answers, this call blocks forever and holds "
                    "the worker that made it."
                ),
                fix=f"Pass an explicit timeout, e.g. `{name}(..., timeout=10)`.",
            )
        )

    for r, m, args in _calls(rows, numbers, added, _HTTP_CALL):
        if _VERIFY_FALSE.search(args):
            found.append(
                RuleFinding(
                    rule="tls-verification-disabled",
                    line=numbers[r],
                    code=rows[r],
                    severity="critical",
                    issue=(
                        f"`verify=False` turns off TLS certificate checks for "
                        f"`{m.group(0)[:-1].strip()}`: anyone on the network path can read "
                        "or change this traffic."
                    ),
                    fix='Remove `verify=False`; for a private CA, pass `verify="/path/to/ca.pem"`.',
                )
            )
    return sorted(found, key=lambda f: (f.line, f.rule))


# Words that show the model already reported the same defect on the line.
_SAME_DEFECT = {
    "http-call-without-timeout": re.compile(r"time\s*-?out|hang|block", re.I),
    "tls-verification-disabled": re.compile(r"verif|certificate|tls|ssl", re.I),
}


def already_reported(rule: RuleFinding, model_issues: list[dict]) -> bool:
    """True when a model finding on the same line names the same defect."""
    words = _SAME_DEFECT[rule.rule]
    return any(
        str(i.get("line", "")).strip() == str(rule.line) and words.search(str(i.get("issue", "")))
        for i in model_issues
    )
