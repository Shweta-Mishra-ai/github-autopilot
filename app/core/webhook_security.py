"""
app/core/webhook_security.py
V5 — Security hardening pass.

FIXES vs V4:
  1. WEBHOOK_SECRET frozen at import: verify_signature() now reads from
     os.environ on every call instead of using the module-level constant.
     Rotating the secret no longer requires a full redeploy.
  2. Content-Length bypass: verify_webhook() now checks len(request.data)
     instead of the Content-Length header. A missing or spoofed header can no
     longer let an oversized body bypass the size check.
  3. X-Forwarded-For IP spoofing: the rate-limit address is taken from the
     trusted end of the chain rather than the client-supplied end. How much of
     the chain is trustworthy is a property of the DEPLOYMENT, not of this
     code, so it is configured via TRUSTED_PROXY_HOPS (default 1, matching
     Render). At 0 the header is ignored entirely — which is the correct and
     necessary setting for a deployment with no proxy, where the whole header
     is attacker-controlled.
  4. In-memory IP dict memory leak: addresses are swept once their window goes
     idle. The earlier attempt appended the current timestamp before testing
     the window for emptiness, so the window was never empty and the delete
     branch was unreachable.
  5. startup_check() now also validates GITHUB_APP_ID (numeric) and
     GITHUB_PRIVATE_KEY (non-empty). Auth failures at request time are now
     caught at boot instead.
"""

import hashlib
import hmac
import logging
import os
import time
import threading

log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

MAX_PAYLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_AGE_SECONDS = 300  # Reject webhooks older than 5 minutes


def _ip_rate_limit() -> int:
    """
    Requests allowed per source IP per minute. Default 100.

    Configurable because the default is the binding constraint on throughput
    and there was no way to change it without editing this file.

    Measured with scripts/loadtest.py against gunicorn as production runs it
    (one worker, eight threads, real Redis): the ingest path itself accepts
    ~320 requests/second at a p95 of 81ms. This limit caps the sustained rate
    at 100 per minute — under two per second. The pipeline is not the
    bottleneck; this number is, by a factor of roughly 190.

    That is the right default for an endpoint exposed to the internet, but it
    deserves to be a decision rather than a constant, for one reason specific
    to this application: GitHub delivers every webhook for every installation
    from its own small IP range. Each source address is therefore shared by all
    of an organisation's repositories, so a busy org consumes one bucket
    between them. GitHub does NOT retry a 429 by itself; the event is recovered
    only because app/github/redelivery.py asks GitHub to redeliver failed
    deliveries (every 10 minutes, up to twice per event). Work is delayed, and
    the operator watching it had no knob.

    Read at call time so it can be changed without a redeploy on hosts that
    allow it.
    """
    raw = os.environ.get("WEBHOOK_IP_RATE_LIMIT", "").strip()
    if not raw:
        return 100
    try:
        value = int(raw)
    except ValueError:
        log.warning(f"webhook_security.bad_ip_rate_limit value={raw!r} — using 100")
        return 100
    if value < 1:
        log.warning(f"webhook_security.ip_rate_limit_too_low value={value} — using 100")
        return 100
    return value


# Kept as a module attribute: existing code and tests read it directly, and a
# few patch it. It is the default; _ip_rate_limit() is what the limiter calls.
IP_RATE_LIMIT = 100


# ── Startup check ─────────────────────────────────────────────────────────────


