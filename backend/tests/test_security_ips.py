from datetime import datetime, timedelta, timezone

from app.services import security_ips as si

NOW = datetime(2026, 12, 29, 12, 30, tzinfo=timezone.utc)
H = "2026-12-29T12:00:00Z"
BROWSER = "Mozilla/5.0 (Windows NT 10.0) Chrome/120.0"
CTX = {"endpoints": [{"path_prefix": "/api/login/", "kind": "login"}, {"path_prefix": "/checkout", "kind": "payments"}],
       "countries": ["AR", "US"], "integrators": [{"name": "Acme", "ips": ["9.9.9.9"], "patterns": ["AcmeBot/_"]}],
       "allow": [], "probe_ua": "DeployWM-Probe (abc)"}


def agg(ip="1.2.3.4", requests=10, country="AR", status=None, paths=None, uas=None, peak=1, scan=None, mitigated=0):
    return {"hour": H, "ip": ip, "requests": requests, "country": country, "status": status or {"200": requests},
            "paths": paths or {"/": requests}, "uas": uas or {BROWSER: requests}, "peak_rpm": peak,
            "scan": scan or {}, "mitigated": mitigated}


def g(n, **d):
    return {"count": n, "dimensions": {"datetimeHour": H, "clientIP": "1.2.3.4", **d}}


def test_collect_merges_aliases():
    z = {"ips": [g(40, clientCountryName="RU")],
         "status": [g(30, edgeResponseStatus=404), g(10, edgeResponseStatus=200)],
         "paths": [g(25, clientRequestPath="/x")],
         "uas": [g(40, userAgent="curl/8")],
         "minutes": [{"count": 12, "dimensions": {"datetimeMinute": "2026-12-29T12:07:00Z", "clientIP": "1.2.3.4"}}],
         "scan": [g(3, clientRequestPath="/.env", clientCountryName="RU"), g(2, clientRequestPath="/ok")]}
    mit = [g(5, edgeResponseStatus=403, originResponseStatus=0), g(4, edgeResponseStatus=403, originResponseStatus=403)]
    a = si.collect(z, mit, "origin")[(H, "1.2.3.4")]
    assert a["requests"] == 40 and a["country"] == "RU" and a["status"] == {"404": 30, "200": 10}
    assert a["peak_rpm"] == 12 and a["scan"] == {"/.env": 3} and a["mitigated"] == 5


def test_scanner_paths():
    assert si.is_scanner_path("/.git/config") and si.is_scanner_path("/wp-login.php")
    assert si.is_scanner_path("/index.php") and not si.is_scanner_path("/index.php", uses_php=True)
    assert not si.is_scanner_path("/productos/zapatillas")


def test_normal_browser_is_normal():
    r = si.assess(agg(), CTX)
    assert r["verdict"] == "normal" and r["severity"] == "" and r["score"] == 0


def test_scanner_with_exploit_is_high_attack():
    r = si.assess(agg(scan={"/.env": 1, "/vendor/phpunit/src/Util/PHP/eval-stdin.php": 1, "/wp-login.php": 1},
                      uas={"curl/8": 3}), CTX)
    assert r["verdict"] == "ataque" and r["severity"] == "high"
    assert r["types"][0] == "scan" and "exploit" in r["types"] and "bot" in r["types"]
    assert any("CVE-2017-9841" in s["label"] for s in r["signals"])


def test_credential_stuffing_on_login():
    r = si.assess(agg(requests=60, status={"401": 55, "200": 5}, paths={"/api/login": 60}, peak=25), CTX)
    assert r["verdict"] == "ataque" and r["types"][0] == "credentials"
    assert any(s["id"] == "burst" for s in r["signals"])      # login limit is 20 req/min


def test_enumeration_and_tor():
    paths = {f"/orders/{1000 + i}": 1 for i in range(60)}
    r = si.assess(agg(requests=60, paths=paths, country="T1"), CTX)
    assert {"enumeration", "anonymizer"} <= set(r["types"]) and r["verdict"] == "ataque" and r["severity"] == "medium"


