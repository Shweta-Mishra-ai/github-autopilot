"""
app/security/enhanced_secrets.py
──────────────────────────────────
Drop-in replacement for secrets.py with:

1. MORE PATTERNS: OpenAI, Anthropic, Azure, GCP, Twilio, SendGrid,
   Cloudflare, npm tokens, Docker Hub, Heroku, PagerDuty...
2. FALSE POSITIVE REDUCTION: Skip test files, example strings,
   placeholder values, and strings with known-safe prefixes.
3. CONTEXT-AWARE SEVERITY: Severity based on credential type risk.
4. ENTROPY + PATTERN combined scoring — reduces noise.
5. REDACTION improved: never logs the actual secret, only prefix+suffix.

NOTE: False-positive example strings are stored as split/joined values
to avoid triggering GitHub Secret Scanning on this source file itself.
"""

import re
import math
import logging
from dataclasses import dataclass
from typing import NamedTuple

log = logging.getLogger(__name__)

# ── Patterns ──────────────────────────────────────────────────────────────────
# Format: (name, regex, severity, entropy_required)
# entropy_required=True means pattern match alone is insufficient;
# must also pass entropy check (reduces false positives).

# End of a credential whose alphabet includes '-'. A trailing \b needs a
# word character on one side, so a key ending in '-' and followed by a quote
# was never reported (one SendGrid key in 64 missed outright; GCP keys
# downgraded to the entropy fallback). The lookahead accepts everything \b
# accepted after a word character, and a final '-' as well. The stricter
# (?=[^\w-]|$) was tried first and rejected: it refuses a key followed by
# '-', which \b accepted. See the boundary-mutation study on the
# `research` branch.
_END = r"(?![A-Za-z0-9_])"

PATTERNS: list[tuple[str, str, str, bool]] = [
    # AWS
    ("AWS Access Key ID", r"\bAKIA[0-9A-Z]{16}\b", "critical", False),
    # Quoted or not: `aws_secret_access_key = <40>` (~/.aws/credentials) and
    # `AWS_SECRET_ACCESS_KEY=<40>` (.env) were both missed when this required
    # quotes around the value.
    (
        "AWS Secret Access Key",
        r"(?i)aws.{0,20}secret[^=:\n]{0,20}[=:]\s*['\"]?[0-9a-zA-Z/+]{40}(?![0-9a-zA-Z/+])",
        "critical",
        True,
    ),
    (
        "AWS Session Token",
        r"(?i)aws.{0,10}session.{0,10}['\"][A-Za-z0-9/+=]{100,}['\"]",
        "critical",
        True,
    ),
    # GitHub
    ("GitHub PAT (classic)", r"\bghp_[0-9a-zA-Z]{36}\b", "critical", False),
    ("GitHub OAuth Token", r"\bgho_[0-9a-zA-Z]{36}\b", "critical", False),
    ("GitHub App Token", r"\bghs_[0-9a-zA-Z]{36}\b", "critical", False),
    ("GitHub Refresh Token", r"\bghr_[0-9a-zA-Z]{76}\b", "critical", False),
    ("GitHub Fine-Grained PAT", r"\bgithub_pat_[0-9a-zA-Z_]{82}\b", "critical", False),
    # OpenAI / Anthropic
    ("OpenAI API Key", r"\bsk-[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20}\b", "critical", False),
    ("OpenAI API Key (new)", r"\bsk-proj-[a-zA-Z0-9_-]{50,}" + _END, "critical", False),
    ("Anthropic API Key", r"\bsk-ant-api\d{2}-[a-zA-Z0-9_-]{93}AA\b", "critical", False),
    # Google / GCP
    ("GCP API Key", r"\bAIza[0-9A-Za-z_\-]{35}" + _END, "high", False),
    ("Google OAuth Token", r"\bya29\.[0-9A-Za-z_\-]{68,}" + _END, "high", False),
    ("Firebase API Key", r"(?i)firebase.{0,20}['\"][A-Za-z0-9_-]{37}['\"]", "high", True),
    # Azure
    ("Azure Client Secret", r"(?i)azure.{0,20}['\"][a-zA-Z0-9~._-]{34}['\"]", "high", True),
    (
        "Azure Storage Key",
        r"(?i)DefaultEndpointsProtocol.{0,20}AccountKey=[A-Za-z0-9+/]{86}==",
        "critical",
        False,
    ),
    # Stripe — patterns match prefix only, not the whitelisted placeholder
    ("Stripe Secret Key", r"\bsk_live_[0-9a-zA-Z]{24,}\b", "critical", False),
    ("Stripe Restricted Key", r"\brk_live_[0-9a-zA-Z]{24,}\b", "critical", False),
    ("Stripe Publishable Key", r"\bpk_live_[0-9a-zA-Z]{24,}\b", "medium", False),
    # Slack
    # Slack workspace and bot IDs are not a fixed width — the hardcoded {11}
    # missed real tokens whose team ID is 10 or 13 digits. The `xoxb-` prefix
    # carries the specificity here, so widening the numeric segments costs no
    # precision: nothing but a Slack token looks like this.
    ("Slack Bot Token", r"\bxoxb-[0-9]{9,16}-[0-9]{9,16}-[0-9a-zA-Z]{24,}\b", "critical", False),
    (
        "Slack User Token",
        r"\bxoxp-[0-9]{9,16}-[0-9]{9,16}-[0-9]{9,16}-[0-9a-f]{32}\b",
        "critical",
        False,
    ),
    (
        "Slack App Token",
        r"\bxapp-[0-9]-[A-Z0-9]{8,12}-[0-9]{11,15}-[a-z0-9]{64}\b",
        "critical",
        False,
    ),
    # Incoming webhooks, and Workflow Builder triggers and workflows — the
    # last two were missed, and every one of them is a credential: whoever
    # holds the URL can post as the integration.
    (
        "Slack Webhook",
        r"https://hooks\.slack\.com/(?:services|triggers|workflows)/T[A-Za-z0-9]{6,12}"
        r"(?:/[A-Za-z0-9]+){1,3}/[a-zA-Z0-9]{20,}",
        "high",
        False,
    ),
    (
        "Discord Webhook",
        r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{17,20}/"
        r"[A-Za-z0-9_-]{60,}",
        "high",
        False,
    ),
    # Twilio
    ("Twilio Account SID", r"\bAC[a-z0-9]{32}\b", "high", False),
    ("Twilio Auth Token", r"(?i)twilio.{0,20}['\"][a-z0-9]{32}['\"]", "high", True),
    # SendGrid
    ("SendGrid API Key", r"\bSG\.[a-zA-Z0-9_-]{22}\.[a-zA-Z0-9_-]{43}" + _END, "critical", False),
    # Cloudflare
    ("Cloudflare API Key", r"\b[0-9a-f]{37}\b", "medium", True),
    ("Cloudflare API Token", r"(?i)cloudflare.{0,20}['\"][a-zA-Z0-9_-]{40}['\"]", "high", True),
    # npm / Docker / Heroku
    ("npm Auth Token", r"\bnpm_[A-Za-z0-9]{36}\b", "high", False),
    ("Docker Hub PAT", r"(?i)dockerhub.{0,20}['\"][a-zA-Z0-9_-]{32,}['\"]", "high", True),
    (
        "Heroku API Key",
        r"(?i)heroku.{0,20}['\"][a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}"
        r"-[a-f0-9]{4}-[a-f0-9]{12}['\"]",
        "high",
        False,
    ),
    # PagerDuty / Datadog
    # Keyword-anchored like Datadog. The bare r"\b[a-z0-9]{32}\b" it replaced
    # matched any 32-character lowercase word and reported it as a PagerDuty
    # key: the boundary-mutation study (`research` branch) found it firing, under
    # this label, on credentials of 84 other providers, and it flagged the
    # TruffleHog detector name "gcpapplicationdefaultcredentials" in this
    # repository's own research results. (Hex digests were already dropped by
    # the false-positive filter; other words were not.)
    (
        "PagerDuty Integration Key",
        r"(?i)pagerduty.{0,20}['\"][a-z0-9]{32}['\"]",
        "medium",
        True,
    ),
    ("Datadog API Key", r"(?i)datadog.{0,20}['\"][a-f0-9]{32}['\"]", "high", True),
    # This app's own provider keys.
    ("Groq API Key", r"\bgsk_[0-9a-zA-Z]{50,}\b", "critical", False),
    ("OpenRouter API Key", r"\bsk-or-v1-[0-9a-f]{64}\b", "critical", False),
    # A Fernet key (MEMORY_BACKUP_KEY is one) is 43 url-safe base64
    # characters and "="; and many services issue 64-hex tokens. Neither
    # shape is distinctive alone — a sha256 digest is 64 hex — so both need a
    # key/token/secret name in front of them.
    (
        "Fernet Key",
        r"(?i)\b[A-Z0-9_]*KEY['\"]?\s*[=:]\s*['\"]?[A-Za-z0-9_-]{43}=(?![A-Za-z0-9_=-])",
        "high",
        True,
    ),
    (
        "Hex Token",
        r"(?i)\b[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_?KEY)[A-Z0-9_]*['\"]?\s*[=:]\s*['\"]?"
        r"[0-9a-f]{64}\b",
        "high",
        True,
    ),
    # Private Keys / Certificates
    ("RSA Private Key", r"-----BEGIN RSA PRIVATE KEY-----", "critical", False),
    ("EC Private Key", r"-----BEGIN EC PRIVATE KEY-----", "critical", False),
    ("Generic Private Key", r"-----BEGIN PRIVATE KEY-----", "critical", False),
    ("PGP Private Key", r"-----BEGIN PGP PRIVATE KEY BLOCK-----", "critical", False),
    # Generic patterns (entropy-gated to reduce noise)
    (
        "Generic API Key",
        r"(?i)(api[_-]?key|apikey|api[_-]?secret).{0,10}['\"][a-zA-Z0-9_\-]{20,}['\"]",
        "high",
        True,
    ),
    (
        "Generic Password",
        r"(?i)(password|passwd|pwd).{0,5}[=:].{0,5}['\"][^'\"]{8,}['\"]",
        "medium",
        True,
    ),
    (
        "Generic Token",
        r"(?i)(token|secret).{0,10}[=:].{0,5}['\"][a-zA-Z0-9_\-\.]{20,}['\"]",
        "high",
        True,
    ),
    (
        "JWT Token",
        r"\beyJ[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,}" + _END,
        "high",
        False,
    ),
    # `postgres://` (Heroku/Render DATABASE_URL), `mongodb+srv://` (Atlas) and
    # the TLS schemes were missed: only the five bare scheme names matched.
    (
        "Connection String",
        r"(?i)\b(mongodb(?:\+srv)?|postgres(?:ql)?|mysql|rediss?|amqps?)://[^@\s:/]+:[^@\s]+@",
        "critical",
        False,
    ),
    # A .env line with an unquoted value. Every other keyword pattern needs
    # quotes, so `API_SECRET=…` in the commonest place secrets are kept was
    # found only by luck. Anchored to an UPPER_CASE key on its own line, and
    # entropy-gated, so code such as `token = make_token(user)` cannot match.
    (
        "Env File Secret",
        r"^\s*(?:export\s+)?[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY)"
        r"[A-Z0-9_]*\s*=\s*[^\s'\"#]{16,}\s*$",
        "high",
        True,
    ),
]

