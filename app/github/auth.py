"""
GitHub Auth - app/github/auth.py
V4: Thread-safe installation token caching.

FIXED (BUG 10 + LOOPHOLE 5):
  Added threading.Lock to prevent race condition.
  Old bug: Thread A and Thread B both see cache miss simultaneously
           → both make token requests → 1 wasted API call + JWT generation.
  Fix: Lock ensures only one thread fetches at a time.

Token validity: GitHub issues 1-hour tokens.
Cache duration: 50 minutes (10 min buffer before expiry).
"""

import os
import time
import logging
import threading

import jwt
import requests

log = logging.getLogger(__name__)

APP_ID = os.environ.get("GITHUB_APP_ID", "")
PRIVATE_KEY = os.environ.get("GITHUB_PRIVATE_KEY", "").replace("\\n", "\n")

_token_cache: dict = {}
# A token is handed out only while more than this many seconds of it are left.
_TOKEN_MIN_LEFT = 300
# Bounded. A token was kept after it could no longer be handed out, and nothing
# freed it: the process held one entry and one fetch lock for every
# installation it had ever served, for as long as it ran. Tokens that can no
# longer be used, and the fetch locks of installations with no token held, are
# now dropped every _TOKEN_PRUNE_INTERVAL; and at most _TOKEN_CACHE_MAX
# installations are held, the token fetched longest ago going first.
_TOKEN_CACHE_MAX = 2000
_TOKEN_PRUNE_INTERVAL = 300.0
_last_token_prune = 0.0

# Two levels, deliberately.
#
# `_cache_lock` guards the dictionaries themselves and is never held across a
# network call. `_fetch_locks` holds one lock per installation, so exactly one
# thread fetches a given installation's token while every other installation —
# and every cache hit — proceeds untouched.
#
# A single global lock previously wrapped the whole function including the
# 15-second token POST. That does prevent the duplicate-fetch race it was
# written for, but it also means a cache *hit* for installation B waits on a
# cold *fetch* for installation A. With 8 gunicorn threads and several
# installations, one slow response from GitHub serialises all GitHub work in
# the process.
_cache_lock = threading.Lock()
_fetch_locks: dict[int, threading.Lock] = {}


def _fetch_lock_for(installation_id: int) -> threading.Lock:
    with _cache_lock:
        lock = _fetch_locks.get(installation_id)
        if lock is None:
            # Before the new lock goes in, so this pass cannot drop it.
            _prune_tokens(time.time())
            lock = threading.Lock()
            _fetch_locks[installation_id] = lock
        return lock


def _prune_tokens(now: float) -> None:
    """
    Free what can no longer be used. Caller holds _cache_lock.

    Runs every _TOKEN_PRUNE_INTERVAL, or at once when either dict is over the
    ceiling. A fetch lock is kept while a thread holds it, and while its
    installation has a token held. One dropped between a thread getting it and
    acquiring it costs, at most, a second request for the same token.
    """
    global _last_token_prune
    over = len(_token_cache) > _TOKEN_CACHE_MAX or len(_fetch_locks) > _TOKEN_CACHE_MAX
    if not over and now - _last_token_prune < _TOKEN_PRUNE_INTERVAL:
        return
    _last_token_prune = now
    for k in [k for k, e in _token_cache.items() if e["expires"] <= now + _TOKEN_MIN_LEFT]:
        del _token_cache[k]
    while len(_token_cache) > _TOKEN_CACHE_MAX:
        del _token_cache[next(iter(_token_cache))]
    for k in [k for k, lk in _fetch_locks.items() if k not in _token_cache and not lk.locked()]:
        del _fetch_locks[k]


def _usable_entry(installation_id: int) -> dict | None:
    """The cached entry while its token has more than _TOKEN_MIN_LEFT seconds
    left, else None. Holds the lock briefly."""
    with _cache_lock:
        cached = _token_cache.get(installation_id)
    if cached and cached["expires"] > time.time() + _TOKEN_MIN_LEFT:
        return cached
    return None


def get_jwt() -> str:
    """Generate a short-lived JWT for authenticating as the GitHub App."""
    now = int(time.time())
    payload = {
        "iat": now - 60,  # Issued 60s ago (clock skew tolerance)
        "exp": now + 540,  # Expires in 9 min (GitHub allows max 10 min)
        "iss": APP_ID,
    }
    token = jwt.encode(payload, PRIVATE_KEY, algorithm="RS256")
    return token if isinstance(token, str) else token.decode("utf-8")