def startup_check():
    """
    Call once at application startup. Raises RuntimeError on any missing or
    obviously invalid credential. Fail loud at boot, not silently per-request.
    """
    errors = []

    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    if not secret:
        errors.append("GITHUB_WEBHOOK_SECRET is not set. Webhooks cannot be verified.")
    elif len(secret) < 20:
        log.warning(
            f"webhook_security.weak_secret: only {len(secret)} chars. Use 32+ random chars."
        )

    app_id = os.environ.get("GITHUB_APP_ID", "")
    if not app_id:
        errors.append("GITHUB_APP_ID is not set.")
    elif not app_id.strip().isdigit():
        # Not echoed: a value pasted into the wrong variable (a private key,
        # a token) would otherwise be written into the boot log.
        errors.append(
            f"GITHUB_APP_ID must be numeric; it is set to a {len(app_id)}-character "
            "value that is not a number."
        )

    private_key = os.environ.get("GITHUB_PRIVATE_KEY", "")
    if not private_key:
        errors.append("GITHUB_PRIVATE_KEY is not set.")
    elif "BEGIN" not in private_key:
        errors.append("GITHUB_PRIVATE_KEY does not look like a PEM key (missing 'BEGIN' marker).")

    if errors:
        raise RuntimeError("Startup validation failed:\n  - " + "\n  - ".join(errors))

    # ── Non-fatal warnings — surface config gaps that weaken security but
    #    should not block boot (the endpoints fail closed / degrade safely). ──
    if not os.environ.get("METRICS_AUTH_TOKEN", "").strip():
        log.warning(
            "webhook_security.metrics_unauthed: METRICS_AUTH_TOKEN is NOT set — "
            "/health, /metrics, /graph.json and /setup/doctor refuse every request "
            "in production (and are open in local development). Set a strong "
            "random value to read them and to use the dashboard."
        )
    if not os.environ.get("MCP_API_KEY", "").strip():
        log.warning(
            "webhook_security.mcp_unconfigured: MCP_API_KEY is NOT set — the /mcp "
            "endpoint is fail-closed (returns 503) so the IDE plugin will NOT work "
            "until you set it."
        )

    log.info("webhook_security.startup_ok: all credentials validated.")


# ── Signature verification ────────────────────────────────────────────────────


def _get_webhook_secret() -> bytes:
    """
    Read GITHUB_WEBHOOK_SECRET from env on every call.

    FIXED: V4 stored this as a module-level constant WEBHOOK_SECRET, so
    rotating the secret required a full redeploy. Now we read from env each
    time — zero-downtime secret rotation is possible.
    """
    return os.environ.get("GITHUB_WEBHOOK_SECRET", "").encode()


def verify_signature(payload_bytes: bytes, signature_header: str) -> bool:
    """
    Constant-time HMAC-SHA256 verification.
    FAIL CLOSED: returns False if GITHUB_WEBHOOK_SECRET is empty.
    """
    secret = _get_webhook_secret()
    if not secret:
        log.error(
            "webhook_security.no_secret: GITHUB_WEBHOOK_SECRET is empty — REJECTING all webhooks."
        )
        return False

    if not signature_header or not signature_header.startswith("sha256="):
        log.warning("webhook_security.missing_signature")
        return False

    expected = "sha256=" + hmac.new(secret, payload_bytes, hashlib.sha256).hexdigest()

    # Bytes: a str holding any non-ASCII character makes compare_digest raise
    # TypeError, which turned a forged signature into a 500 — and GitHub
    # redelivers on a 5xx.
    ok = hmac.compare_digest(expected.encode("utf-8"), signature_header.encode("utf-8"))
    if not ok:
        log.warning("webhook_security.invalid_signature")
    return ok


# ── Timestamp / replay protection ─────────────────────────────────────────────


def verify_timestamp(headers: dict) -> bool:
    """
    Reject webhooks older than MAX_AGE_SECONDS when a timestamp header is present.
    GitHub does not consistently send a timestamp — idempotency (delivery ID
    dedup) handles replay protection for the common case.
    """
    # Case-insensitive: the caller passes dict(request.headers), and
    # Werkzeug spells it "X-Github-Event-Time", so the exact-case lookup
    # never matched and this check never ran.
    lowered = {str(k).lower(): v for k, v in (headers or {}).items()}
    ts_header = lowered.get("x-github-event-time") or lowered.get("x-timestamp")
    if not ts_header:
        return True

    try:
        event_ts = int(ts_header)
        age = time.time() - event_ts
        if age > MAX_AGE_SECONDS:
            log.warning(
                f"webhook_security.replay_attempt age={int(age)}s "
                f"max={MAX_AGE_SECONDS}s — rejecting"
            )
            return False
        if age < -30:
            log.warning(f"webhook_security.future_timestamp age={age:.0f}s — rejecting")
            return False
    except (ValueError, TypeError):
        pass

    return True


# ── IP extraction — spoofing-resistant ────────────────────────────────────────