# ── Known false-positive strings to skip ─────────────────────────────────────
# IMPORTANT: These are stored as joined fragments so that GitHub Secret
# Scanning does not flag this source file itself. Do NOT reassemble them
# into real-looking credentials anywhere outside this join.


def _fp(parts: list[str]) -> str:
    """Join parts — keeps GitHub scanning from flagging this file."""
    return "".join(parts)


FALSE_POSITIVE_VALUES = {
    # AWS documentation example keys (from AWS docs)
    _fp(["AKIA", "IOSFODNN7EXAMPLE"]),
    _fp(["wJalrXUtnFEMI/K7MDENG/bPxRfi", "CYEXAMPLEKEY"]),
    # NOTE: do not add this project's own test stand-ins here. This set is
    # also consulted by the redaction path, so whitelisting a value stops it
    # being masked in logs and memory — which is the opposite of what a
    # redaction stand-in is for. Three redaction tests catch that immediately.
    # A key-shaped string in a document is fixed in the document.
    # GitHub placeholder formats (all X's — not real tokens)
    _fp(["ghp_", "X" * 36]),
    # Slack placeholder (not real format)
    _fp(["xoxb-", "XXXX-XXXX-XXXX"]),
    # Stripe placeholder (all X's — not a real key)
    _fp(["sk_live_", "X" * 24]),
    # Generic placeholders
    "your-api-key-here",
    "your_api_key",
    "placeholder",
    "changeme",
    "example",
    "test_key_not_real",
    "test_secret",
    "insert_key_here",
    "replace_with_real_key",
}

