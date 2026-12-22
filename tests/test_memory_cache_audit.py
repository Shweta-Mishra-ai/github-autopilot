"""
Memory and cache management: every store that grows with traffic is bounded,
and a restore keeps the invariants remember() keeps.

Each test here failed on the code before the fix, except those marked
"Guard": they pin a property a fix could break, and the old code had by
doing nothing (it never dropped anything).
"""

import hashlib
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import asdict
from unittest.mock import MagicMock, patch

import pytest

# ── Backup restore keeps memory's invariants ─────────────────────────────────


@pytest.fixture
def mem(monkeypatch):
    from app.core import memory_backup
    from app.intelligence import memory

    monkeypatch.setenv("MEMORY_BACKUP_KEY", memory_backup.generate_key())
    monkeypatch.setattr(memory, "MEMORY_MAX_ITEMS", 5)
    memory.clear("o/r")
    yield memory
    memory.clear("o/r")


def _item(memory, i, text=None):
    return json.dumps(
        asdict(
            memory.MemoryItem(id=f"id{i}", kind="fact", text=text or f"item {i}", meta={}, ts=i)
        ),
        separators=(",", ":"),
    )


def _backup(items):
    from app.core import memory_backup as mb

    envelope = {"version": mb.BACKUP_VERSION, "repos": {"o/r": items}}
    return mb._fernet().encrypt(json.dumps(envelope).encode())


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class TestRestoreKeepsInvariants:
    def test_an_overwrite_restore_is_capped(self, mem):
        from app.core import memory_backup as mb
        from app.core.redis_client import get_redis

        mb.import_encrypted(_backup([_item(mem, i) for i in range(8)]), overwrite=True)
        held = get_redis().lrange(mem._key("o/r"), 0, -1)
        # Newest first, as backed up: the cap drops the oldest three.
        assert [json.loads(x)["text"] for x in held] == [f"item {i}" for i in range(5)]

    def test_a_replaced_fact_can_be_stored_again(self, mem):
        from app.core import memory_backup as mb

        assert mem.remember_status("o/r", "alpha fact") == "stored"
        mb.import_encrypted(_backup([_item(mem, i) for i in range(3)]), overwrite=True)
        # alpha is gone from the list, so its hash must be gone from the index.
        assert mem.remember_status("o/r", "alpha fact") == "stored"

    def test_a_restored_fact_is_not_stored_twice(self, mem):
        from app.core import memory_backup as mb

        mb.import_encrypted(_backup([_item(mem, i) for i in range(3)]), overwrite=True)
        assert mem.remember_status("o/r", "item 1") == "duplicate"

    def test_the_index_holds_exactly_the_items_held(self, mem):
        from app.core import memory_backup as mb
        from app.core.redis_client import get_redis

        mem.remember_status("o/r", "alpha fact")
        mb.import_encrypted(_backup([_item(mem, i) for i in range(8)]), overwrite=True)
        r = get_redis()
        held = {_digest(json.loads(x)["text"]) for x in r.lrange(mem._key("o/r"), 0, -1)}
        index = {
            x.decode() if isinstance(x, bytes) else x for x in r.smembers(mem._hash_key("o/r"))
        }
        assert index == held
        assert r.ttl(mem._hash_key("o/r")) > 0

    def test_a_merge_does_not_keep_the_same_text_twice(self, mem):
        from app.core import memory_backup as mb
        from app.core.redis_client import get_redis

        mem.remember_status("o/r", "alpha fact")
        # Same text, different id and timestamp: a raw-string compare let it in.
        token = _backup([_item(mem, 90, text="alpha fact"), _item(mem, 1)])
        mb.import_encrypted(token, overwrite=False)
        texts = [json.loads(x)["text"] for x in get_redis().lrange(mem._key("o/r"), 0, -1)]
        assert texts.count("alpha fact") == 1
        assert "item 1" in texts

    def test_a_merge_keeps_held_items_ahead_of_the_backup_under_the_cap(self, mem):
        from app.core import memory_backup as mb
        from app.core.redis_client import get_redis

        for i in range(3):
            mem.remember_status("o/r", f"held {i}")
        mb.import_encrypted(_backup([_item(mem, i) for i in range(8)]), overwrite=False)
        texts = [json.loads(x)["text"] for x in get_redis().lrange(mem._key("o/r"), 0, -1)]
        assert len(texts) == 5
        assert {"held 0", "held 1", "held 2"} <= set(texts)
        # The backup items cut by the cap left no hash behind.
        assert mem.remember_status("o/r", "item 7") == "stored"

    def test_unreadable_entries_are_counted_not_stored(self, mem, caplog):
        from app.core import memory_backup as mb
        from app.core.redis_client import get_redis

        token = _backup(["not json", json.dumps({"text": "no id"}), _item(mem, 1)])
        with caplog.at_level(logging.WARNING):
            mb.import_encrypted(token, overwrite=True)
        assert get_redis().llen(mem._key("o/r")) == 1
        assert any("count=2" in rec.getMessage() for rec in caplog.records)
        assert "no id" not in caplog.text  # the content is never logged


