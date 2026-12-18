from datetime import datetime, timedelta

from app.services import api_keys as k

NOW = datetime(2026, 12, 18, 12, 0)


def test_generated_keys_are_unique_prefixed_and_hash_stable():
    a, b = k.generate_key(), k.generate_key()
    assert a != b and a.startswith("dwm_") and len(a) > 40
    assert k.hash_key(a) == k.hash_key(a) != k.hash_key(b) and len(k.hash_key(a)) == 64
    assert k.key_prefix(a) == a[:12] and k.looks_like_key(a)


def test_jwts_and_garbage_are_not_api_keys():
    assert not k.looks_like_key("eyJhbGciOiJIUzI1NiJ9.x.y")
    assert not k.looks_like_key("dwm_") and not k.looks_like_key(None) and not k.looks_like_key("")


def test_key_state():
    assert k.key_state(None, None, NOW) == "active"
    assert k.key_state(None, NOW + timedelta(days=1), NOW) == "active"
    assert k.key_state(None, NOW, NOW) == "expired"
    assert k.key_state(NOW, NOW + timedelta(days=1), NOW) == "revoked"


def test_last_used_written_at_most_once_a_minute():
    assert k.should_touch(None, NOW)
    assert not k.should_touch(NOW - timedelta(seconds=30), NOW)
    assert k.should_touch(NOW - timedelta(seconds=61), NOW)


def test_admin_readonly_acts_as_admin_but_only_reads():
    assert k.user_role("admin_readonly") == "admin" and k.user_role("reader") == "reader"
    assert k.allows_method("admin_readonly", "get") and k.allows_method("admin_readonly", "OPTIONS")
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        assert not k.allows_method("admin_readonly", m)
        assert k.allows_method("admin", m)
