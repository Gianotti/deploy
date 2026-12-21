from datetime import datetime, timedelta, timezone

import pytest

from app.services import security_anomalies as sa

NOW = datetime(2026, 12, 21, 15, 30, tzinfo=timezone.utc)


def g(count, **dims):
    return {"count": count, "dimensions": dims}


def live(requests=1000, countries=None, **kw):
    return {"requests": requests, "countries": countries or [{"country": "AR", "requests": requests}], **kw}


def history(days=7, rpm=10.0, countries=None, scripted=0.0, err4=0.0):
    out = {}
    top = NOW.replace(minute=0)
    for h in range(1, days * 24 + 1):
        req = int(rpm * 60)
        out[top - timedelta(hours=h)] = {"requests": req, "countries": countries or {"AR": req},
                                         "status": {"2xx": req - int(req * err4), "4xx": int(req * err4)},
                                         "scripted": int(req * scripted)}
    return out


def test_normalize_countries():
    assert sa.normalize_countries(["ar", " CO ", "ar", ""]) == ["AR", "CO"]
    with pytest.raises(ValueError):
        sa.normalize_countries(["Argentina"])


def test_compact_hours_groups_by_hour():
    h = "2026-12-21T10:00:00Z"
    z = {"total": [g(100, datetimeHour=h)],
         "countries": [g(90, datetimeHour=h, clientCountryName="AR"), g(10, datetimeHour=h, clientCountryName="")],
         "status": [g(95, datetimeHour=h, edgeResponseStatus=200), g(5, datetimeHour=h, edgeResponseStatus=404)],
         "uas": [g(80, datetimeHour=h, userAgent="Mozilla/5.0 (Windows NT 10.0) Chrome/120"),
                 g(20, datetimeHour=h, userAgent="python-requests/2.31")]}
    out = sa.compact_hours(z)[h]
    assert out["requests"] == 100
    assert out["countries"] == {"AR": 90, "XX": 10}
    assert out["status"] == {"2xx": 95, "4xx": 5}
    assert out["scripted"] == 20


def test_hours_to_fetch():
    top = NOW.replace(minute=0)
    stored = {top - timedelta(hours=h): True for h in range(1, 24)}
    assert sa.hours_to_fetch(stored, NOW) == top             # current hour never complete
    stored[top - timedelta(hours=5)] = False
    assert sa.hours_to_fetch(stored, NOW) == top - timedelta(hours=5)
    stored[top] = True
    stored[top - timedelta(hours=5)] = True
    assert sa.hours_to_fetch(stored, NOW) is None


def test_baseline_same_hour_median():
    base = sa.baseline(history(days=5, rpm=10, countries={"AR": 500, "CO": 100}), NOW)
    assert base["samples"] == 5
    assert base["rpm"] == 10
    assert base["countries_seen"] == ["AR", "CO"]


def test_geo_unexpected_and_tor():
    base = sa.baseline(history(days=5), NOW)
    l = live(1000, [{"country": "AR", "requests": 700}, {"country": "RU", "requests": 250},
                    {"country": "T1", "requests": 30}, {"country": "XX", "requests": 20}])
    found = {a["kind"]: a for a in sa.detect_geo(l, sa.DEFAULT_COUNTRIES, base)}
    assert found["tor"]["severity"] == "high"
    assert found["geo"]["severity"] == "high"                # RU never seen before
    assert found["geo"]["evidence"]["new_countries"] == ["RU"]
    assert [c["country"] for c in found["geo"]["evidence"]["countries"]] == ["RU"]


def test_geo_ignores_small_noise_and_expected():
    l = live(1000, [{"country": "US", "requests": 900}, {"country": "BR", "requests": 8}])
    assert sa.detect_geo(l, sa.DEFAULT_COUNTRIES, {}) == []


def test_geo_medium_without_history():
    l = live(1000, [{"country": "AR", "requests": 940}, {"country": "BR", "requests": 60}])
    (a,) = sa.detect_geo(l, sa.DEFAULT_COUNTRIES, {})
    assert a["severity"] == "medium"


