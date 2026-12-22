"""
Config Loader - app/core/config.py
V4 changes:

FIXED (BUG 9): 5-minute cache.
  Old: load_config() called gh_get() on EVERY webhook event.
  Active repo, 50 events/day = 50 redundant GitHub API calls for same YAML.
  Fix: Cache with 5-min TTL. Same config reused. Rate limit preserved.

FIXED (LOOPHOLE 10): Config value validation.
  Old: Bad config value (e.g. threshold: "high" instead of 0.85) caused
       a crash deep in ConfidenceGate with a confusing traceback.
  Fix: Validate and sanitize values on load. Log warning. Fall back to default.

V4 NEW: Extended defaults for all new V4 commands and features.
"""

import base64
import copy
import logging
import re
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

# ── Cache (5-minute TTL, thread-safe) ────────────────────────────────────────
_config_cache: dict[str, tuple] = {}  # {repo: (Config, timestamp)}
# A ceiling on entries, whatever the traffic. The TTL alone bounded this cache
# by throughput only: expired entries are freed at most every
# _CONFIG_PRUNE_INTERVAL, so it held up to two TTLs' worth of distinct repos.
# On a running server at ~21 events/s it grew for ten minutes, to 12,850
# entries (about 2.8 KB each, 35.7 MB), before pruning began to free them.
# Past the ceiling the entry fetched longest ago goes; it is the next to
# expire anyway.
_CONFIG_CACHE_MAX = 2000
# The last config that parsed, per repo: this process's copy, for when Redis
# cannot be read. Bounded.
_good_local: dict = {}
_GOOD_LOCAL_MAX = 500
_config_lock = threading.RLock()  # RLock: reentrant so invalidate can be called inside load
# repo -> Event set when its in-flight fetch finishes (thundering herd guard).
_config_fetching: dict = {}
_CONFIG_TTL = 300  # 5 minutes in seconds
# How long a config that could not be READ (as opposed to one that does not
# exist) stands in. Short, so a transient error is retried soon.
_CONFIG_ERROR_TTL = 30
# How long a concurrent caller waits for an in-flight fetch of the same repo.
_CONFIG_WAIT_SECONDS = 10