# File patterns to skip (test files, docs, examples)
# Paths whose CONVENTION rules out a real credential.
#
# Anchored with `(^|/)` on purpose. GitHub reports repo-relative paths, so
# `tests/conftest.py` has no leading slash and the old `/tests/` entry could
# never match a top-level tests directory — the exclusion existed and did
# nothing for the most common layout there is.
# Files whose PURPOSE is to hold stand-in values. Not scanned at all.
#
# A realistic-looking credential here is the file working as intended: a test
# fixture has to look like the thing it tests, and `.env.example` exists to
# show the shape of a value. Reporting those is not a near miss, it is a
# category error, and it arrives on every commit until someone silences the
# scanner entirely.
EXAMPLE_FILE_PATTERNS = [
    r"(^|/)test_",
    r"_test\.",
    r"(^|/)tests?/",
    r"(^|/)conftest\.py$",
    r"(^|/)fixtures?/",
    r"\.example$",
    r"\.sample$",
    r"\.template$",
    r"\.env\.example",
    r"\.env\.sample",
    r"\.env\.template",
]

# Prose and data files. Scanned, but only with the patterns that identify a
# credential on their own.
#
# These were previously skipped outright, which meant a real `AKIA…` key in
# `credentials.txt` and a real `ghp_…` token pasted into `README.md` were both
# invisible — two of the most ordinary ways a credential reaches a public
# repository, missed by the feature this project advertises as scanning every
# push on every branch.
#
# They are not example files. A token in a README is usually a token someone
# pasted while writing instructions and forgot to remove.
PROSE_FILE_PATTERNS = [
    r"\.md$",
    r"\.txt$",
    r"(^|/)docs?/",
    r"README",
    r"CHANGELOG",
    r"CONTRIBUTING",
    # Translation catalogs. Every UI has a "password" string, and in a catalog
    # its value is the label in another language (`"password": "Mot de passe
    # oublié ?"`), which the keyword patterns reported as a hardcoded password.
    # A pasted vendor-prefixed token in one is still found.
    r"(^|/)(locales?|i18n|l10n|translations?|lang)/",
    r"\.(po|pot|xlf|xliff|strings)$",
]

# Kept as the union so anything reading this name still sees every excluded
# path. The two lists above are what the scanner actually branches on.
FALSE_POSITIVE_FILE_PATTERNS = EXAMPLE_FILE_PATTERNS + PROSE_FILE_PATTERNS

HIGH_ENTROPY_THRESHOLD = 4.5
MIN_LENGTH_FOR_ENTROPY = 20


@dataclass
class SecretFinding:
    pattern_name: str
    line_number: int
    severity: str  # critical / high / medium
    redacted_match: str
    file_path: str = ""
    entropy: float = 0.0
    confidence: str = "high"  # high / medium (medium = entropy-only detection)


def _entropy(s: str) -> float:
    """Shannon entropy of a string, in bits per character."""
    if not s:
        return 0.0
    freq: dict = {}
    for c in s:
        freq[c] = freq.get(c, 0) + 1
    return -sum((f / len(s)) * math.log2(f / len(s)) for f in freq.values())


# A string of length n drawn from an alphabet of k symbols cannot exceed
# log2(min(k, n)) bits per character — you cannot observe more than n distinct
# symbols in n characters, however large the alphabet.
#
# That ceiling is why a flat 4.5-bit threshold silently disabled patterns:
#
#   Cloudflare API Key  [0-9a-f]{37}  ceiling log2(16) = 4.00  -> unreachable
#   Datadog API Key     [a-f0-9]{32}  ceiling log2(16) = 4.00  -> unreachable
#   Generic Password    24 chars      ceiling log2(24) = 4.58  -> marginal, flaky
#
# Those are not tuning choices, they are arithmetic: a real hex API key can
# never clear 4.5, so the gate rejected every one of them. Measuring entropy as
# a FRACTION of the achievable ceiling makes the test mean "is this string as
# random as a string of its length and alphabet could be", which is the
# question actually being asked, and it behaves the same for hex, base64 and
# alphanumeric secrets.
# Thresholds set from measurement, not taste. Over 5000 random samples of each
# real credential shape this codebase has a pattern for, the worst case was:
#
#   ratio     0.857  (37-char hex — short strings under-sample their alphabet)
#   distinct  9      (32-char hex)
#
# Both bounds sit below those worst cases with margin, because this gate is
# only ever reached after a keyword anchor has already matched ("aws...secret",
# "datadog...", "password="). The anchor supplies the specificity; the gate
# only has to separate a credential from a placeholder sitting in the same
# position, and placeholders are caught by _is_false_positive() and by the
# distinct-character floor ("changeme", "xxxxxxxx", "0000...").
#
# The unanchored entropy-only detector at the bottom of scan_diff() has no such
# anchor and is held to a much stricter bar. That is where false positives come
# from, and that is where the strictness belongs.
MIN_DISTINCT_CHARS = 8
ENTROPY_RATIO_THRESHOLD = 0.80


def _entropy_ratio(s: str) -> float:
    """
    Entropy as a fraction (0..1) of the maximum achievable for this string.

    Returns 0.0 when the string is too short or too repetitive to judge.
    """
    if len(s) < 2:
        return 0.0
    distinct = len(set(s))
    if distinct < 2:
        return 0.0
    ceiling = math.log2(min(distinct, len(s)))
    if ceiling <= 0:
        return 0.0
    return _entropy(s) / ceiling


_SEQUENCE = "0123456789abcdefghijklmnopqrstuvwxyz"
_SEQUENCE_NEXT = dict(zip(_SEQUENCE, _SEQUENCE[1:], strict=False))
# Share of adjacent pairs that step through 0-9a-z, above which a string was
# typed as a run, and the shortest string judged. A random hex pair steps by
# chance one time in eight, so both bounds are set from measurement: over a
# million random strings of each credential alphabet at every length from 12
# to 64, none reached them except strings of digits alone, which are not judged
# (tests/test_enhanced_secrets.py re-checks this).
SEQUENCE_SHARE = 0.75
SEQUENCE_MIN_CHARS = 12


def _is_typed_sequence(s: str) -> bool:
    """
    True for `1234567890abcdef`, `abcdefghijklmnop`, `0123456789abcdef0123…`.

    The entropy ratio is measured against the characters the string uses, so
    a run that uses each of its characters once scores a perfect 1.0, and
    these read as key material. `TEST_TOKEN = "test-token-1234567890abcdef"`
    was reported as a token — its `test-` prefix was ignored because the run
    looked random — and so was a 37-character hex run as a Cloudflare key.
    """
    t = s.lower()
    # Digits alone step by chance one pair in five, often enough that a random
    # numeric secret could read as a run (2 in a million measured). Never
    # judged: a missed secret costs more than a reported placeholder.
    if len(t) < SEQUENCE_MIN_CHARS or t.isdigit():
        return False
    pairs = len(t) - 1
    steps = sum(
        1
        for a, b in zip(t, t[1:], strict=False)
        if _SEQUENCE_NEXT.get(a) == b or _SEQUENCE_NEXT.get(b) == a
    )
    return steps / pairs >= SEQUENCE_SHARE