# ── The pre-auth IP limiter is bounded ────────────────────────────────────────


@pytest.fixture
def limiter(monkeypatch):
    import app.core.redis_client as rc
    import app.core.webhook_security as ws

    monkeypatch.setattr(rc, "is_redis_available", lambda: False)
    # raising=False: on the old code the attribute does not exist, and the
    # test must fail on the growth, not on the setattr.
    monkeypatch.setattr(ws, "_IP_MAX_TRACKED", 50, raising=False)
    ws._ip_counts.clear()
    ws._last_sweep = time.time()  # no idle-address sweep inside this test
    yield ws
    ws._ip_counts.clear()


class TestIpLimiterIsBounded:
    def test_distinct_sources_within_one_window_cannot_grow_it(self, limiter):
        for i in range(500):
            assert limiter.check_ip_rate_limit(f"2001:db8::{i:x}")
        assert len(limiter._ip_counts) == 50

    def test_the_least_recently_seen_source_is_the_one_evicted(self, limiter):
        for i in range(50):
            limiter.check_ip_rate_limit(f"10.0.0.{i}")
        limiter.check_ip_rate_limit("10.0.0.0")  # seen again: now the newest
        limiter.check_ip_rate_limit("10.9.9.9")  # one over the cap
        assert "10.0.0.0" in limiter._ip_counts
        assert "10.0.0.1" not in limiter._ip_counts
        assert "10.9.9.9" in limiter._ip_counts

    def test_a_flooding_source_is_still_limited_while_the_table_churns(self, limiter):
        limit = limiter._ip_rate_limit()
        allowed = 0
        for i in range(limit * 2):
            limiter.check_ip_rate_limit(f"2001:db8::{i:x}")  # churn
            allowed += limiter.check_ip_rate_limit("203.0.113.9")
        assert allowed == limit


# ── Caches keyed by repo, user or installation have a ceiling ────────────────
#
# A TTL bounds a cache by throughput, not by size: expired entries are freed
# only every prune interval, so it holds up to two TTLs of distinct keys. On a
# running server at ~21 events/s the config cache grew for ten minutes, to
# 12,850 entries (35.7 MB, all of the worker's growth), before pruning began.


@pytest.fixture
def cfg(monkeypatch):
    import app.core.config as cfg

    monkeypatch.setattr(cfg, "_CONFIG_CACHE_MAX", 20, raising=False)
    cfg.invalidate_config_cache()
    yield cfg
    cfg.invalidate_config_cache()


def _load_configs(cfg, repos) -> list:
    """load_config for each repo, none of which has a config file. Returns the
    GitHub reads it made."""
    from app.github.client import GitHubError

    reads = []

    def missing(path, token):
        reads.append(path)
        raise GitHubError("Not Found", 404)

    with patch("app.github.client.gh_get", side_effect=missing):
        for repo in repos:
            cfg.load_config(repo, "tok")
    return reads