# ── Defaults ──────────────────────────────────────────────────────────────────
DEFAULTS: dict = {
    "bot": {
        "enabled": True,
        "footer": ("🤖 [GitHub Autopilot](https://github.com/Shweta-Mishra-ai/github-autopilot)"),
    },
    "pull_requests": {
        "enabled": True,
        "auto_polish_title": False,  # Changed: silent rewrite off by default. Enable in .ai-repo-manager.yml
        "auto_fill_description": True,
        "code_review": True,
        "max_files_reviewed": 6,
        "detect_test_gaps": True,
    },
    "issues": {
        "enabled": True,
        "auto_triage": True,
        "auto_label": True,
    },
    "push": {
        "enabled": True,
        "enforce_conventional_commits": True,
        # Comment a rewritten Conventional Commits message on each poorly-named
        # commit. Separate from enforce_conventional_commits so an operator can
        # keep the report without a bot commenting on their commit history.
        "suggest_commit_messages": True,
        # Refresh the README's <!-- autopilot:*:start --> blocks and open a PR
        # when they drift. Requires README_SELF_UPDATE_REPO to name this repo.
        "update_readme": True,
        "create_issue_threshold": 3,
        "scan_secrets": True,
        "scan_dependencies": True,
        # scan_all_branches: if true, dep scan + commit lint run on all branches
        # Secret scan ALWAYS runs on all branches regardless of this setting
        "scan_all_branches": False,
    },
    "auto_merge": {
        "enabled": False,
        "require_passing_checks": True,
        "require_no_blocking_reviews": True,
        "allow_protected_branches": False,
        "allowed_risk_levels": ["low"],
    },
    # NOTE: no "ai" section. Model, timeout and temperature are DEPLOYMENT
    # concerns — the LLM router is a process-wide singleton shared by every
    # installation, so a per-repo model override would let one tenant drain
    # another's quota tier. They are set by the operator via LLM_PRIMARY_MODEL
    # / LLM_FALLBACK_MODEL env vars. These keys previously sat here where
    # nothing could read them.
    # NOTE: no "confidence" defaults here either. The thresholds live in
    # app/core/confidence.py (ConfidenceGate.DEFAULT_THRESHOLDS), which is what
    # actually reads them. This copy had already drifted — it carried
    # auto_apply and security_finding, which nothing looks up, and omitted
    # secret_detection, which is real. A user override still merges cleanly
    # because ConfidenceGate reads config.get("confidence", "thresholds").
    "notifications": {
        # These are per-repo OVERRIDES, not the master switch. The deployment
        # decides whether a channel exists at all, by setting SLACK_WEBHOOK_URL
        # / DISCORD_WEBHOOK_URL; a repo sets these to false to opt out of a
        # channel that is otherwise configured.
        #
        # They defaulted to False, which silently disabled every notification
        # that passes a repo config — the operator set a webhook URL, the URL
        # was valid, and nothing ever arrived. Defaulting to True means
        # "inherit the deployment", which is what an unset key should mean.
        "slack": True,
        "discord": True,
        "on_secret_detected": True,
        "on_high_risk_pr": True,
        "on_all_providers_down": True,
    },
    "labels": {
        "auto_create": True,
    },
    "commands": {
        # NOTE: no "enabled" list here, deliberately.
        #
        # The command registry lives in exactly one place —
        # app.handlers.comments.constants.ALL_COMMANDS. A copy here would be a
        # second source of truth, and _deep_merge REPLACES lists rather than
        # merging them, so that copy would silently become a ceiling: any
        # command added to the registry but forgotten here would stop working
        # the moment the list is enforced. That is exactly what happened —
        # this list had gone stale by three commands (ignore, notify, report).
        #
        # An absent key means "no restriction configured" (see
        # Config.command_enabled). Operators who want an allow-list set one in
        # their own .ai-repo-manager.yml.
        "permissions": {
            "maintainer_only": ["merge", "release", "rollback"],
        },
    },
}


# ── Helpers ───────────────────────────────────────────────────────────────────


def _deep_merge(base: dict, override: dict) -> dict:
    # deepcopy the base: a shallow base.copy() shares nested dicts, so a
    # per-repo override could mutate the shared DEFAULTS and leak config
    # across tenants. deepcopy gives each Config an independent tree.
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# Sections read with an `enabled` switch that have no entry in DEFAULTS.
# "confidence" is listed so a scalar there is dropped rather than raising.
_SECTIONS_WITHOUT_DEFAULTS = {"ci", "confidence"}

_TRUE_WORDS = {"true", "yes", "on", "1"}
_FALSE_WORDS = {"false", "no", "off", "0"}