def test_volume_needs_baseline():
    assert sa.detect_volume(live(15 * 200), {"samples": 1, "rpm": 10}, 15) == []
    (a,) = sa.detect_volume(live(15 * 200), sa.baseline(history(days=5, rpm=10), NOW), 15)
    assert a["kind"] == "volume" and a["severity"] == "high"
    (a,) = sa.detect_volume(live(15 * 50), sa.baseline(history(days=5, rpm=10), NOW), 15)
    assert a["severity"] == "medium"
    assert sa.detect_volume(live(15 * 20), sa.baseline(history(days=5, rpm=10), NOW), 15) == []


def test_ips_enumeration_and_rate():
    l = live(top_ips=[{"ip": "1.1.1.1", "distinct_ids": 25, "peak_rpm": 5},
                      {"ip": "2.2.2.2", "distinct_ids": 1, "peak_rpm": 45}])
    found = {a["kind"]: a for a in sa.detect_ips(l, "login")}
    assert found["enumeration"]["severity"] == "high"
    assert found["rate"]["severity"] == "high"               # 45 ≥ 4 × 10
    assert {a["kind"] for a in sa.detect_ips(l, "api")} == {"enumeration"}


def test_automation_skips_api_and_usual_share():
    uas = [{"user_agent": "curl/8", "requests": 600, "kind": "script"},
           {"user_agent": "Mozilla", "requests": 400, "kind": None}]
    l = live(1000, user_agents=uas)
    assert sa.detect_automation(l, {}, "api") == []
    assert sa.detect_automation(l, {}, "public")[0]["kind"] == "automation"
    assert sa.detect_automation(l, {"scripted_share": 0.5}, "public") == []


def test_errors_login_is_credential_stuffing():
    l = live(200, status={"2xx": 40, "4xx": 160})
    (a,) = sa.detect_errors(l, {"error_4xx_share": 0.1}, "login")
    assert a["severity"] == "high" and "contraseñas" in a["title"]
    l = live(200, status={"2xx": 150, "5xx": 50})
    assert [a["kind"] for a in sa.detect_errors(l, {}, "public")] == ["errors_5xx"]


def test_detect_sorted_by_severity():
    l = live(1000, [{"country": "AR", "requests": 940}, {"country": "BR", "requests": 60}],
             top_ips=[{"ip": "1.1.1.1", "distinct_ids": 30, "peak_rpm": 1}])
    out = sa.detect(l, sa.DEFAULT_COUNTRIES, {}, "payments", 15)
    assert [a["severity"] for a in out] == ["high", "medium"]


def test_scanner_findings():
    rows = [g(3, clientIP="9.9.9.9", clientRequestPath=p, clientCountryName="CN", userAgent="zgrab")
            for p in ("/.env", "/.git/config", "/wp-login.php", "/phpmyadmin/")]
    rows.append(g(1, clientIP="8.8.8.8", clientRequestPath="/.env", clientCountryName="AR", userAgent="x"))
    out = sa.scanner_findings(rows)
    assert out["requests"] == 13
    assert out["anomaly"]["kind"] == "scanner" and out["anomaly"]["severity"] == "medium"
    assert [i["ip"] for i in out["anomaly"]["evidence"]["ips"]] == ["9.9.9.9"]
    assert out["ips"][0]["distinct_paths"] == 4
    assert sa.scanner_findings(rows[-1:])["anomaly"] is None


def test_merge_decision():
    a = {"severity": "high"}
    assert sa.merge_decision(None, a, NOW) == "new"
    ex = {"status": "open", "severity": "medium", "last_seen": NOW - timedelta(minutes=30)}
    assert sa.merge_decision(ex, a, NOW) == "escalate"
    assert sa.merge_decision(ex, {"severity": "medium"}, NOW) == "update"
    assert sa.merge_decision({**ex, "status": "resolved"}, a, NOW) == "new"
    assert sa.merge_decision({**ex, "last_seen": NOW - timedelta(hours=3)}, a, NOW) == "new"