class TestTheConfigCacheHasACeiling:
    def test_distinct_repos_within_one_ttl_cannot_grow_it(self, cfg):
        _load_configs(cfg, [f"o/r{i}" for i in range(50)])
        assert len(cfg._config_cache) == 20

    def test_the_repos_fetched_last_are_kept_and_still_served(self, cfg):
        _load_configs(cfg, [f"o/r{i}" for i in range(50)])
        assert list(cfg._config_cache) == [f"o/r{i}" for i in range(30, 50)]
        assert _load_configs(cfg, [f"o/r{i}" for i in range(30, 50)]) == []

    def test_a_refetched_repo_counts_as_fetched_now(self, cfg):
        _load_configs(cfg, [f"o/r{i}" for i in range(20)])
        config, _ = cfg._config_cache["o/r0"]
        cfg._config_cache["o/r0"] = (config, time.time() - cfg._CONFIG_TTL - 1)  # expired
        assert _load_configs(cfg, ["o/r0"]) == ["/repos/o/r0/contents/.ai-repo-manager.yml"]
        _load_configs(cfg, ["o/new"])  # one over the cap
        # Updated in place, o/r0 kept its first-fetched position and would be
        # dropped although it was fetched a moment ago.
        assert "o/r0" in cfg._config_cache
        assert "o/r1" not in cfg._config_cache


@pytest.fixture
def perms(monkeypatch):
    import app.core.authorization as auth

    monkeypatch.setattr(auth, "_PERM_CACHE_MAX", 20, raising=False)
    auth.invalidate_permission_cache()
    yield auth
    auth.invalidate_permission_cache()


def _check_permissions(auth, users) -> list:
    reads = []

    def answer(path, token):
        reads.append(path)
        return {"permission": "write"}

    with patch("app.core.authorization.gh_get", side_effect=answer):
        for user in users:
            assert auth.get_user_permission("o/r", user, "tok") == "write"
    return reads


class TestThePermissionCacheHasACeiling:
    def test_distinct_users_within_one_ttl_cannot_grow_it(self, perms):
        _check_permissions(perms, [f"user{i}" for i in range(50)])
        assert len(perms._perm_cache) == 20

    def test_the_users_checked_last_are_kept_and_still_served(self, perms):
        _check_permissions(perms, [f"user{i}" for i in range(50)])
        assert [u for _, u in perms._perm_cache] == [f"user{i}" for i in range(30, 50)]
        assert _check_permissions(perms, [f"user{i}" for i in range(30, 50)]) == []

    def test_a_rechecked_user_counts_as_checked_now(self, perms):
        _check_permissions(perms, [f"user{i}" for i in range(20)])
        perm, _ = perms._perm_cache[("o/r", "user0")]
        perms._perm_cache[("o/r", "user0")] = (perm, time.time() - perms._PERM_TTL - 1)
        assert len(_check_permissions(perms, ["user0"])) == 1  # expired: asked again
        _check_permissions(perms, ["newcomer"])  # one over the cap
        assert ("o/r", "user0") in perms._perm_cache
        assert ("o/r", "user1") not in perms._perm_cache


@pytest.fixture
def tokens(monkeypatch):
    from app.github import auth

    monkeypatch.setattr(auth, "_TOKEN_CACHE_MAX", 20, raising=False)
    auth.clear_token_cache()
    yield auth
    auth.clear_token_cache()


@contextmanager
def _token_endpoint():
    """GitHub's token exchange, answered locally. Yields the requests made."""
    posts = []

    def post(url, **kw):
        posts.append(url)
        r = MagicMock()
        r.json.return_value = {"token": f"tok-{len(posts)}", "permissions": {"issues": "write"}}
        r.raise_for_status.return_value = None
        return r

    with (
        patch("app.github.auth.requests.post", side_effect=post),
        patch("app.github.auth.get_jwt", return_value="jwt"),
    ):
        yield posts


def _fetch_tokens(auth, installation_ids) -> list:
    """get_installation_token for each id. Returns the token requests made."""
    with _token_endpoint() as posts:
        for installation_id in installation_ids:
            assert auth.get_installation_token(installation_id)
    return posts


