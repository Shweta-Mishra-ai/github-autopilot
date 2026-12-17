"""
Memory and cache management: every store that grows with traffic is bounded,
and a restore keeps the invariants remember() keeps.

Each test here failed on the code before the fix.
"""

import hashlib
import json
import logging
import time
from dataclasses import asdict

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