def _looks_random(s: str) -> bool:
    """
    True when `s` is as close to random as its length and alphabet allow.

    The distinct-character floor is load-bearing: "abcabcabcabc" has a perfect
    entropy ratio (it uses its 3-symbol alphabet uniformly) but is obviously
    not a credential. Requiring breadth as well as uniformity rejects it, and
    a run typed along the keyboard's digits and letters is rejected too.
    """
    return (
        len(set(s)) >= MIN_DISTINCT_CHARS
        and _entropy_ratio(s) >= ENTROPY_RATIO_THRESHOLD
        and not _is_typed_sequence(s)
    )


def _redact(matched: str) -> str:
    """
    Safely redact a matched secret — never logs the value.

    A bare token (`ghp_…`, `AKIA…`) keeps its first and last four characters,
    which identify which credential to rotate. A keyword-anchored match keeps
    only the keyword: the old rule kept the last four characters of the whole
    match, and for `password = "…"` or `mysql://root:…@` those were the last
    three characters of the password plus its closing quote or `@`.
    """
    quoted = re.search(r"(['\"])([^'\"]+)\1", matched)
    if quoted:
        return matched[: quoted.start(2)][:40] + "****" + matched[quoted.end(2) :][:2]
    userinfo = re.match(r"([a-z+]+://[^:@/\s]+:)[^@\s]+@", matched, re.IGNORECASE)
    if userinfo:
        return userinfo.group(1) + "****@"
    assigned = re.match(r"(.*?[=:]\s*)\S+\s*$", matched, re.S)
    if assigned:
        return assigned.group(1).lstrip()[:40] + "****"
    if len(matched) < 20:
        return "***"
    return matched[:4] + ("*" * min(len(matched) - 8, 20)) + matched[-4:]


# Structurally-recognisable non-secrets. These are high-entropy by design and
# appear in ordinary diffs constantly, so the entropy heuristic alone flags them
# every time. Each is a *shape* a credential does not have:
#
#   - a hex digest of a standard length (git SHA, md5/sha1/sha256/sha512)
#   - a subresource/lockfile integrity value ("sha512-…", "sha256:…")
#   - a UUID
#   - a data: URI or an obvious base64 image blob
#
# Recognising the shape is safer than a denylist of values: it generalises to
# digests nobody has seen yet, and none of these shapes can encode a real
# credential without also matching one of the named PATTERNS above (which are
# checked first and are not affected by this).
_STRUCTURAL_NON_SECRETS = (
    # Bare hex digests at exactly the lengths real hash functions produce.
    re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE),  # md5
    re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE),  # sha1 / git object id
    re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE),  # sha256
    re.compile(r"^[0-9a-f]{128}$", re.IGNORECASE),  # sha512
    # Prefixed integrity values: npm lockfiles, SRI attributes, OCI digests.
    re.compile(r"^sha(1|256|384|512)[-:]", re.IGNORECASE),
    re.compile(r"^md5[-:]", re.IGNORECASE),
    # UUID / GUID.
    re.compile(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        re.IGNORECASE,
    ),
    # Encoded asset blobs.
    re.compile(r"^data:[a-z]+/[a-z0-9.+-]+;base64,", re.IGNORECASE),
    re.compile(r"^iVBORw0KGgo"),  # PNG magic bytes, base64-encoded
    re.compile(r"^/9j/"),  # JPEG magic bytes, base64-encoded
)


# Names that sit where a keyword pattern expects a value: an environment
# variable's NAME (`TOKEN_ENV_VAR = "GITHUB_PERSONAL_ACCESS_TOKEN"`), a dotted
# class path (`"rest_framework.authtoken.TokenAuthentication"`), a header name
# (`"X-Goog-Api-Key-Override-Header"`). Each passed the randomness gate and
# opened a "Rotate ALL exposed credentials NOW" issue. Letters only: a value
# with digits in it is not ruled out by these.
#
# Every segment must itself be word-shaped: lower_snake, UPPER_SNAKE, or
# camel/Pascal words in which each capital starts a word of 2+ lowercase
# letters. "Letters with dots" alone also matched random secrets such as
# `kRxrmiwARtSPrkoRGf.CDyfWzwgtYESweN`: about 1 Azure client secret in 1,600
# went unreported, which made test_real_secret_is_always_reported flaky.
_SEG = r"(?:[a-z_]+|[A-Z_]+|_?(?:[A-Z][a-z]{2,}|[a-z]{2,})(?:[A-Z][a-z]{2,})*)"
_HEADER_WORD = r"(?:[A-Z]+|[A-Z]?[a-z]+)"
_IDENTIFIER_SHAPES = (
    re.compile(r"^[A-Z]+(?:_[A-Z]+)+$"),
    re.compile(r"^[a-z]+(?:_[a-z]+)+$"),
    re.compile(r"^[a-z]+(?:[A-Z][a-z]{2,})+$"),
    re.compile(rf"^{_SEG}(?:\.{_SEG})+$"),
    re.compile(rf"^{_HEADER_WORD}(?:-{_HEADER_WORD}){{2,}}$"),
)


# A connection string's password that is a stand-in or a stock default, not a
# credential anyone issued: `<password>`, `${DB_PASS}`, `…`, `postgres:postgres`.
_DEFAULT_PASSWORDS = frozenset(
    {
        "password",
        "pass",
        "passwd",
        "secret",
        "changeme",
        "example",
        "postgres",
        "root",
        "admin",
        "user",
        "test",
        "guest",
        "mysql",
        "redis",
        "mongo",
        "default",
    }
)


def _connection_password_is_placeholder(matched: str) -> bool:
    m = re.search(r"://[^:@/\s]+:([^@\s]+)@", matched)
    if not m:
        return False
    pw = m.group(1)
    return (
        len(pw) < 4
        or bool(re.fullmatch(r"[<{\[(].*[>}\])]|\$\{?\w+\}?|%\(?\w+\)?s?|[x*.…]+", pw, re.I))
        or "…" in pw
        or pw.lower() in _DEFAULT_PASSWORDS
    )


def _is_identifier(value: str) -> bool:
    v = value.strip().strip("'\"")
    return any(p.match(v) for p in _IDENTIFIER_SHAPES)


def _is_structural_non_secret(value: str) -> bool:
    """
    True for values whose *shape* rules them out as a credential.

    Split from _is_false_positive so the reason a finding was suppressed stays
    legible: this is "that is a hash", not "that contains the word example".
    """
    v = value.strip()
    return any(p.search(v) for p in _STRUCTURAL_NON_SECRETS)


