from app.services import security_posture as sp

HOSTS = {"shop.example.com": ["/payments/intentions/"]}
GOOD = {"ssl": "strict", "min_tls_version": "1.2", "always_use_https": "on",
        "security_header": {"strict_transport_security": {"enabled": True}},
        "security_level": "medium", "browser_check": "on"}


def by_id(out):
    return {c["id"]: c["status"] for c in out["checks"]}


def test_all_good():
    raw = {"settings": GOOD, "bot": {"fight_mode": True},
           "ratelimit_rules": [{"expression": 'starts_with(http.request.uri.path, "/payments/intentions/")'}],
           "custom_rules": [{"expression": 'not ip.src.country in {"AR"}'}]}
    out = sp.evaluate(raw, HOSTS, ["AR", "US"])
    assert set(by_id(out).values()) == {"ok"}
    assert out["score"] == 100


def test_bad_settings_and_missing_rules():
    raw = {"settings": {**GOOD, "ssl": "flexible", "min_tls_version": "1.0", "always_use_https": "off"},
           "bot": {"fight_mode": False}, "ratelimit_rules": [], "custom_rules": []}
    s = by_id(sp.evaluate(raw, HOSTS, ["AR"]))
    assert s["ssl"] == s["min_tls"] == s["https"] == s["ratelimit"] == "fail"
    assert s["bot_fight"] == s["geo"] == "warn"


def test_disabled_rules_dont_count():
    raw = {"settings": GOOD, "bot": {"fight_mode": True},
           "ratelimit_rules": [{"enabled": False, "expression": '"/payments/intentions"'}],
           "custom_rules": [{"enabled": False, "expression": "ip.src.country"}]}
    s = by_id(sp.evaluate(raw, HOSTS, ["AR"]))
    assert s["ratelimit"] == "warn" and s["geo"] == "warn"


def test_no_permission_is_unknown_and_not_scored():
    out = sp.evaluate({"settings": None, "bot": None, "ratelimit_rules": None, "custom_rules": None}, HOSTS, ["AR"])
    assert set(by_id(out).values()) == {"unknown"}
    assert out["score"] is None


def test_suggested_rules():
    rules = {r["kind"]: r["expression"] for r in sp.suggested_rules(HOSTS, ["US", "AR"])}
    assert rules["geo"] == ('(http.host in {"shop.example.com"} and starts_with(http.request.uri.path, '
                            '"/payments/intentions/") and not ip.src.country in {"AR" "US"})')
    assert "ip.src.country" not in rules["ratelimit"]
    assert sp.suggested_rules({}, ["AR"]) == []