def _as_bool(value):
    """
    True or False for a boolean or a boolean-looking string; None otherwise.

    `enabled: "false"` (quoted) is a string, and bool("false") is True — the
    switch read as on.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return None if value not in (0, 1) else bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    return None


def _validate_config(data: dict) -> dict:
    """
    Validate and sanitize user config values.
    Bad values → warning logged → default used. Never crashes.
    """
    # A section written with nothing under it (`push:` with only commented
    # children) is YAML null. `data.get("push", {})` returned that None, the
    # next `.get` raised, and load_config fell back to DEFAULTS for the WHOLE
    # file — `bot: {enabled: false}` and every maintainer_only entry ignored.
    #
    # A section written as a scalar did worse. `bot: false` replaced the bot
    # dict with False, bot_enabled() then read its default of True, and the
    # kill switch left the bot running. `confidence: high` made the next
    # `.get` raise, which load_config reported as an unreadable config, so
    # every event for the repo was retried and never ran. Each section is now
    # repaired on its own: a boolean on a section with an `enabled` switch
    # sets that switch, anything else that is not a mapping is dropped with
    # a warning and that section alone takes its defaults.
    for key in set(DEFAULTS) | _SECTIONS_WITHOUT_DEFAULTS:
        if key not in data:
            continue
        value = data[key]
        if value is None:
            data[key] = {}
        elif isinstance(value, dict):
            pass
        elif _as_bool(value) is not None and (
            "enabled" in DEFAULTS.get(key, {}) or key in _SECTIONS_WITHOUT_DEFAULTS
        ):
            data[key] = {"enabled": _as_bool(value)}
            log.info(f"config.section_as_switch section={key} enabled={data[key]['enabled']}")
        else:
            log.warning(
                f"config.invalid_section section={key} type={type(value).__name__} "
                "— must be a mapping; this section uses defaults"
            )
            del data[key]
        section = data.get(key)
        if not isinstance(section, dict):
            continue
        # Every on/off setting, not only `enabled`: `code_review: "false"`
        # read as on for the same reason.
        defaults = DEFAULTS.get(key, {})
        # Only keys whose default IS a boolean: `commands.enabled` is an
        # allow-list, and coercing it deleted the list and lifted the
        # restriction.
        switches = {k for k, v in defaults.items() if isinstance(v, bool)}
        if key in _SECTIONS_WITHOUT_DEFAULTS:
            switches.add("enabled")
        for name in switches & set(section):
            flag = _as_bool(section[name])
            if flag is None:
                log.warning(
                    f"config.invalid_switch section={key} key={name} value={section[name]!r} "
                    "— must be true or false; using the default"
                )
                del section[name]
            else:
                section[name] = flag

    # ── Confidence thresholds: must be float 0.0-1.0 ────────────────────────
    raw_thresholds = (data.get("confidence") or {}).get("thresholds") or {}
    if isinstance(raw_thresholds, dict):
        clean: dict = {}
        for k, v in raw_thresholds.items():
            try:
                fv = float(v)
                if 0.0 <= fv <= 1.0:
                    clean[k] = fv
                else:
                    log.warning(
                        f"config.invalid_threshold key={k} value={v} "
                        f"(must be 0.0–1.0) — using default"
                    )
            except (TypeError, ValueError):
                log.warning(
                    f"config.invalid_threshold key={k} value={v!r} "
                    f"(must be a float) — using default"
                )
        data.setdefault("confidence", {})["thresholds"] = clean

    # ── max_files_reviewed: must be int 1-20 ────────────────────────────────
    mfr = (data.get("pull_requests") or {}).get("max_files_reviewed")
    if mfr is not None:
        try:
            mfr = int(mfr)
            # Written back: a quoted "5" passed int() and stayed a string.
            data.setdefault("pull_requests", {})["max_files_reviewed"] = mfr
            if not (1 <= mfr <= 20):
                log.warning(f"config.invalid max_files_reviewed={mfr} (must be 1–20) — using 6")
                data.setdefault("pull_requests", {})["max_files_reviewed"] = 6
        except (TypeError, ValueError):
            log.warning(f"config.invalid max_files_reviewed={mfr!r} (must be int) — using 6")
            data.setdefault("pull_requests", {})["max_files_reviewed"] = 6

    # ── create_issue_threshold: must be int 1-20 ────────────────────────────
    cit = (data.get("push") or {}).get("create_issue_threshold")
    if cit is not None:
        try:
            cit = int(cit)
            # Written back: `"5"` stayed a string and the push handler's
            # `len(bad_commits) < "5"` raised TypeError.
            data.setdefault("push", {})["create_issue_threshold"] = cit
            if not (1 <= cit <= 20):
                log.warning(f"config.invalid create_issue_threshold={cit} (must be 1–20) — using 3")
                data.setdefault("push", {})["create_issue_threshold"] = 3
        except (TypeError, ValueError):
            data.setdefault("push", {})["create_issue_threshold"] = 3

    return data


# ── Config class ──────────────────────────────────────────────────────────────


class Config:
    def __init__(self, data: dict):
        validated = _validate_config(data)
        self._data = _deep_merge(DEFAULTS, validated)

    def get(self, *keys: str, default: Any = None) -> Any:
        node = self._data
        for key in keys:
            if not isinstance(node, dict):
                return default
            node = node.get(key, default)
            if node is None:
                return default
        return node

    # ── Convenience shortcuts ─────────────────────────────────────────────────

    def bot_enabled(self) -> bool:
        """
        Master kill switch. `bot.enabled: false` must stop EVERYTHING.

        This had zero callers: it shipped in the sample config as the
        documented way to turn the app off, and setting it to false left the
        bot fully active. Every section helper below now defers to it, so the
        switch cannot be bypassed by adding a new section later.
        """
        return bool(self.get("bot", "enabled", default=True))

    def pr_enabled(self) -> bool:
        return self.bot_enabled() and bool(self.get("pull_requests", "enabled", default=True))

    def issues_enabled(self) -> bool:
        return self.bot_enabled() and bool(self.get("issues", "enabled", default=True))

    def push_enabled(self) -> bool:
        return self.bot_enabled() and bool(self.get("push", "enabled", default=True))

    def ci_enabled(self) -> bool:
        return self.bot_enabled() and bool(self.get("ci", "enabled", default=True))

    def auto_merge_enabled(self) -> bool:
        return bool(self.get("auto_merge", "enabled", default=False))

    def command_enabled(self, cmd: str) -> bool:
        """
        True unless the operator has configured an explicit allow-list that
        excludes `cmd`.

        An ABSENT `commands.enabled` key means "no restriction configured",
        not "everything off". That distinction matters because _deep_merge
        replaces lists rather than merging them: any default copy of the
        command registry would silently become a ceiling, and would disable
        real commands the moment it fell out of date. The registry lives in
        exactly one place — app.handlers.comments.constants.ALL_COMMANDS —
        and is deliberately NOT duplicated into DEFAULTS.

        An explicitly empty list (`enabled: []`) is honoured as "disable
        everything", since that is an unambiguous statement of intent.
        """
        if not self.bot_enabled():
            return False

        enabled = self.get("commands", "enabled", default=None)
        if enabled is None:
            return True
        if not isinstance(enabled, list):
            log.warning(
                f"config.commands_enabled_not_a_list type={type(enabled).__name__} "
                "— ignoring the restriction"
            )
            return True
        return cmd.lstrip("/") in {str(c).lstrip("/") for c in enabled}

    def is_maintainer_only(self, cmd: str) -> bool:
        # Entries normalised like command_enabled's: `maintainer_only: ["/fix"]`
        # restricted nothing, because "/fix" was compared with "fix".
        mo = self.get("commands", "permissions", "maintainer_only", default=[])
        if not isinstance(mo, list):
            return False
        return cmd.lstrip("/") in {str(c).lstrip("/") for c in mo}

    @property
    def footer(self) -> str:
        """
        The configured footer text, wrapped once as a separator and emphasis.

        This wrapped whatever it was given, and this repository's own example
        config — whose header tells users to copy it into their repo root — set
        `footer` to an already-wrapped value: "\\n\\n---\\n*🤖 ...*". Every
        comment from a repo that copied it ended "---\\n*\\n\\n---\\n*🤖 ...**",
        which is what this repository's own PR reports showed. A leading
        separator and a single emphasis wrapper are stripped before wrapping, so
        both forms render the same. An explicitly empty footer renders nothing,
        where it used to render a bare "---" and "**".
        """
        text = str(self.get("bot", "footer", default="🤖 GitHub Autopilot") or "").strip()
        text = re.sub(r"^-{3,}\s*", "", text).strip()
        if (
            len(text) > 2
            and text.startswith("*")
            and text.endswith("*")
            and not (text.startswith("**") or text.endswith("**"))
        ):
            text = text[1:-1].strip()
        return f"\n\n---\n*{text}*" if text else ""


# ── Loader ────────────────────────────────────────────────────────────────────


class ConfigUnavailable(Exception):
    """
    The repository's config could not be read and no earlier copy is held.

    Not defaults: the config holds the kill switch (bot.enabled), the command
    allow-list and who may run /merge. Running on defaults after one 502 —
    on a fresh process, or once the cached copy had expired — ignored all
    three. The event is retried instead (app.core.transient).
    """


def load_config(repo: str, token: str) -> Config:
    """
    Load .ai-repo-manager.yml from repo with 5-minute cache.
    Falls back to defaults if the file is missing or invalid; raises
    ConfigUnavailable if it could not be read and no earlier copy is held.
    Thread-safe: uses RLock + per-repo fetch sentinel to prevent
    thundering herd (multiple threads simultaneously fetching same config
    on cache miss, wasting GitHub API calls).

    FIXED: V4 fetched outside the lock with no guard, so N threads with
    simultaneous cache misses all called gh_get() for the same repo. Under
    load this was N× GitHub API calls for identical data. V5 uses a
    _config_fetching set as a per-repo sentinel: only the first thread
    fetches; others get defaults and let the cache warm naturally.
    """
    now = time.time()

    with _config_lock:
        if repo in _config_cache:
            cached_config, cached_at = _config_cache[repo]
            if now - cached_at < _CONFIG_TTL:
                return cached_config

        # Thundering herd guard: if another thread is already fetching this
        # repo's config, WAIT for it. This returned Config({}) instead — the
        # defaults — so an event arriving alongside another for the same repo
        # ran with bot.enabled true and no maintainer_only restrictions, on a
        # repo whose config said otherwise.
        in_flight = _config_fetching.get(repo)
        if in_flight is None:
            _config_fetching[repo] = threading.Event()

    if in_flight is not None:
        in_flight.wait(_CONFIG_WAIT_SECONDS)
        with _config_lock:
            if repo in _config_cache:
                return _config_cache[repo][0]
        log.warning(f"config.concurrent_fetch_timed_out repo={repo}")
        raise ConfigUnavailable(f"config for {repo}: concurrent fetch timed out")

    # Cache miss — fetch from GitHub (outside lock so other repos aren't blocked)
    try:
        from app.github.client import gh_get

        # No ?ref= — deliberately. The contents endpoint defaults to the
        # repository's DEFAULT BRANCH, and that is a security boundary, not an
        # oversight.
        #
        # Config decides who may merge (commands.permissions.maintainer_only),
        # whether auto-merge is on, whether secrets are scanned, and whether
        # the bot runs at all. Reading it from the pull-request head would let
        # any outside contributor grant themselves those rights simply by
        # editing the YAML inside their own PR:
        #
        #     auto_merge: {enabled: true}
        #     commands: {permissions: {maintainer_only: []}}
        #
        # Config changes therefore take effect only once merged to the default
        # branch — the same trust boundary GitHub Actions applies to workflow
        # permissions. tests/test_prelaunch_audit.py pins this.
        data = gh_get(f"/repos/{repo}/contents/.ai-repo-manager.yml", token)

        import yaml

        # A file that was READ but is not valid config is the maintainer's to
        # fix. It used to fall back to the DEFAULTS — so a typo anywhere in
        # the file turned the bot back on over `bot.enabled: false` and
        # allowed every command over a `commands.enabled` allow-list. The
        # last config that parsed is kept instead; with none on record, the
        # repository is treated as disabled until the file is fixed.
        try:
            raw = base64.b64decode(data["content"]).decode("utf-8")
            parsed = yaml.safe_load(raw) or {}
            if not isinstance(parsed, dict):
                raise ValueError("the top level is not a mapping")
        except Exception as parse_error:
            parsed = _last_good(repo)
            if parsed is None:
                log.error(
                    f"config.invalid repo={repo}: {parse_error} — no earlier valid config, "
                    "so the bot is disabled for this repository until the file is fixed"
                )
                parsed = {"bot": {"enabled": False}}
            else:
                log.error(
                    f"config.invalid repo={repo}: {parse_error} — keeping the last valid config"
                )
        else:
            _remember_good(repo, parsed)

        config = Config(parsed)
        cached_at = now
        log.info(f"config.loaded repo={repo}")

    except Exception as e:
        # No config file is a legitimate state: defaults, cached normally.
        # Anything else (a 5xx, a network error, bad base64) means the config
        # could not be READ, which is not evidence it is empty. That used to
        # cache Config({}) for the full five minutes, ignoring the repo's kill
        # switch and command restrictions after one transient 502. The last
        # good config is kept when there is one; otherwise defaults stand in
        # only briefly.
        missing = getattr(e, "status_code", None) == 404
        with _config_lock:
            previous = _config_cache.get(repo)
        if missing:
            config = Config({})
            log.debug(f"config.not_found repo={repo} — using defaults")
        elif previous is None:
            log.warning(f"config.unreadable repo={repo}: {e} — event not run on defaults")
            with _config_lock:
                done = _config_fetching.pop(repo, None)
            if done is not None:
                done.set()  # a waiting thread finds no cache entry and raises too
            raise ConfigUnavailable(f"config for {repo}: {type(e).__name__}: {e}") from e
        else:
            config = previous[0]
            log.warning(f"config.unreadable repo={repo}: {e} — keeping the last loaded config")
        cached_at = now if missing else now - (_CONFIG_TTL - _CONFIG_ERROR_TTL)

    with _config_lock:
        done = _config_fetching.pop(repo, None)
        _prune_config_cache(now)
        # Re-inserted, not updated in place, so the dict's order is the order
        # entries were fetched in and its first entry is the one the cap drops.
        _config_cache.pop(repo, None)
        _config_cache[repo] = (config, cached_at)
        while len(_config_cache) > _CONFIG_CACHE_MAX:
            del _config_cache[next(iter(_config_cache))]
    if done is not None:
        done.set()

    return config


_last_config_prune = 0.0
_CONFIG_PRUNE_INTERVAL = 300.0


def _prune_config_cache(now: float) -> None:
    """Drop expired entries. Caller holds _config_lock. See the note in
    app/core/authorization.py::_prune_perm_cache — the TTL was read-only."""
    global _last_config_prune
    if now - _last_config_prune < _CONFIG_PRUNE_INTERVAL:
        return
    _last_config_prune = now
    stale = [k for k, (_, ts) in _config_cache.items() if now - ts >= _CONFIG_TTL]
    for k in stale:
        del _config_cache[k]


def invalidate_config_cache(repo: str = None):
    """
    Force-clear config cache.
    Call when .ai-repo-manager.yml is updated in a push event
    so next webhook picks up the new config immediately.
    """
    with _config_lock:
        if repo:
            _config_cache.pop(repo, None)
            done = _config_fetching.pop(repo, None)
            if done is not None:
                done.set()
            log.debug(f"config.cache_invalidated repo={repo}")
        else:
            _config_cache.clear()
            for done in _config_fetching.values():
                done.set()
            _config_fetching.clear()
            _good_local.clear()
        log.debug("config.cache_invalidated all")


def forget_repo(repo: str) -> None:
    """Drop everything held for `repo`, its last valid config included — for
    a repository name that now belongs to a different repository."""
    invalidate_config_cache(repo)
    with _config_lock:
        _good_local.pop(repo, None)


_LAST_GOOD_TTL = 90 * 86400


def _remember_good(repo: str, parsed: dict) -> None:
    """Keep the last config that parsed, across restarts (Render's free tier
    restarts the process every time it sleeps)."""
    with _config_lock:
        if repo not in _good_local and len(_good_local) >= _GOOD_LOCAL_MAX:
            _good_local.pop(next(iter(_good_local)))
        _good_local[repo] = parsed
    try:
        import json

        from app.core.redis_client import get_redis

        get_redis().set(
            f"config_last_good:{repo}", json.dumps(parsed, default=str), ex=_LAST_GOOD_TTL
        )
    except Exception as e:
        log.debug(f"config.last_good_not_saved repo={repo}: {type(e).__name__}")


def _last_good(repo: str) -> dict | None:
    """The last config that parsed for `repo`: this process's copy, else the
    one kept in Redis. None when there is none."""
    with _config_lock:
        if repo in _good_local:
            return _good_local[repo]
    try:
        import json

        from app.core.redis_client import get_redis

        raw = get_redis().get(f"config_last_good:{repo}")
        parsed = json.loads(raw) if raw else None
        return parsed if isinstance(parsed, dict) else None
    except Exception as e:
        log.warning(f"config.last_good_unreadable repo={repo}: {type(e).__name__}")
        return None