# How many reverse proxies sit in front of this app. Render is one, which is
# why that is the default and why nothing changes for the standard deployment.
#
# It has to be configurable, and it has to be able to be zero. Taking the last
# X-Forwarded-For entry is spoofing-resistant ONLY when a trusted proxy wrote
# that entry. With no proxy in front, remote_addr is already the real client
# and the entire header is attacker-controlled — so trusting it unconditionally
# means an attacker picks their own rate-limit bucket by sending a header, and
# picks a *different* one on every request. This module's docstring claimed
# spoofing was fixed; it was fixed for Render and nowhere else.
#
#   TRUSTED_PROXY_HOPS=0  no proxy — use remote_addr, ignore XFF entirely
#   TRUSTED_PROXY_HOPS=1  one proxy (Render, Fly, most PaaS) — default
#   TRUSTED_PROXY_HOPS=2  e.g. Cloudflare in front of a PaaS router
TRUSTED_PROXY_HOPS_ENV = "TRUSTED_PROXY_HOPS"
DEFAULT_TRUSTED_PROXY_HOPS = 1


def _trusted_proxy_hops() -> int:
    """Read per call so it can be changed without a redeploy, like the secret."""
    try:
        return max(0, int(os.environ.get(TRUSTED_PROXY_HOPS_ENV, DEFAULT_TRUSTED_PROXY_HOPS)))
    except (TypeError, ValueError):
        return DEFAULT_TRUSTED_PROXY_HOPS


def _get_client_ip(request) -> str:
    """
    The client address to rate-limit on, resisting X-Forwarded-For spoofing.

    A proxy APPENDS the address it saw, so the chain reads
    [client-supplied…, seen-by-outer-proxy, …, seen-by-inner-proxy]. With N
    trusted proxies the honest value is the Nth entry from the right; anything
    to its left was written by someone we do not trust and is ignored.

    Falls back to remote_addr whenever the header is absent, empty, or shorter
    than the configured chain — a chain that is too short means the request did
    not come through the proxies we expect, which is not a reason to trust it
    more.
    """
    hops = _trusted_proxy_hops()
    remote = request.remote_addr or "unknown"
    xff = request.headers.get("X-Forwarded-For", "")
    parts = [p.strip() for p in xff.split(",") if p.strip()] if xff else []
    _record_chain_length(len(parts))

    if hops == 0:
        return remote
    if not parts:
        return remote
    if len(parts) < hops:
        log.debug(f"webhook_security.short_forwarded_chain entries={len(parts)} expected>={hops}")
        return remote
    return parts[-hops]


# ── Is TRUSTED_PROXY_HOPS actually right? ─────────────────────────────────────
#
# Getting this wrong is silent in both directions. Too high and every request
# falls back to remote_addr, so the whole deployment shares one rate-limit
# bucket. Too low and we trust an entry a client may have written, which is
# the spoofing this setting exists to prevent. Nothing told the operator
# either way: the mismatch was logged at DEBUG, which nobody reads.
#
# So record what the traffic actually looks like and let /setup/doctor compare
# it against the configured value. This is evidence, like the capability
# probes -- not a guess about the operator's topology.
#
# Deliberately lock-free. This runs on the webhook path, the counters are a
# diagnostic, and a racing increment loses a count rather than corrupting one.
# Paying for a lock on every request to make a rounding-error accurate would
# be the wrong trade.
_MAX_TRACKED_CHAIN = 8
_chain_observations = [0] * (_MAX_TRACKED_CHAIN + 1)


def _record_chain_length(length: int) -> None:
    index = min(length, _MAX_TRACKED_CHAIN)
    _chain_observations[index] += 1


def forwarded_chain_observations() -> dict[int, int]:
    """
    How many requests arrived with an X-Forwarded-For chain of each length.

    Key 0 means the header was absent or empty. The final key is a ceiling:
    longer chains are counted there.
    """
    return {i: n for i, n in enumerate(_chain_observations) if n}


def trusted_proxy_hops() -> int:
    """The configured hop count. Public accessor for diagnostics."""
    return _trusted_proxy_hops()