def test_known_traffic_is_never_attack():
    loud = dict(scan={"/.env": 1, "/.git/config": 1, "/wp-login.php": 1}, uas={"curl/8": 3})
    assert si.assess(agg(ip="9.9.9.9", **loud), CTX)["verdict"] == "conocido"
    ctx = {**CTX, "allow": [{"type": "ip", "value": "1.2.3.4"}]}
    assert si.assess(agg(**loud), ctx)["verdict"] == "conocido"
    assert si.assess(agg(uas={"DeployWM-Probe (abc)": 3}, scan={"/.env": 3}), CTX)["verdict"] == "conocido"


def test_integrator_ua_from_unregistered_ip_lowers_score():
    base = agg(requests=4000, uas={"curl/8": 4000})
    spoof = agg(requests=4000, uas={"AcmeBot/2 curl/8": 4000})
    assert si.assess(spoof, CTX)["score"] == si.assess(base, CTX)["score"] - 2


def test_mitigated_is_stopped():
    r = si.assess(agg(requests=10, scan={"/.env": 1, "/.git/x": 1, "/.aws/c": 1}, uas={"curl/8": 10},
                      status={"403": 10}, mitigated=10), CTX)
    assert r["stopped"] and r["verdict"] == "ataque"


def test_keep_top_plus_signals():
    rows = [{"hour": H, "ip": f"10.0.0.{i}", "requests": 100 - i, "score": 0, "verdict": "normal"} for i in range(5)]
    rows.append({"hour": H, "ip": "6.6.6.6", "requests": 1, "score": 5, "verdict": "sospechoso"})
    kept = {r["ip"] for r in si.keep(rows, top=2)}
    assert kept == {"10.0.0.0", "10.0.0.1", "6.6.6.6"}


def row(ip, hour=H, host="a.com", verdict="ataque", severity="high", score=9, stopped=False, requests=10):
    return {"ip": ip, "hour": hour, "host": host, "country": "RU", "requests": requests, "mitigated": 0, "types": ["scan"],
            "verdict": verdict, "severity": severity, "score": score, "stopped": stopped, "signals": [], "ua": ""}


def test_rollup():
    out = si.rollup([row("1.1.1.1", verdict="sospechoso", score=3), row("1.1.1.1", hour="2026-12-29T13:00:00Z", host="b.com"),
                     row("2.2.2.2", verdict="normal", score=0), row("3.3.3.3", verdict="conocido", score=0)])
    assert [e["ip"] for e in out] == ["1.1.1.1", "2.2.2.2", "3.3.3.3"]
    first = out[0]
    assert first["verdict"] == "ataque" and first["hours"] == 2 and first["hosts"] == ["a.com", "b.com"] and first["requests"] == 20
    assert out[2]["verdict"] == "conocido"


def test_to_notify_dedups_and_skips_stopped():
    rows = [row("1.1.1.1"), row("1.1.1.1", score=12), row("2.2.2.2", stopped=True), row("3.3.3.3", severity="medium"),
            row("4.4.4.4")]
    notified = {"4.4.4.4": (NOW - timedelta(hours=2)).isoformat()}
    out = si.to_notify(rows, notified, NOW)
    assert [r["ip"] for r in out] == ["1.1.1.1"] and out[0]["score"] == 12
    old = {"4.4.4.4": (NOW - timedelta(hours=30)).isoformat()}
    assert "4.4.4.4" in [r["ip"] for r in si.to_notify(rows, old, NOW)]
    assert si.prune_notified({"a": (NOW - timedelta(days=8)).isoformat(), "b": NOW.isoformat()}, NOW) == {"b": NOW.isoformat()}
    text = si.chat_text(out, "https://x.com/")
    assert "1.1.1.1 (RU) en a.com" in text and "https://x.com/security" in text


def test_dead_url_signal():
    ctx = {**CTX, "dead": [{"path": "/payments/v1", "match": "prefix"}]}
    r = si.assess(agg(paths={"/Payments/V1/charge": 8, "/": 2}), ctx)
    assert "dead_url" in r["types"] and any("/payments/v1 (8)" in s["label"] for s in r["signals"])
    assert r["verdict"] == "sospechoso"
    assert "dead_url" not in si.assess(agg(paths={"/payments/v10": 5}), ctx)["types"]
