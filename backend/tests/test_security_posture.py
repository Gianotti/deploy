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
    rules = {r["kind"]: r for r in sp.suggested_rules(HOSTS, ["US", "AR"], allow_ips=["1.2.3.4"])}
    assert rules["geo"]["expression"] == (
        '(http.host in {"shop.example.com"} and starts_with(http.request.uri.path, "/payments/intentions/") '
        'and not ip.src.country in {"AR" "US"} and not cf.client.bot and not ip.src in {1.2.3.4})')
    assert rules["geo"]["rule"]["action"] == "managed_challenge"
    rl = rules["ratelimit"]
    assert rl["expression"] == '(starts_with(http.request.uri.path, "/payments/intentions/"))'
    assert rl["rule"]["ratelimit"]["period"] == 10 and rl["rule"]["ratelimit"]["requests_per_period"] == 30
    assert sp.suggested_rules({}, ["AR"]) == []


def test_geo_rule_skips_api_endpoints():
    hosts = {"shop.example.com": ["/payments/"], "api.example.com": ["/v1/"]}
    rules = {r["kind"]: r for r in sp.suggested_rules(hosts, ["AR"], geo_hosts={"shop.example.com": ["/payments/"]})}
    assert "api.example.com" not in rules["geo"]["expression"]
    assert "/v1/" in rules["ratelimit"]["expression"]
    assert [r["kind"] for r in sp.suggested_rules(hosts, ["AR"], geo_hosts={})] == ["ratelimit"]


def test_rule_state():
    sugg = {r["kind"]: r for r in sp.suggested_rules(HOSTS, ["AR"])}
    geo = sugg["geo"]
    assert sp._rule_state([], geo) is None
    assert sp._rule_state([{"description": geo["rule"]["description"], "expression": geo["expression"]}], geo) == "applied"
    assert sp._rule_state([{"description": geo["rule"]["description"], "expression": "(true)"}], geo) == "outdated"
    rl = sugg["ratelimit"]
    mine = {"description": rl["rule"]["description"], "expression": rl["expression"], "ratelimit": {"requests_per_period": 50}}
    assert sp._rule_state([mine], rl) == "applied" and rl["current_threshold"] == 50
    mine = {**mine, "expression": "(true)"}
    out = sp.evaluate({"settings": GOOD, "bot": None, "ratelimit_rules": [mine], "custom_rules": []}, HOSTS, ["AR"])
    assert {r["kind"]: r["state"] for r in out["suggested_rules"]} == {"geo": None, "ratelimit": "outdated"}