def proxy_configuration_verdict() -> tuple[str, str]:
    """
    ("ok" | "warn" | "unknown", explanation) — judged against real traffic.

    Says "unknown" rather than guessing when no request has been seen yet: a
    verdict with no evidence behind it is exactly what this module refuses to
    produce elsewhere.
    """
    seen = forwarded_chain_observations()
    hops = _trusted_proxy_hops()
    total = sum(seen.values())
    if not total:
        return "unknown", (
            f"TRUSTED_PROXY_HOPS={hops}, but no request has reached the webhook "
            f"yet, so there is nothing to check it against."
        )

    usable = sum(n for length, n in seen.items() if length >= hops and length > 0)
    typical = max(seen, key=lambda k: seen[k])

    if hops == 0:
        if typical > 0:
            return "warn", (
                f"TRUSTED_PROXY_HOPS=0, so X-Forwarded-For is ignored and every "
                f"client is bucketed by remote_addr — but {seen[typical]} of "
                f"{total} requests arrived with a {typical}-entry chain, which "
                f"means there IS a proxy in front. With a proxy, remote_addr is "
                f"the proxy, so the whole internet shares one rate-limit bucket. "
                f"Set TRUSTED_PROXY_HOPS={typical}."
            )
        return "ok", (
            "TRUSTED_PROXY_HOPS=0 and no request has carried an "
            "X-Forwarded-For header. Consistent with a directly exposed app."
        )

    if usable == 0:
        return "warn", (
            f"TRUSTED_PROXY_HOPS={hops}, but none of the {total} requests seen "
            f"carried a chain that long (most common length: {typical}). Every "
            f"one fell back to remote_addr, so rate limiting is not per-client. "
            f"Set TRUSTED_PROXY_HOPS={typical} if that is your real topology, "
            f"or 0 if nothing proxies this app."
        )

    if typical > hops:
        return "warn", (
            f"TRUSTED_PROXY_HOPS={hops}, but the most common chain has "
            f"{typical} entries. If {typical} proxies really do append to it, "
            f"entry -{hops} was written by one of them and is trustworthy; if "
            f"only {hops} do, the extra entries came from the client and the "
            f"one being trusted is attacker-chosen. Confirm which, and set this "
            f"to the number of proxies that actually append."
        )

    return "ok", (
        f"TRUSTED_PROXY_HOPS={hops} matches the observed traffic "
        f"({usable} of {total} requests carried a usable chain)."
    )


# ── IP Rate Limiting (sliding window) ─────────────────────────────────────────

_ip_counts: dict[str, list] = {}
_ip_lock = threading.Lock()

# Whether the limiter is running without Redis. Logging that on every request
# does not make it more true, only less readable — and this is the webhook
# path, so "every request" is the busiest thing in the process.
_rl_in_fallback = False

# Amortised sweep of IPs nobody has seen in a while. Without it the dict grows
# once per distinct source address, forever: the old code tried to delete empty
# windows, but appended the current timestamp *before* testing for emptiness,
# so the window was never empty and the delete branch could not run.
_last_sweep = 0.0
_SWEEP_INTERVAL = 60.0

# Hard cap on addresses tracked at once. The sweep only drops addresses idle
# for a full window, so within one window nothing bounded the dict: this path
# runs BEFORE the signature check, and while Redis is down every distinct
# source address -- or every forged X-Forwarded-For value, if the proxy hop
# count is wrong -- added an entry. At the cap the least recently seen address
# is evicted rather than the new one refused: refusing would let whoever
# filled the table turn away GitHub's own deliveries, and evicting only resets
# a window, which an attacker rotating addresses gets for free anyway.
_IP_MAX_TRACKED = 10_000