def _installation_entry(installation_id: int) -> dict:
    """
    The cache entry of a token with more than _TOKEN_MIN_LEFT seconds left,
    fetched if need be: {"token", "expires", "permissions"}.

    Callers read what they need from the entry returned, never by looking the
    installation up again: the lock is released in between, and a prune (the
    ceiling, or expiry) may drop the entry first. An entry is never changed
    once stored, so holding it is safe.

    Thread-safe, and only ever serialises threads that want the *same*
    installation: a cache hit never waits, and a cold fetch for one
    installation does not block another. See the lock notes above.
    """
    entry = _usable_entry(installation_id)
    if entry:
        return entry

    # Only threads wanting THIS installation queue here.
    with _fetch_lock_for(installation_id):
        # Re-check: while waiting for this lock, the thread ahead of us very
        # likely populated the cache. Without this the queue behind a cold
        # start makes one redundant token request per waiting thread.
        entry = _usable_entry(installation_id)
        if entry:
            return entry

        app_jwt = get_jwt()
        r = requests.post(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github.v3+json",
            },
            timeout=15,
        )
        r.raise_for_status()
        data = r.json()

        entry = {
            "token": data["token"],
            "expires": time.time() + 3000,  # 50 of the token's 60 minutes
            # GitHub reports what the installation was actually GRANTED, and
            # this response was throwing it away. It is the only authoritative
            # answer to "why did that command say it could not check my
            # permission" — the alternative is guessing at which checkbox the
            # operator missed. See app/core/preflight.py.
            "permissions": data.get("permissions") or {},
        }
        with _cache_lock:
            # Re-inserted, not updated in place: the dict's order is then the
            # order tokens were fetched in, and its first entry is the one the
            # cap drops.
            _token_cache.pop(installation_id, None)
            _token_cache[installation_id] = entry
            _prune_tokens(time.time())
        log.info(f"auth.token_fetched installation_id={installation_id}")
        return entry


def get_installation_token(installation_id: int) -> str:
    """
    Returns a valid installation access token, cached for 50 of its 60 minutes.

    Thread-safe; see _installation_entry and the lock notes above.
    """
    return _installation_entry(installation_id)["token"]


def get_installation_permissions(installation_id: int) -> dict:
    """
    What GitHub says this installation was granted, e.g. {"issues": "write"}.

    Populated by the token exchange, so it costs nothing extra on a warm cache
    and one ordinary token fetch on a cold one. Returns {} if the exchange
    fails — callers treat that as "unknown", never as "nothing granted".

    Read from the entry the token came from. This used to get the token,
    release the lock, and look the installation up a second time; a prune in
    between dropped the entry, and it returned {} for an installation whose
    permissions it had just been sent.
    """
    try:
        entry = _installation_entry(installation_id)
    except Exception as e:
        log.warning(f"auth.permissions_unavailable installation_id={installation_id}: {e}")
        return {}
    return dict(entry.get("permissions") or {})


def clear_token_cache(installation_id: int = None):
    """
    Force-clear cached token(s).
    Call with no args to clear all, or pass an ID to clear one.
    Useful in tests and when GitHub App is reinstalled.
    """
    with _cache_lock:
        if installation_id is not None:
            _token_cache.pop(installation_id, None)
            _fetch_locks.pop(installation_id, None)
            log.debug(f"auth.cache_cleared installation_id={installation_id}")
        else:
            _token_cache.clear()
            _fetch_locks.clear()
            log.debug("auth.cache_cleared all")


_bot_login: dict = {}  # {"login": "<slug>[bot]"} once read; "failed_at" after a failure
_BOT_LOGIN_RETRY_SECONDS = 600


def app_bot_login() -> str:
    """
    This App's bot account, `<slug>[bot]`, from GET /app. "" when it cannot
    be read (no credentials, network). Cached for the process once known: an
    App's slug does not change while it runs. A failure is not retried for
    ten minutes, so a lookup that cannot succeed costs one request, not one
    per comment examined.
    """
    if "login" in _bot_login:
        return _bot_login["login"]
    if time.time() - _bot_login.get("failed_at", 0) < _BOT_LOGIN_RETRY_SECONDS:
        return ""
    try:
        r = requests.get(
            "https://api.github.com/app",
            headers={
                "Authorization": f"Bearer {get_jwt()}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        r.raise_for_status()
        slug = str((r.json() or {}).get("slug") or "")
    except Exception as e:
        log.warning(f"auth.app_slug_unavailable: {type(e).__name__}")
        _bot_login["failed_at"] = time.time()
        return ""
    if slug:
        _bot_login["login"] = f"{slug}[bot]"
    else:
        _bot_login["failed_at"] = time.time()
    return _bot_login.get("login", "")