class TestTheTokenCacheFreesWhatItCannotUse:
    def test_installations_beyond_the_ceiling_cannot_grow_it(self, tokens):
        _fetch_tokens(tokens, range(50))
        assert len(tokens._token_cache) == 20
        assert len(tokens._fetch_locks) <= 21  # the newest lock goes in after a pass

    def test_the_tokens_fetched_last_are_kept_and_still_served(self, tokens):
        _fetch_tokens(tokens, range(50))
        assert list(tokens._token_cache) == list(range(30, 50))
        assert _fetch_tokens(tokens, range(30, 50)) == []

    def test_a_refetched_token_counts_as_fetched_now(self, tokens):
        _fetch_tokens(tokens, range(20))
        tokens._token_cache[0]["expires"] = time.time() + 60  # too little left to hand out
        assert len(_fetch_tokens(tokens, [0])) == 1
        _fetch_tokens(tokens, [99])  # one over the cap
        assert 0 in tokens._token_cache
        assert 1 not in tokens._token_cache

    def test_an_expired_token_and_its_lock_are_freed(self, tokens):
        _fetch_tokens(tokens, [1, 2])
        tokens._token_cache[1]["expires"] = time.time() - 1  # 1 never came back
        tokens._last_token_prune = 0.0
        _fetch_tokens(tokens, [3])
        assert 1 not in tokens._token_cache and 1 not in tokens._fetch_locks
        assert 2 in tokens._token_cache and 2 in tokens._fetch_locks

    def test_a_lock_a_thread_holds_is_never_dropped(self, tokens):
        """Guard."""
        held = tokens._fetch_lock_for(9)  # 9 has no token yet: fetching
        with held:
            tokens._last_token_prune = 0.0
            _fetch_tokens(tokens, [3])
            assert tokens._fetch_locks.get(9) is held

    def test_pruning_is_amortised_not_per_call(self, tokens):
        """Guard."""
        _fetch_tokens(tokens, [1])
        tokens._token_cache[1]["expires"] = time.time() - 1
        tokens._last_token_prune = time.time()  # just pruned
        _fetch_tokens(tokens, [2])
        assert 1 in tokens._token_cache, "pruned again immediately"


class _OtherThreadsPrune:
    """
    Stands in for auth._cache_lock. Each time the lock is taken again after
    being released, another thread is taken to have held it in between and
    pruned `victim`, as a store over the ceiling or an expiry pass may do
    whenever the lock is free.
    """

    def __init__(self, auth, victim):
        self.auth, self.victim, self.taken = auth, victim, 0
        self.real = auth._cache_lock

    def __enter__(self):
        self.real.acquire()
        self.taken += 1
        if self.taken > 1:
            self.auth._token_cache.pop(self.victim, None)
        return self

    def __exit__(self, *exc):
        self.real.release()
        return False


class TestPermissionsComeWithTheirToken:
    """
    get_installation_permissions got a token, released the lock, and looked
    the installation up again for its permissions. A prune in between, which
    the ceiling made possible, dropped the entry, and the answer was {}:
    "unknown", for an installation whose permissions had just been sent.
    """

    def test_an_entry_pruned_after_its_token_was_read(self, tokens, monkeypatch):
        _fetch_tokens(tokens, [7])
        monkeypatch.setattr(tokens, "_cache_lock", _OtherThreadsPrune(tokens, victim=7))
        assert tokens.get_installation_permissions(7) == {"issues": "write"}

    def test_an_entry_pruned_as_soon_as_it_was_stored(self, tokens, monkeypatch):
        monkeypatch.setattr(tokens, "_cache_lock", _OtherThreadsPrune(tokens, victim=7))
        with _token_endpoint() as posts:
            assert tokens.get_installation_permissions(7) == {"issues": "write"}
        assert len(posts) == 1

    def test_a_failed_exchange_is_still_unknown(self, tokens):
        """Guard: {} means "could not ask", never "nothing granted"."""
        with patch("app.github.auth.get_jwt", side_effect=RuntimeError("no key")):
            assert tokens.get_installation_permissions(7) == {}