def test_should_notify_and_chat_text():
    assert sa.should_notify("high", "medium") and not sa.should_notify("low", "medium")
    a = sa._anomaly("rate", "high", "Ráfagas", "detalle", ips=[{"ip": "1.2.3.4", "country": "RU"}])
    txt = sa.chat_text("Pagos", a, base_url="https://x.com/")
    assert "🔴" in txt and "1.2.3.4 (RU)" in txt and txt.endswith("https://x.com/security")


def test_ua_family_and_compact_hours_uas():
    assert sa.ua_family("Mozilla/5.0 (Windows NT 10.0) Chrome/120.0.6099.1") == "Mozilla/# (Windows NT #) Chrome/#"
    assert sa.ua_family("") == "(vacío)"
    h = "2026-12-21T14:00:00Z"
    z = {"total": [g(10, datetimeHour=h)], "countries": [], "status": [],
         "uas": [g(6, datetimeHour=h, userAgent="curl/8.1"), g(4, datetimeHour=h, userAgent="curl/7.9")]}
    row = list(sa.compact_hours(z).values())[0]
    assert row["uas"] == {"curl/#": 10} and row["scripted"] == 10


def test_new_ua_needs_history_and_volume():
    hist = history(days=4)
    for d in hist.values():
        d["uas"] = {"Mozilla/# Chrome/#": d["requests"]}
    base = sa.baseline(hist, NOW)
    assert base["ua_hours"] >= sa.NEW_UA_MIN_HOURS
    lv = live(1000, user_agents=[{"user_agent": "Mozilla/5.0 Chrome/121", "requests": 800, "kind": None, "label": None},
                                 {"user_agent": "python-requests/2.31", "requests": 200, "kind": "script", "label": "python-requests"}])
    out = sa.detect_new_uas(lv, base)
    assert len(out) == 1 and out[0]["severity"] == "medium"
    assert out[0]["evidence"]["user_agents"][0]["requests"] == 200
    assert sa.detect_new_uas(lv, sa.baseline(history(days=4), NOW)) == []        # no UA history yet
    small = live(1000, user_agents=[{"user_agent": "odd/1", "requests": 10, "kind": None, "label": None}])
    assert sa.detect_new_uas(small, base) == []


def test_spoofing():
    integ = [{"id": 1, "name": "Acme", "ips": ["10.0.0.1"], "patterns": ["AcmeClient"]},
             {"id": 2, "name": "NoIps", "patterns": ["NoIpsBot"], "ips": []}]
    ip = lambda addr, ua, country="AR", req=50: {"ip": addr, "user_agent": ua, "country": country, "requests": req}  # noqa: E731
    lv = live(top_ips=[ip("10.0.0.1", "AcmeClient/1"), ip("5.5.5.5", "AcmeClient/1"),
                       ip("6.6.6.6", "NoIpsBot/2"), ip("7.7.7.7", "NoIpsBot/2", "RU")])
    out = sa.detect_spoofing(lv, integ, ["AR"])
    assert len(out) == 1
    got = {i["ip"]: i["integrator"] for i in out[0]["evidence"]["ips"]}
    assert got == {"5.5.5.5": "Acme", "7.7.7.7": "NoIps"}
    assert sa.detect_spoofing(live(top_ips=[ip("5.5.5.5", "Firefox")]), integ, ["AR"]) == []


def test_allowlist_live_and_anomalies():
    rules = [{"type": "ip", "value": "1.1.1.1"}, {"type": "ua", "value": "Uptime"}, {"type": "kind", "value": "volume"}]
    lv = live(1000, countries=[{"country": "AR", "requests": 700}, {"country": "US", "requests": 300}],
              top_ips=[{"ip": "1.1.1.1", "country": "US", "requests": 300, "user_agent": "x"},
                       {"ip": "2.2.2.2", "country": "AR", "requests": 100, "user_agent": "UptimeRobot/2"},
                       {"ip": "3.3.3.3", "country": "AR", "requests": 50, "user_agent": "y"}],
              user_agents=[{"user_agent": "UptimeRobot/2", "requests": 100}, {"user_agent": "x", "requests": 300}])
    out = sa.apply_allow_to_live(lv, rules)
    assert out["requests"] == 600 and [i["ip"] for i in out["top_ips"]] == ["3.3.3.3"]
    assert out["countries"] == [{"country": "AR", "requests": 600}]
    assert [u["user_agent"] for u in out["user_agents"]] == ["x"]
    an = [sa._anomaly("volume", "high", "t", "d"), sa._anomaly("rate", "high", "t", "d", ips=[{"ip": "1.1.1.1"}]),
          sa._anomaly("enumeration", "high", "t", "d", ips=[{"ip": "1.1.1.1"}, {"ip": "9.9.9.9"}])]
    kept = sa.apply_allow_to_anomalies(an, rules)
    assert [a["kind"] for a in kept] == ["enumeration"] and kept[0]["evidence"]["ips"] == [{"ip": "9.9.9.9"}]