def check_ip_rate_limit(ip: str) -> bool:
    """
    Sliding window rate limit, WEBHOOK_IP_RATE_LIMIT requests per 60 seconds.
    Prefers Redis for multi-worker correctness. Falls back to in-memory.

    The environment wins unless IP_RATE_LIMIT has been reassigned in-process,
    which is how the tests pin a small limit without setting a variable.
    """
    limit = IP_RATE_LIMIT if IP_RATE_LIMIT != 100 else _ip_rate_limit()
    try:
        from app.core.redis_client import get_redis, is_redis_available

        if is_redis_available():
            r = get_redis()
            key = f"webhook_rl:{ip}:{int(time.time() // 60)}"
            count = r.incr(key)
            r.expire(key, 60)
            ok = int(count) <= limit
            if not ok:
                log.warning(f"webhook_security.rate_limit_redis ip={ip} count={count}")
            return ok
    except Exception as e:
        _rate_limit_fallback_once(e)

    # In-memory sliding window fallback
    now = time.time()
    with _ip_lock:
        _sweep_stale_ips(now)

        window = [t for t in _ip_counts.get(ip, []) if now - t < 60]
        ok = len(window) < limit

        # Only record requests that are actually allowed. Appending while over
        # the limit let a flooding IP grow its own window without bound for a
        # full minute — the limiter paying for the flood it is refusing.
        if ok:
            window.append(now)

        # Popped and re-inserted, not reassigned: reassigning keeps a key's
        # place, and the dict's order is what makes the oldest entry the least
        # recently seen one, so eviction below is O(1).
        _ip_counts.pop(ip, None)
        if window:
            while len(_ip_counts) >= _IP_MAX_TRACKED:
                _ip_counts.pop(next(iter(_ip_counts)))
            _ip_counts[ip] = window

        if not ok:
            log.warning(f"webhook_security.rate_limit_memory ip={ip} count={len(window)}")
        return ok


def _rate_limit_fallback_once(exc: Exception) -> None:
    """Log the drop to in-memory limiting once per episode, not per request."""
    global _rl_in_fallback
    if not _rl_in_fallback:
        _rl_in_fallback = True
        log.warning(
            f"webhook_security.rate_limit_memory_fallback ({exc}) — the limit is "
            "per-process until Redis returns, so N workers allow N times the "
            "configured rate. Logged once, not per request."
        )


def _sweep_stale_ips(now: float) -> None:
    """
    Drop IPs with no request in the last window. Caller holds _ip_lock.

    Amortised: at most once per _SWEEP_INTERVAL, so the O(addresses) pass is
    not paid on every webhook. Without any sweep the dict gains an entry per
    distinct source address and never loses one — a public endpoint is scanned
    by a lot of addresses that never come back.
    """
    global _last_sweep
    if now - _last_sweep < _SWEEP_INTERVAL:
        return
    _last_sweep = now
    stale = [addr for addr, win in _ip_counts.items() if not win or now - win[-1] >= 60]
    for addr in stale:
        del _ip_counts[addr]
    if stale:
        log.debug(f"webhook_security.rate_limit_swept addresses={len(stale)}")


# ── Bot loop prevention ────────────────────────────────────────────────────────

BOT_SENDER_TYPES = {"Bot", "bot"}
BOT_LOGIN_SUFFIXES = ("[bot]",)
OWN_BOT_LOGINS = {
    "ai-repo-manager[bot]",
    "github-autopilot[bot]",
}


def is_bot_sender(payload: dict) -> bool:
    """Returns True if webhook was triggered by a bot — prevents loops."""
    sender = payload.get("sender", {})
    sender_type = sender.get("type", "")
    sender_login = sender.get("login", "")

    if sender_type in BOT_SENDER_TYPES:
        return True
    if any(sender_login.endswith(suf) for suf in BOT_LOGIN_SUFFIXES):
        return True
    return sender_login in OWN_BOT_LOGINS


# ── Full verification pipeline ────────────────────────────────────────────────


def verify_webhook(request) -> tuple[bool, str]:
    """
    Full webhook verification pipeline. Returns (ok, error_message).

    Checks (in order):
    1. Payload size  — checked against actual body bytes, not Content-Length header
    2. IP rate limit — using spoofing-resistant IP extraction
    3. HMAC signature
    4. Timestamp / replay protection
    """
    # 1. Payload size — use len(request.data) not Content-Length header
    #    FIXED: Content-Length is optional; a missing header let large bodies through.
    payload_bytes = request.data
    if len(payload_bytes) > MAX_PAYLOAD_BYTES:
        return False, "Payload too large"

    # 2. IP rate limit — spoofing-resistant extraction
    client_ip = _get_client_ip(request)
    if not check_ip_rate_limit(client_ip):
        return False, "Too many requests"

    # 3. HMAC signature
    sig = request.headers.get("X-Hub-Signature-256", "")
    if not verify_signature(payload_bytes, sig):
        return False, "Invalid signature"

    # 4. Timestamp / replay
    if not verify_timestamp(dict(request.headers)):
        return False, "Webhook too old or timestamp invalid"

    return True, ""