# Words that only ever appear in a value somebody typed as a stand-in. A real
# credential is issued by a provider and does not contain English instructions.
#
# Matched anywhere in the value, case-insensitively. That is safe because these
# are dictionary words: the chance a randomly issued key contains "replace_with"
# or "not_real" is negligible, and being wrong in this direction only means one
# missed placeholder, while being wrong in the other means an issue filed
# against a maintainer for a key that says REPLACE_ME.
# Matched as WHOLE WORDS after separators are normalised — never as
# substrings. `fake` appearing inside a provider's random tail is a
# coincidence; `fake` as its own word is someone's stand-in.
_PLACEHOLDER_WORDS = frozenset(
    {
        "placeholder",
        "example",
        "changeme",
        "replace",
        "insert",
        "your",
        "yourkey",
        "yourtoken",
        "dummy",
        "mock",
        "sample",
        "notreal",
        "fake",
        "redacted",
        "todo",
        "here",
        "abc123",
        "foobar",
        "xxx",
    }
)

# Checked against the separator-normalised value, for markers that are two
# words rather than one.
_PLACEHOLDER_PHRASES = (
    "not real",
    # "not a real credential" is how people actually write it, and the phrase
    # above misses it for the one word in between. This scanner opened a
    # CRITICAL "rotate ALL exposed credentials NOW" issue against the literal
    # string `bench-secret-not-a-real-credential`, while the same line with
    # `test-` instead of `bench-` was silently clean -- suppressed by the
    # unrelated prefix rule, not by anything the value said about itself.
    #
    # A false critical is not a harmless over-report: it is what teaches
    # people to close these unread.
    "not a real",
    "change me",
    "replace with",
    "insert key",
    "your key",
    "your token",
    "goes here",
    "key here",
    "token here",
)

_PLACEHOLDER_SHAPES = (
    re.compile(r"x{6,}", re.IGNORECASE),  # xxxxxxxx
    re.compile(r"^<[^>]{2,}>$"),  # <your-token>
    re.compile(r"\$\{[^}]+\}"),  # ${GITHUB_TOKEN}
    re.compile(r"\{\{[^}]+\}\}"),  # {{ secrets.X }}
    re.compile(r"^\*{4,}$"),  # ****
    re.compile(r"^(.)\1{7,}$"),  # the same character, repeated
)


# Prefix-anchored, not substring. "test" appearing somewhere inside a random
# key is plausible; a credential that BEGINS with "test-" was typed by a person.
# Anchoring is what makes this safe to apply to the value itself.
_PLACEHOLDER_PREFIXES = ("test-", "test_", "testing", "demo-", "demo_", "my-", "my_")


def _candidate_values(matched: str) -> list[str]:
    """
    The match, plus the quoted value inside it if there is one.

    Patterns are keyword-anchored, so `matched` is `API_KEY: "…"` rather than
    the credential. A prefix rule has to see the value, not the keyword in
    front of it.
    """
    values = [matched.strip()]
    quoted = re.findall(r"['\"]([^'\"]+)['\"]", matched)
    values.extend(q.strip() for q in quoted)
    # `KEY=value` with no quotes, as .env files are written.
    if "=" in matched:
        values.append(matched.split("=", 1)[1].strip())
    if ":" in matched:
        values.append(matched.split(":", 1)[1].strip().strip("\"'"))
    return [v for v in values if v]


def _words(value: str) -> set[str]:
    """
    The value as the words a human would have typed, lowercased.

    Separators are the ones people use in placeholders — `_`, `-`, `.`, spaces
    — so `REPLACE_WITH_RANDOM` yields {replace, with, random}. A provider's
    random tail yields ONE long token, which is the point.
    """
    return set(re.split(r"[^a-z0-9]+", value.lower())) - {""}


# A token this long that also looks random is key material. Real placeholders
# are typed by hand and their longest word is "placeholder" (11) — nobody types
# a 12-character random string as a stand-in for one.
_KEY_MATERIAL_CHARS = 12


def _has_key_material(candidate: str) -> bool:
    """
    True when the candidate contains a token that is itself real key material.

    This is the guard on every word heuristic below, and it exists because
    whole-word matching alone was not enough. Splitting on separators fixed
    words buried INSIDE a token, but a generated credential contains
    separators of its own, and the short fragments between them are words in
    exactly the sense _words() means:

        WlI3_DYSTkQuU2TWezrdcA-xxx_2GcmZ3E6O
                               ^^^ a whole word, and pure coincidence

    That is a real Docker Hub PAT, and it was silently dropped. So a
    placeholder word only counts when nothing else in the value looks like a
    secret: a human writing a stand-in writes ONLY stand-in text, never a
    17-character random string with one placeholder-shaped fragment in it.

    Mixed character classes are accepted alongside the entropy test because a
    short-but-mixed token (AbCd1234EfGh) is well above what anyone types by
    hand while sitting below the entropy floor tuned for longer strings.
    """
    for token in _words(re.sub(r"['\"]", " ", candidate)):
        if len(token) < _KEY_MATERIAL_CHARS:
            continue
        if _looks_random(token):
            return True
    # Case is destroyed by _words(); re-split the raw candidate to see it.
    for token in re.split(r"[^A-Za-z0-9]+", candidate):
        if len(token) < _KEY_MATERIAL_CHARS:
            continue
        if (
            any(c.islower() for c in token)
            and any(c.isupper() for c in token)
            and any(c.isdigit() for c in token)
        ):
            return True
    # The splits above break on every symbol, but `$ # ! @ %` are password
    # characters, not the separators a person types into a stand-in (`_ - .`
    # and space). `7FI0KWR$0P#BTGd$XXX$ygEr` fell apart into fragments too
    # short to count, and its `XXX` fragment then marked a random 24-character
    # password as a placeholder (2 in 800,000 generated passwords).
    for token in re.split(r"[\s'\"_.,/=:\-]+", candidate):
        if len(token) >= _KEY_MATERIAL_CHARS and _looks_random(token):
            return True
    return False


def _typed_words(value: str) -> set[str]:
    """
    Like _words(), but only tokens cased the way a person types a word —
    `your`, `YOUR`, `Your` — never `youR`. A random 24-character password
    that happened to begin `youR$` was read as the stand-in word "your" and
    dropped (about 1 in 20,000 generated passwords).
    """
    out = set()
    for tok in re.split(r"[^A-Za-z0-9]+", value):
        if tok and (tok.islower() or tok.isupper() or tok.istitle() or not tok.isalpha()):
            out.add(tok.lower())
    return out


