"""
app/core/redaction.py — scrub text before it enters long-lived memory.

Repo memory used to be gated behind an opt-in env var precisely because it
could hold source code and credentials, which meant it was inert in every
standard cloud deployment: the brain neither learned nor recalled anything.

Redacting at the boundary is the better trade. What memory keeps is prose,
file paths and symbol names — the things that actually make recall useful —
while code bodies and anything secret-shaped are dropped before storage.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INDENTED_BLOCK_RE = re.compile(r"(?m)^(?: {4}|\t).*$")

_CODE_PLACEHOLDER = "[code omitted]"

_MASK = "[REDACTED]"

# The FALLBACK mask, for when the scanner itself failed and nothing says which
# part of a line is the credential: a quoted value, the password in
# `scheme://user:password@`, the value after `=` or `:`, and any long
# token-shaped run. It over-masks — names included — which is the right
# failure for a scanner that could not run. With a working scanner the exact
# credential is masked instead (_mask_matches).
_LINE_MASKS = (
    (re.compile(r"(['\"])[^'\"]{4,}\1"), r"\1[REDACTED]\1"),
    (re.compile(r"(://[^:@/\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
    (re.compile(r"([=:]\s*)(?!\[REDACTED\])[^\s'\"]{6,}"), r"\1[REDACTED]"),
    (re.compile(r"(?<![\w\[])[A-Za-z0-9_\-/+=.]{16,}"), "[REDACTED]"),
)

# What precedes the code on a line, and is never masked: a unified diff's
# marker ("+", "-", " ") or the numbered view's gutter ("    42 + | ",
# "       - | "). The "+" is how the model — and grounding, which parses the
# same masked patch — knows a line was added.
# Exactly the shapes numbered_patch() writes ("{n:>6} + | ", "{'':>6} - | ",
# "{n:>6}   | "). Three `\s*` around a class that also takes a space made a
# line of spaces with no `|` cubic to reject: 3,000 spaces did not finish.
_GUTTER = re.compile(r"^(?: *\d* [+\- ] \| ?|[+\- ])")


def _split_gutter(line: str) -> tuple[str, str]:
    m = _GUTTER.match(line)
    return (m.group(0), line[m.end() :]) if m else ("", line)


def _mask_line(line: str) -> str:
    gutter, content = _split_gutter(line)
    for pattern, repl in _LINE_MASKS:
        content = pattern.sub(repl, content)
    return gutter + content


# The credential inside a keyword match: the password of a connection string,
# else the last quoted value, else what follows the first `=` or `:`.
_USERINFO_PASSWORD = re.compile(r"://[^:@/\s]+:([^@\s]+)@")
_QUOTED_VALUE = re.compile(r"(['\"])([^'\"]{4,})\1")
_ASSIGNED_VALUE = re.compile(r"[=:]\s*['\"]?([^\s'\"]{6,})")

# A value masked wherever it appears in the text, not only where the scanner
# matched it, must be long enough not to be a common word.
_MIN_REPEAT_MASK = 8

# A private key's body: base64 rows between its BEGIN and END lines.
_PEM_BODY = re.compile(r"[A-Za-z0-9+/=]{4,}")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_MAX_ROWS = 200


def _secret_part(match) -> tuple[str, str]:
    """
    (the credential inside a scanner match, the match with only that masked).

    The credential is masked at its own position: a connection string whose
    password also occurs in its user name keeps the user name.
    """
    text = match.matched
    if match.kind == "keyword":
        for pattern, group, which in (
            (_USERINFO_PASSWORD, 1, 0),
            (_QUOTED_VALUE, 2, -1),  # keyword patterns put the value last
            (_ASSIGNED_VALUE, 1, 0),
        ):
            found = list(pattern.finditer(text))
            if found:
                m = found[which]
                return m.group(group), text[: m.start(group)] + _MASK + text[m.end(group) :]
    return text, _MASK


def _mask_pem(lines: list[str], header: int) -> None:
    """
    Mask a private key's body in place: the rest of its header line (a key
    written on one line with escaped newlines), then every following row up
    to and including the END line.
    """
    gutter, content = _split_gutter(lines[header])
    begin = content.find("-----BEGIN")
    if begin >= 0:
        head_end = content.find("-----", begin + len("-----BEGIN")) + len("-----")
        rest = content[head_end:]
        end = _PEM_END.search(rest)
        body, tail = (rest[: end.start()], rest[end.start() :]) if end else (rest, "")
        lines[header] = gutter + content[:head_end] + _PEM_BODY.sub(_MASK, body) + tail
        if end:
            return
    for i in range(header + 1, min(len(lines), header + 1 + _PEM_MAX_ROWS)):
        gutter, content = _split_gutter(lines[i])
        end = _PEM_END.search(content)
        if end:
            lines[i] = (
                gutter + _PEM_BODY.sub(_MASK, content[: end.start()]) + content[end.start() :]
            )
            return
        if not _PEM_BODY.search(content):
            return  # not a row of key material: the block ended without an END line
        lines[i] = gutter + _PEM_BODY.sub(_MASK, content)


def _mask_matches(lines: list[str], matches) -> list[str]:
    """
    `lines` with every credential the scanner matched replaced by [REDACTED],
    and nothing else changed.

    Each match is masked where it was found — only its secret part, so a
    keyword, a variable name or a connection string's host stays readable —
    and every value long enough to be unambiguous is masked wherever else it
    appears, so a key pasted twice, or used later as a bare argument, is not
    sent the second time.
    """
    out = list(lines)
    everywhere: set[str] = set()
    for m in matches:
        if m.kind == "pem":
            continue
        secret, masked = _secret_part(m)
        i = m.position - 1
        if not secret or not 0 <= i < len(out):
            continue
        gutter, content = _split_gutter(out[i])
        out[i] = gutter + content.replace(m.matched, masked)
        if len(secret) >= _MIN_REPEAT_MASK:
            everywhere.add(secret)
    if everywhere:
        anywhere = re.compile(
            "|".join(re.escape(v) for v in sorted(everywhere, key=len, reverse=True))
        )
        for i, line in enumerate(out):
            gutter, content = _split_gutter(line)
            if anywhere.search(content):
                out[i] = gutter + anywhere.sub(_MASK, content)
    for m in matches:
        if m.kind == "pem" and 0 < m.position <= len(out):
            _mask_pem(out, m.position - 1)
    return out


def _scanned(lines: list[str]):
    """
    The scanner's matches for `lines`, each line presented to it as a diff
    addition without its gutter, so `position` is the line's index + 1.
    """
    from app.security.enhanced_secrets import secret_matches

    return secret_matches("\n".join("+" + _split_gutter(line)[1] for line in lines))


def redact(text: str | None) -> str:
    """
    Remove secrets and code bodies. Returns prose safe to persist.

    Best-effort and never raises: memory is an enhancement, and a redaction
    failure must not take down the command that triggered the write. The
    structural strip (fences, indented blocks) runs first and unconditionally,
    so even if the secret scan fails the bulk of any code body is already gone.

    A line the scanner flags has every value-shaped part masked. This used to
    substitute on the first four characters of the scanner's REDACTED match
    up to the next space, which for `password = "…"` replaced `pass` + `word`
    and left the value, and skipped matches of 12 characters or fewer
    entirely — while the memory record said the text had been redacted.
    """
    if not text:
        return ""

    text = _FENCE_RE.sub(_CODE_PLACEHOLDER, text)
    text = _INDENTED_BLOCK_RE.sub(_CODE_PLACEHOLDER, text)

    try:
        lines = text.split("\n")
        text = "\n".join(_mask_matches(lines, _scanned(lines)))
    except Exception as e:
        # Fail closed. This was `pass`: a scanner error left every secret in
        # place while the caller stored the text as redacted — and memory is
        # recalled into cloud prompts. Unable to tell which lines hold a
        # secret, mask the value-shaped parts of all of them.
        log.error(f"redaction.scan_failed — masking every line: {type(e).__name__}: {e}")
        text = "\n".join(_mask_line(line) for line in text.split("\n"))

    return text


def mask_secret_lines(text: str | None) -> str:
    """
    `text` with every credential the secret scanner finds replaced by
    [REDACTED], and nothing else changed: same lines, same order, same diff
    markers, same names.

    For text leaving the deployment — a PR's diff sent to a cloud model was
    sent with any credential committed in it. Line-preserving, so grounding
    can apply the same mask to the patch and compare quotes to what the
    model was actually shown. A scanner failure is logged and the text is
    returned as it was (the behaviour before this existed), because masking
    every line would leave the model nothing to review.
    """
    if not text:
        return text or ""
    lines = text.split("\n")
    try:
        matches = _scanned(lines)
    except Exception as e:
        log.error(f"redaction.mask_scan_failed — text sent unmasked: {type(e).__name__}: {e}")
        return text
    if not matches:
        return text
    log.info(f"redaction.masked n={len(matches)}")
    return "\n".join(_mask_matches(lines, matches))


# ── Credentials carried in a URL ─────────────────────────────────────────────
#
# A different job from redact() above, in the same place because it is the
# same idea at a different boundary: that one scrubs text on its way INTO
# memory, this one scrubs text on its way into a LOG.
#
# `requests` quotes the URL in every exception it raises, so any credential
# carried in a URL ends up in the exception message — and those messages get
# logged, and returned to callers:
#
#     HTTPSConnectionPool(host='generativelanguage.googleapis.com', port=443):
#     Max retries exceeded with url:
#     /v1beta/models/gemini-1.5-flash:generateContent?key=AIzaSy...
#
#     notification.slack_error: ... with url:
#     https://hooks.slack.com/services/T0.../B1.../SeCrEt...
#
# One ordinary connection error was enough to write a provider API key, and a
# Slack or Discord webhook URL, into the deployment's logs in plaintext. A
# webhook URL is itself a credential: anyone holding it can post into the
# channel as the bot.
#
# Where the protocol allows it, the real fix is to move the secret out of the
# URL, and that was done. Where it does not — Slack and Discord webhooks ARE
# the secret — this is the fix.

# Credentials passed as query parameters.
_SECRET_QUERY_PARAMS = ("key", "api_key", "apikey", "access_token", "token")
_SECRET_QUERY_RE = re.compile(r"(?i)\b(" + "|".join(_SECRET_QUERY_PARAMS) + r")=([^&\s\"'`]+)")

# Credentials that ARE the URL path. The bearer of the URL can post as the
# bot, so the whole tail is secret — but the host is kept, because knowing
# WHICH integration failed is the entire value of the log line.
# Any scheme, a misspelt one ("htps://") or none: a URL pasted without its
# scheme is quoted back verbatim by requests ("Invalid URL 'hooks.slack.com/
# services/…': No scheme supplied"), and that was logged and posted.
_ANY_SCHEME = r"(?:[a-z][a-z0-9+.-]*://)?"
_WEBHOOK_PATH_RES = (
    # Slack incoming webhooks, Workflow Builder triggers and workflows.
    re.compile(r"(?i)(" + _ANY_SCHEME + r"hooks\.slack\.com/)(?:services|triggers|workflows)/\S+"),
    # Discord, with or without an API version segment (/api/v10/webhooks/).
    re.compile(
        r"(?i)("
        + _ANY_SCHEME
        + r"(?:ptb\.|canary\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/)\S+"
    ),
    re.compile(r"(?i)(" + _ANY_SCHEME + r"[\w.-]*webhook\.office\.com/webhookb2/)\S+"),
    # urllib3's "Max retries exceeded with url: …" quotes only the PATH, so
    # the host-anchored patterns above never matched the commonest failure
    # message, and the full webhook secret was logged — and, from the rich
    # senders, returned to /notify and posted into a GitHub comment.
    re.compile(r"(?i)((?<![\w/])/(?:services|triggers|workflows)/)T[A-Z0-9]+/\S+"),
    re.compile(r"(?i)((?<![\w/])/api/(?:v\d+/)?webhooks/)\d+/\S+"),
    re.compile(r"((?<![\w/])/webhookb2/)\S+"),
)


_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s:]+:[^/@\s]+@")
# The same without a scheme: "No connection adapters were found for
# 'admin:pw@ollama.internal:11434/api/chat'" carried an OLLAMA_HOST password.
_BARE_USERINFO_RE = re.compile(
    r"(?<![\w/@.:-])[\w.%+-]+:[^\s/@'\"`]+@(?=[a-z0-9-]+(?:\.[a-z0-9-]+)*(?:[:/'\"\s]|$)|[a-z0-9-]+(?:\.[a-z0-9-]+)+)",
    re.I,
)


def redact_secrets(text: str | None) -> str:
    """
    Return `text` with URL-borne credentials replaced by REDACTED.

    Never raises and never returns None: it is called on error paths, where a
    redaction that throws would replace a logged failure with a new one.
    """
    if not text:
        return ""
    out = str(text)
    # Credentials in a URL's user-info (`http://user:pass@host`, as an
    # OLLAMA_HOST may be written) — quoted by every connection error.
    out = _URL_USERINFO_RE.sub(r"\1REDACTED@", out)
    out = _BARE_USERINFO_RE.sub("REDACTED@", out)
    for pattern in _WEBHOOK_PATH_RES:
        out = pattern.sub(lambda m: f"{m.group(1)}REDACTED", out)
    return _SECRET_QUERY_RE.sub(lambda m: f"{m.group(1)}=REDACTED", out)