def test_active_allow():
    rules = [{"type": "ip", "value": "a", "endpoint_key": None, "expires_at": None},
             {"type": "ip", "value": "b", "endpoint_key": "k2", "expires_at": None},
             {"type": "ip", "value": "c", "endpoint_key": None, "expires_at": NOW - timedelta(minutes=1)}]
    assert [r["value"] for r in sa.active_allow(rules, NOW, "k1")] == ["a"]
    assert [r["value"] for r in sa.active_allow(rules, NOW, "k2")] == ["a", "b"]


def test_repeat_offenders_and_digest():
    inc = lambda i, key, kind, sev, ips: {"id": i, "endpoint_key": key, "endpoint_label": key, "kind": kind,  # noqa: E731
                                          "severity": sev, "last_seen": NOW - timedelta(hours=i), "evidence": {"ips": ips}}
    incs = [inc(1, "login", "rate", "medium", [{"ip": "1.1.1.1", "country": "RU", "requests": 10}]),
            inc(2, "pay", "geo", "high", [{"ip": "1.1.1.1", "country": "RU", "requests": 5}, {"ip": "2.2.2.2", "requests": 1}]),
            inc(3, "pay", "rate", "low", [{"ip": "3.3.3.3", "requests": 1}])]
    off = sa.repeat_offenders(incs)
    assert [o["ip"] for o in off] == ["1.1.1.1"]
    assert off[0]["incidents"] == 2 and off[0]["endpoints"] == ["login", "pay"] and off[0]["worst"] == "high"
    txt = sa.digest_text(incs, off, [{"zone": "example.com", "score": 70, "checks": [{"label": "HSTS", "status": "fail"}]}],
                         1, "https://x.test/")
    assert "3 incidente(s)" in txt and "1.1.1.1" in txt and "70/100" in txt and "HSTS" in txt
    assert txt.endswith("https://x.test/security")
    assert "Sin incidentes" in sa.digest_text([], [], [], 0)


def test_scanner_families_hints_and_block_rule():
    paths = ("/wp-admin/setup-config.php", "/wp-login.php", "/xmlrpc.php", "/vendor/phpunit/phpunit/src/Util/PHP/eval-stdin.php",
             "/index.php", "/.env", "/cgi-bin/luci")
    rows = [g(2, clientIP="9.9.9.9", clientRequestPath=p, clientCountryName="CN", userAgent="zgrab") for p in paths]
    out = sa.scanner_findings(rows, "shop.example.com")
    fams = {f["id"]: f for f in out["families"]}
    assert fams["wordpress"]["requests"] == 6 and fams["php"]["requests"] == 4
    assert "CVE-2017-9841 · PHPUnit eval-stdin (ejecución remota)" in fams["php"]["hints"]
    assert "Toma de instalaciones de WordPress sin terminar" in fams["wordpress"]["hints"]
    assert set(out["ips"][0]["families"]) == {"wordpress", "php", "secrets", "devices"}
    assert out["anomaly"]["title"].startswith("Búsqueda de WordPress, Vulnerabilidades de PHP")
    assert "CVE-2017-9841" in out["anomaly"]["detail"]
    rule = out["block_rule"]
    assert rule.startswith('(http.host eq "shop.example.com"') and '".php"' in rule and "/.well-known/" in rule
    assert '".php"' not in sa.scanner_findings(rows, "shop.example.com", uses_php=True)["block_rule"]


