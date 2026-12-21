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