def _has_placeholder_word(value: str) -> bool:
    """
    True when the value contains a stand-in WORD.

    Whole words only, and never when the value also carries key material.
    This was a substring check, and a substring check on English words is a
    false negative waiting to happen: a real GitHub token
    `ghp_...DJzpGFAKe` lowercases to a tail containing "fake", so a genuine
    credential was silently dropped. Measured at 1 in 30,000 — rare enough to
    pass review, common enough that CI found it, and in the one direction a
    secret scanner must never fail.
    """
    for candidate in _candidate_values(value):
        if _has_key_material(candidate):
            continue
        words = _typed_words(candidate)
        if any(tok in words for tok in _PLACEHOLDER_WORDS):
            return True
        # Multi-word markers like "not real" once separators are normalised.
        flat = " ".join(sorted(words))
        joined = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
        if any(phrase in joined for phrase in _PLACEHOLDER_PHRASES):
            return True
        if flat and candidate.lower().startswith(_PLACEHOLDER_PREFIXES):
            return True
    return False


def _has_placeholder_shape(value: str) -> bool:
    """
    True for a value whose SHAPE rules it out: `xxxxxxxx`, `<token>`,
    `${VAR}`, `****`. Unambiguous, so this applies to every pattern — no
    provider issues a credential of eight identical characters.
    """
    return any(
        p.search(candidate.strip())
        for candidate in _candidate_values(value)
        for p in _PLACEHOLDER_SHAPES
    )


def _is_placeholder(value: str) -> bool:
    """True for a value a human typed as a stand-in for a real credential."""
    return _has_placeholder_shape(value) or _has_placeholder_word(value)


# A literal shorter than this is an English word, not a distinctive value, and
# matching it as a substring hits real credentials by chance — the same defect
# that dropped a GitHub token containing "fake". Long entries (AWS's published
# AKIAIOSFODNN7EXAMPLE, the all-X placeholders) stay substring-matched: they
# are distinctive enough that a coincidence is not credible.
_DISTINCTIVE_LITERAL_CHARS = 12


def _matches_known_placeholder(value: str, word_rules: bool = True) -> bool:
    """True when the value is one of the documented non-secrets."""
    v_lower = value.lower()
    words = _words(value)
    for fp in FALSE_POSITIVE_VALUES:
        fp_lower = fp.lower()
        if len(fp_lower) >= _DISTINCTIVE_LITERAL_CHARS:
            if fp_lower in v_lower or v_lower in fp_lower:
                return True
        # Short entry: every word of it must appear as a word of the value.
        # Guarded by key material for the same reason _has_placeholder_word is
        # — "changeme" or "example" appearing as one token among several, in a
        # value that also carries a random 14-character string, is a
        # coincidence in the generated part, not a human's stand-in. The
        # long-literal branch above stays unguarded on purpose: a 12-character
        # distinctive literal like AWS's published AKIAIOSFODNN7EXAMPLE does
        # not turn up by chance, so key material is no excuse for it.
        elif word_rules and _words(fp) and _words(fp) <= words:
            return True
    return False


def _is_false_positive(value: str, word_rules: bool = True) -> bool:
    """
    Returns True if match is likely a false positive.

    `word_rules` is False for provider-anchored patterns — `ghp_`, `gsk_`,
    `AKIA`, `sk_live_`, `xoxb-`. That prefix IS the context: only the provider
    issues it, so a value carrying one is a credential no matter which English
    words its random tail happens to spell. Word heuristics there can only
    produce false negatives, and did.

    Shape rules and the explicit known-placeholder list still apply to
    everything, because no provider issues eight identical characters.
    """
    if _is_structural_non_secret(value):
        return True
    if word_rules and any(_is_identifier(v) for v in _candidate_values(value)[1:]):
        return True
    has_material = _has_key_material(value)
    if _matches_known_placeholder(value, word_rules=not has_material):
        return True
    if _has_placeholder_shape(value):
        return True
    return word_rules and not has_material and _has_placeholder_word(value)


# The two branches must not overlap: with `(?!\1).` a backslash could be read
# by either branch, so an unclosed string full of escapes (escaped JSON is
# common) had 2**n ways to fail -- 0.6 s at 22 escapes, hours at 40, and the
# whole scan stalled on one line. `[^\\\n]` leaves backslashes to `\\.` alone.
_STRING_LITERAL = re.compile(r"""(['"])(?:\\.|(?!\1)[^\\\n])*\1""")


def _is_test_line(line: str) -> bool:
    """Heuristic: skip lines that look like test fixtures or documentation.

    Only the code and its comment are read, never the inside of a string. The
    value is what is being judged, and a random password that happens to begin
    `MoCK#` is not a mock: `#` is a word boundary, so `\\bmock\\b` matched
    inside the string and every keyword pattern skipped the line. A stand-in
    VALUE is caught by the placeholder-word rules, which look at it properly.
    """
    line_lower = _STRING_LITERAL.sub(" ", line).lower()
    # Use word-boundary aware checks to avoid false matches inside tokens
    # e.g. "p4ssw0rd_t3st_fake" should not match "_fake" as a test marker
    test_markers = ["# example", "# test", "# demo", "# sample"]
    if any(m in line_lower for m in test_markers):
        return True
    # Word-boundary markers (standalone words only)
    word_markers = [r"\bmock\b", r"\bfake\b", r"\bdummy\b"]
    return any(re.search(m, line_lower) for m in word_markers)


# A PEM header on its own proves nothing. It appears verbatim in three places
# that are not leaks: a scanner's own ruleset (this file matched itself, at
# CRITICAL severity), a test fixture whose "key" is the word `test`, and any
# documentation showing the format. What makes it a leak is the key MATERIAL.
_PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_BODY_RE = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


def _pem_has_key_material(lines: list[str], index: int, matched: str) -> bool:
    """
    True when a PEM header is followed by something that looks like a key.

    A real private key is base64 over many lines, so the body is usually on the
    lines AFTER the header — requiring it on the same line would miss every
    genuine multi-line leak, which is far worse than the noise it removes.
    Both placements are checked: the remainder of this line (a key embedded in
    source with escaped newlines) and the next few added lines.
    """
    remainder = lines[index][1:].split(matched, 1)[-1]
    if _PEM_BODY_RE.search(remainder):
        return True

    for follow in lines[index + 1 : index + 6]:
        if not follow.startswith("+"):
            continue
        if _PEM_BODY_RE.search(follow[1:]):
            return True
    return False


def _matches_any(file_path: str, patterns: list[str]) -> bool:
    return any(re.search(p, file_path, re.IGNORECASE) for p in patterns)