def test_scanner_patterns_php():
    assert "%.php%" in sa.scanner_patterns() and "%.php%" not in sa.scanner_patterns(uses_php=True)
    assert sa.scan_family("/foo/bar.php") == "php" and sa.scan_family("/HNAP1") == "devices"
    assert sa.block_expression("x.com", ["devices"]) is None


# ── What Cloudflare already stopped ───────────────────────────────────────────

from app.services import endpoint_security as es   # noqa: E402


def mit(by_ip=None, by_country=None, mitigated=0, mitigated_4xx=0):
    return {"mode": "action", "requests": 1000, "mitigated": mitigated, "mitigated_4xx": mitigated_4xx,
            "share": mitigated / 1000, "by_ip": by_ip or {}, "by_country": by_country or {}, "actions": {}, "sources": {}}


def test_summarize_mitigation_action_and_origin_modes():
    rows = [g(90, clientIP="1.1.1.1", clientCountryName="CN", edgeResponseStatus=403, securityAction="block", securitySource="firewallCustom"),
            g(10, clientIP="1.1.1.1", clientCountryName="CN", edgeResponseStatus=403, securityAction="managed_challenge", securitySource="botFight"),
            g(5, clientIP="2.2.2.2", clientCountryName="AR", edgeResponseStatus=200, securityAction="managedChallengeInteractiveSolved"),
            g(95, clientIP="3.3.3.3", clientCountryName="AR", edgeResponseStatus=200, securityAction="unknown")]
    m = es.summarize_mitigation(rows, "action")
    assert m["mitigated"] == 100 and m["mitigated_4xx"] == 100 and m["share"] == 0.5
    assert m["by_ip"] == {"1.1.1.1": 100} and m["by_country"] == {"CN": 100}
    assert m["actions"] == {"bloqueo": 90, "desafío": 10}
    rows = [g(40, clientIP="1.1.1.1", clientCountryName="CN", edgeResponseStatus=429, originResponseStatus=0),
            g(20, clientIP="2.2.2.2", clientCountryName="AR", edgeResponseStatus=403, originResponseStatus=403),   # the app's own 403
            g(40, clientIP="3.3.3.3", clientCountryName="AR", edgeResponseStatus=200, originResponseStatus=0)]    # cache hit
    m = es.summarize_mitigation(rows, "origin")
    assert m["mitigated"] == 40 and m["actions"] == {"rate limit": 40}


def test_attach_mitigation_to_top_ips():
    r = es.attach_mitigation({"top_ips": [{"ip": "1.1.1.1"}, {"ip": "2.2.2.2"}]}, mit({"1.1.1.1": 7}))
    assert [ip["mitigated"] for ip in r["top_ips"]] == [7, 0] and "by_ip" not in r["mitigation"]
    assert es.attach_mitigation({"top_ips": []}, None)["mitigation"] is None


def test_blocked_ips_are_not_an_alarm():
    ips = [{"ip": "1.1.1.1", "requests": 500, "distinct_ids": 30, "peak_rpm": 40, "mitigated": 495},
           {"ip": "2.2.2.2", "requests": 100, "distinct_ids": 1, "peak_rpm": 50, "mitigated": 10}]
    l = live(600, top_ips=ips, mitigation=mit({"1.1.1.1": 495, "2.2.2.2": 10}, mitigated=505))
    found = {a["kind"]: a for a in sa.detect(l, sa.DEFAULT_COUNTRIES, {}, "payments", 15)}
    enum, rate = found["enumeration"], found["rate"]
    assert enum["mitigated"] and enum["severity"] == "low" and enum["evidence"]["original_severity"] == "high"
    assert "ya frenó el 99%" in enum["detail"]
    assert not rate.get("mitigated") and rate["evidence"]["cf_mitigated_share"] == round(505 / 600, 3)
    assert "el resto pasó" in rate["detail"]
    out = sa.detect(l, sa.DEFAULT_COUNTRIES, {}, "payments", 15)
    assert out[-1]["kind"] == "enumeration"       # stopped anomalies go last


def test_geo_and_tor_by_country_and_unknown_plan():
    l = live(1000, [{"country": "AR", "requests": 700}, {"country": "CN", "requests": 250}, {"country": "T1", "requests": 50}],
             mitigation=mit(by_country={"CN": 250, "T1": 10}, mitigated=260))
    found = {a["kind"]: a for a in sa.detect(l, sa.DEFAULT_COUNTRIES, {}, "public", 15)}
    assert found["geo"]["mitigated"] and not found["tor"].get("mitigated")
    del l["mitigation"]                            # plan doesn't tell: nothing changes
    found = {a["kind"]: a for a in sa.detect(l, sa.DEFAULT_COUNTRIES, {}, "public", 15)}
    assert not found["geo"].get("mitigated") and "cf_mitigated_share" not in found["geo"]["evidence"]


def test_cloudflare_403s_do_not_count_as_failed_logins():
    l = live(200, status={"2xx": 40, "4xx": 160}, mitigation=mit(mitigated=150, mitigated_4xx=150))
    assert sa.detect_errors(l, {"error_4xx_share": 0.1}, "login") == []


def test_volume_spike_stopped():
    base = {"samples": 7, "rpm": 10.0}
    l = live(15 * 100, mitigation=mit(mitigated=1300))       # 100/min vs 10/min usual; 1350 excess, 1300 stopped
    (a,) = sa.mark_mitigated(sa.detect_volume(l, base, 15), l, 15, base)
    assert a["mitigated"]


def test_scanner_blocked():
    rows = [g(3, clientIP="9.9.9.9", clientRequestPath=p, clientCountryName="CN", userAgent="zgrab")
            for p in ("/.env", "/.git/config", "/wp-login.php", "/phpmyadmin/")]
    out = sa.scanner_findings(rows, mitigation=mit({"9.9.9.9": 12}, mitigated=12))
    assert out["anomaly"]["mitigated"] and out["mitigated_share"] == 1.0
    assert not sa.scanner_findings(rows)["anomaly"].get("mitigated")


def test_fetch_mitigation_falls_back_only_on_plan_refusal(monkeypatch):
    calls = []

    def fake(token, q, v):
        calls.append("securityAction" in q)
        if "securityAction" in q:
            return {"errors": [{"message": "unknown field \"securityAction\""}]}
        return {"data": {"viewer": {"zones": [{"rows": [g(5, clientIP="1.1.1.1", clientCountryName="CN",
                                                          edgeResponseStatus=403, originResponseStatus=0)]}]}}}
    monkeypatch.setattr(es.cf, "_graphql", fake)
    es._mit_unsupported.clear()
    assert es.fetch_mitigation("t", "z1", {})["mode"] == "origin"
    assert es.fetch_mitigation("t", "z1", {})["mode"] == "origin" and calls == [True, False, False]
    monkeypatch.setattr(es.cf, "_graphql", lambda *a: {"errors": [{"message": "rate limited"}]})
    assert es.fetch_mitigation("t", "z2", {}) is None and es._mit_unsupported["z2"] == set()


def test_stopped_text():
    a = {"title": "Enumeración de IDs desde 1 IP(s)", "evidence": {"cf_mitigated_share": 0.97}}
    t = sa.stopped_text("Login", a, "https://x.com")
    assert "ahora frenado por Cloudflare" in t and "Enumeración de IDs desde 1 IP(s)* — Login" in t
    assert "97%" in t and t.endswith("https://x.com/security")


def test_keep_mitigated_hysteresis():
    a = {"kind": "rate", "severity": "high", "title": "t", "detail": "d", "evidence": {"cf_mitigated_share": 0.8}}
    assert sa.keep_mitigated(a, False) is a
    kept = sa.keep_mitigated(a, True)
    assert kept["mitigated"] and kept["severity"] == "low" and kept["evidence"]["original_severity"] == "high"
    low = {**a, "evidence": {"cf_mitigated_share": 0.5}}
    assert not sa.keep_mitigated(low, True).get("mitigated")