def is_example_path(file_path: str) -> bool:
    """A file that exists to hold stand-in values. Not scanned at all."""
    return bool(file_path) and _matches_any(file_path, EXAMPLE_FILE_PATTERNS)


def is_prose_path(file_path: str) -> bool:
    """Documentation or plain text. Scanned, identifiable patterns only."""
    return (
        bool(file_path)
        and not is_example_path(file_path)
        and _matches_any(file_path, PROSE_FILE_PATTERNS)
    )


def is_low_signal_path(file_path: str) -> bool:
    """Either of the above — anywhere the weak patterns are not trusted."""
    return is_example_path(file_path) or is_prose_path(file_path)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _new_file_line_numbers(lines: list[str]) -> list[int]:
    """
    For each line of a patch, its line number in the new file (meaningful for
    `+` lines). Without a hunk header — a bare snippet — the position in the
    text is the best there is. The report used the position in the PATCH,
    so a token on file line 102 was reported on "line 4".
    """
    numbers, current, seen_hunk = [], 0, False
    for index, line in enumerate(lines, 1):
        hunk = _HUNK.match(line)
        if hunk:
            current, seen_hunk = int(hunk.group(1)), True
            numbers.append(current)
            continue
        if not seen_hunk:
            numbers.append(index)
            continue
        numbers.append(current)
        if line.startswith("+") or line.startswith(" ") or line == "":
            current += 1
    return numbers


def scan_diff(diff: str, file_path: str = "") -> list[SecretFinding]:
    """
    Scan a git diff for secrets. Returns list of SecretFinding.
    Same API as original secrets.py — drop-in replacement.

    On a low-signal path this scans with the high-specificity patterns only,
    rather than not scanning at all.

    It used to `return []` immediately for anything matching
    FALSE_POSITIVE_FILE_PATTERNS, which is every `.md`, every `.txt`, and
    everything under `docs/`. A real `AKIA…` key in `credentials.txt`, a real
    `ghp_…` token pasted into `README.md` — the two most ordinary ways a
    credential actually reaches a public repository — were both invisible to
    the one feature advertised as "secret detection on every push to every
    branch".

    The exclusions exist for a good reason and are kept, but they are applied
    where the noise is. `entropy_required` already marks the patterns that
    need context to be believed; the rest match a fixed vendor prefix and a
    fixed length, so nothing but a GitHub token looks like `ghp_` and 36
    characters. Those are reported wherever they appear. A placeholder in a
    tutorial still is not, because a placeholder does not carry a real prefix.
    """
    findings: list[SecretFinding] = []
    for hit in _iter_hits(diff, file_path, dedupe=True):
        findings.append(
            SecretFinding(
                pattern_name=hit.name,
                line_number=hit.file_line,
                severity=hit.severity,
                redacted_match=_redact(hit.matched),
                file_path=file_path,
                entropy=hit.entropy,
                confidence=hit.confidence,
            )
        )
        if hit.confidence == "high":
            log.warning(
                f"secret.detected pattern={hit.name} severity={hit.severity} "
                f"line={hit.file_line} file={file_path or 'unknown'}"
            )
    return findings


class SecretMatch(NamedTuple):
    """
    One credential on one added line, as the scanner matched it.

    `matched` IS the credential (or the keyword and credential together). It
    exists for masking text before it leaves the deployment and must never be
    logged, stored or shown: SecretFinding, which carries only a redacted
    form, is the reporting type.
    """

    position: int  # 1-based line of the scanned text
    file_line: int  # line in the new file (the position, without a hunk header)
    name: str
    severity: str
    matched: str
    confidence: str
    entropy: float
    # "token": the match is the credential (a vendor prefix, a JWT, an
    # unclassified high-entropy string). "keyword": the match also holds the
    # key name or keyword that identified it (`password = "…"`, a connection
    # string's `scheme://user:`), so only part of it is secret. "pem": a
    # private-key header; the key itself is on the lines after it.
    kind: str


def secret_matches(diff: str, file_path: str = "") -> list[SecretMatch]:
    """
    Every credential on every added line of `diff` — a value repeated on later
    lines is returned for each of them.

    scan_diff() reports a value once per diff, which is right for a report and
    wrong for masking: a key pasted on two lines was masked on the first and
    sent to the model provider as it was on the second. For masking only; see
    SecretMatch.
    """
    return list(_iter_hits(diff, file_path, dedupe=False))


def _one_per_credential(hits: list[tuple[tuple[int, int], "SecretMatch"]]) -> list["SecretMatch"]:
    """
    Drop a keyword match that wholly contains a token match on the same line,
    or that overlaps a keyword match already kept.

    `token: "eyJ…"` is one credential, and it was reported twice — as a
    Generic Token and as a JWT — so a report listed two findings for one
    value. The token pattern names what the credential is; the keyword match
    around it adds nothing. Only for reporting: masking keeps every match.
    """
    tokens = [span for span, h in hits if h.kind == "token"]
    kept: list[SecretMatch] = []
    kept_keyword: list[tuple[int, int]] = []
    for span, h in hits:
        if h.kind == "keyword":
            if any(span[0] <= t0 and t1 <= span[1] for t0, t1 in tokens):
                continue
            # Two keyword patterns over one value (`API_TOKEN = "<64 hex>"` is
            # both a Hex Token and a Generic Token). PATTERNS lists the more
            # specific first, so the first one kept names it.
            if any(span[0] < k1 and k0 < span[1] for k0, k1 in kept_keyword):
                continue
            kept_keyword.append(span)
        kept.append(h)
    return kept


def _iter_hits(diff: str, file_path: str, dedupe: bool):
    """
    The scan itself, shared by scan_diff() and secret_matches(). `dedupe`
    skips a value already matched earlier in the diff.
    """
    if is_example_path(file_path):
        log.debug(f"secret_scan.skipped_example_file path={file_path}")
        return

    low_signal = is_prose_path(file_path)
    if low_signal:
        log.debug(f"secret_scan.high_specificity_only path={file_path}")

    seen_matches: set[str] = set()  # Deduplicate within same diff
    # New-file lines that already hold a finding. The unclassified-entropy
    # pass below skips them.
    found_on: set[int] = set()
    lines = diff.split("\n")  # "\n" only — see patch_parser.diff_lines
    file_lines = _new_file_line_numbers(lines)

    for lineno, line in enumerate(lines, 1):
        # Only scan added lines (git diff format: lines starting with +)
        if not line.startswith("+"):
            continue

        content = line[1:]  # Remove leading +

        # A line that SAYS it is a test or an example. This used to skip the
        # line before any pattern ran, so `GITHUB_TOKEN = "ghp_…"  # test
        # token for CI` and `AKIA…  # example from prod config` were never
        # reported. A comment is not evidence about a vendor-prefixed token;
        # it only discounts the weak, keyword-anchored patterns below.
        test_line = _is_test_line(content)
        line_hits: list[tuple[tuple[int, int], SecretMatch]] = []

        # ── Pattern matching ──────────────────────────────────────────────
        for name, pattern, severity, entropy_required in PATTERNS:
            # On a low-signal path, only the patterns that identify a
            # credential on their own are trusted. The keyword-anchored ones
            # are exactly the noise these paths were excluded for.
            if low_signal and entropy_required:
                continue
            if test_line and entropy_required:
                continue
            match = re.search(pattern, content)
            if not match:
                continue

            matched = match.group(0)

            # Skip duplicates within same diff
            if dedupe and matched in seen_matches:
                continue

            if name == "Connection String" and _connection_password_is_placeholder(matched):
                continue

            # Skip false positives. `entropy_required` marks the patterns with
            # weak context — "api_key = ..." could be anything — which are the
            # only ones where guessing from English words is warranted.
            if _is_false_positive(matched, word_rules=entropy_required):
                continue

            # A PEM header with no key material after it is a format string,
            # not a credential.
            if _PEM_HEADER_RE.fullmatch(matched) and not _pem_has_key_material(
                lines, lineno - 1, matched
            ):
                continue

            # Entropy gate for patterns that require it. These patterns are all
            # keyword-anchored ("aws...secret", "datadog...", "password="), so
            # the gate only has to separate a real credential from a placeholder
            # sitting in the same position — not to find secrets on its own.
            if entropy_required:
                value_match = re.search(r"['\"]([^'\"]{16,})['\"]", matched)
                bare = re.search(r"[=:]\s*([^\s'\"]{16,})\s*$", matched)
                if value_match:
                    check_str = value_match.group(1)
                elif bare:
                    check_str = bare.group(1)
                else:
                    check_str = matched
                if not _looks_random(check_str):
                    continue  # Not random enough → placeholder or example

            if _PEM_HEADER_RE.fullmatch(matched):
                kind = "pem"
            elif entropy_required or name == "Connection String":
                kind = "keyword"
            else:
                kind = "token"
            line_hits.append(
                (
                    match.span(),
                    SecretMatch(
                        position=lineno,
                        file_line=file_lines[lineno - 1],
                        name=name,
                        severity=severity,
                        matched=matched,
                        confidence="high",
                        entropy=_entropy(matched),
                        kind=kind,
                    ),
                )
            )

        for hit in _one_per_credential(line_hits) if dedupe else [h for _, h in line_hits]:
            seen_matches.add(hit.matched)
            found_on.add(hit.file_line)
            yield hit

        # ── Entropy-only detection (catch novel secrets) ──────────────────
        #
        # Skipped entirely on a low-signal path. This branch has no vendor
        # prefix to lean on — it reports a string for looking random — and a
        # random-looking string is precisely what a fixture, a sample payload
        # or a `.env.example` is supposed to contain. It is the single largest
        # source of noise these paths were excluded for, so it is the one
        # detector that stays off there while the identifiable patterns above
        # keep running.
        line_matched = file_lines[lineno - 1] in found_on
        if not line_matched and not low_signal and not test_line:
            tokens = re.findall(r"['\"]([a-zA-Z0-9+/=_\-]{20,})['\"]", content)
            for token in tokens:
                if dedupe and token in seen_matches:
                    continue
                if _is_false_positive(token):
                    continue
                # Deliberately stricter than the keyword-anchored gate above:
                # this branch has no context to lean on, so it is the one that
                # can invent a finding out of an ordinary random-looking string.
                #
                # The distinct-character floor of 20 is what keeps digests out.
                # Hex tops out at 16 distinct symbols, so a git SHA, an md5, a
                # sha256 or a lockfile integrity value can never clear it — and
                # a real credential with no recognisable prefix and only 16
                # distinct characters is not something this heuristic should be
                # guessing at anyway.
                if (
                    len(set(token)) >= 20
                    and _entropy_ratio(token) >= 0.95
                    and not _is_typed_sequence(token)
                ):
                    seen_matches.add(token)
                    found_on.add(file_lines[lineno - 1])
                    yield SecretMatch(
                        position=lineno,
                        file_line=file_lines[lineno - 1],
                        name="High Entropy String (unclassified)",
                        severity="medium",
                        matched=token,
                        confidence="medium",
                        entropy=round(_entropy(token), 2),
                        kind="token",
                    )


def format_findings(findings: list[SecretFinding], repo: str) -> str:
    """Format findings as a GitHub comment. Same API as original."""
    if not findings:
        return ""

    critical = [f for f in findings if f.severity == "critical"]
    high = [f for f in findings if f.severity == "high"]
    medium = [f for f in findings if f.severity == "medium"]

    severity_summary = []
    if critical:
        severity_summary.append(f"🚨 {len(critical)} CRITICAL")
    if high:
        severity_summary.append(f"🔴 {len(high)} HIGH")
    if medium:
        severity_summary.append(f"🟡 {len(medium)} MEDIUM")

    lines = [
        "## 🚨 Secret Detection Alert\n",
        f"**{len(findings)} potential secret(s) detected:** {' | '.join(severity_summary)}\n",
        "> ⚠️ **Immediate action required:** Rotate ALL exposed credentials NOW.",
        "> Assume they are compromised — they may have been indexed by secret scanners.\n",
        "| Line | Type | Severity | Confidence | Redacted Match |",
        "|------|------|----------|------------|----------------|",
    ]

    sev_order = {"critical": 0, "high": 1, "medium": 2}
    for f in sorted(findings, key=lambda x: sev_order.get(x.severity, 3)):
        sev_emoji = {"critical": "🚨", "high": "🔴", "medium": "🟡"}.get(f.severity, "⚪")
        conf_badge = "✅ High" if f.confidence == "high" else "⚠️ Medium"
        file_info = f" (`{f.file_path}`)" if f.file_path else ""
        lines.append(
            f"| {f.line_number}{file_info} | {f.pattern_name} | "
            f"{sev_emoji} `{f.severity}` | {conf_badge} | "
            f"`{f.redacted_match}` |"
        )

    lines += [
        "",
        "### 🔧 How to fix",
        "1. **Rotate** the exposed credential immediately (revoke + regenerate)",
        "2. **Remove** from git history: `git filter-repo --path <file> --invert-paths`",
        "3. **Add to `.gitignore`** and use environment variables instead",
        "4. **Audit** access logs for unauthorized use of the exposed credential",
        "",
        "> 🔒 Use a secrets manager (GitHub Secrets, Vault, AWS SSM) — never hardcode credentials.",
    ]

    return "\n".join(lines)
