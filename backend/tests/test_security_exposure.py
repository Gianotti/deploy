from datetime import date, datetime, timedelta, timezone

from app.services import security_exposure as ex

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


def rec(type_, name, content, proxied=False):
    return {"type": type_, "name": name, "content": content, "proxied": proxied}


def test_compact_and_diff_dns():
    old = ex.compact_records([{"type": "A", "name": "Shop.Example.com", "content": "1.1.1.1", "proxied": True, "ttl": 1, "id": "x"},
                              {"type": "MX", "name": "example.com", "content": "mx1.mail.com"}])
    assert old[1]["name"] == "shop.example.com" and "ttl" not in old[1]
    new = [rec("A", "shop.example.com", "1.1.1.1", False), rec("MX", "example.com", "evil.mail.com"), *[]]
    ch = ex.diff_dns(old, new)
    assert {(c["change"], c["type"]) for c in ch} == {("added", "MX"), ("removed", "MX"), ("unproxied", "A")}
    a = ex.dns_anomaly("example.com", ch)
    assert a["kind"] == "dns_change" and a["severity"] == "high"
    assert ex.diff_dns(old, old) == [] and ex.dns_anomaly("example.com", []) is None
    txt = ex.dns_anomaly("example.com", ex.diff_dns([], [rec("TXT", "example.com", "x")]))
    assert txt["severity"] == "low"


def test_cert_status():
    s = ex.cert_status("a.com", NOW + timedelta(days=5), "Google Trust Services", NOW)
    assert s["status"] == "fail" and s["anomaly"]["severity"] == "high"
    assert ex.cert_status("a.com", NOW + timedelta(days=10), "X", NOW)["anomaly"]["severity"] == "medium"
    s = ex.cert_status("a.com", NOW + timedelta(days=20), "X", NOW)
    assert s["status"] == "warn" and s["anomaly"] is None
    assert ex.cert_status("a.com", NOW + timedelta(days=80), "X", NOW)["status"] == "ok"
    assert ex.cert_status("a.com", None, "", NOW, "timeout")["status"] == "unknown"


def test_new_certs():
    entries = [{"id": 1, "name_value": "*.example.com\nexample.com", "issuer_name": "GTS", "entry_timestamp": "2026-12-01"},
               {"id": 2, "name_value": "login-example.example.com", "issuer_name": "LE", "entry_timestamp": "2026-12-20"},
               {"id": 3, "name_value": "shop.example.com", "issuer_name": "LE", "entry_timestamp": "2026-12-19"}]
    fresh, a = ex.new_certs(entries, set(), {"shop.example.com"}, "example.com")
    assert len(fresh) == 3 and a is None                       # first run = baseline
    fresh, a = ex.new_certs(entries, {1}, {"shop.example.com"}, "example.com")
    assert [c["id"] for c in fresh] == [2, 3]
    assert a["kind"] == "cert_new" and a["evidence"]["certs"][0]["unknown"] == ["login-example.example.com"]
    _, a = ex.new_certs(entries, {1}, {"shop.example.com", "*.example.com"}, "example.com")
    assert a is None                                            # wildcard record covers it


def test_probe_findings_requires_signature():
    res = [{"path": "/.env", "status": 200, "body": "<!doctype html><html>app</html>"},   # SPA catch-all
           {"path": "/.git/config", "status": 200, "body": "[core]\n\trepositoryformatversion = 0"},
           {"path": "/backup.sql", "status": 404, "body": "CREATE TABLE"}]
    exposed, a = ex.probe_findings("shop.com", res)
    assert [e["path"] for e in exposed] == ["/.git/config"] and a["severity"] == "high"
    assert ex.probe_findings("shop.com", [{"path": "/.env", "status": 200, "body": "DB_PASSWORD=hunter2\n"}])[0]
    assert ex.probe_findings("shop.com", res[:1]) == ([], None)


def by_id(checks):
    return {c["id"]: c["status"] for c in checks}


def test_header_checks():
    good = {"Strict-Transport-Security": "max-age=31536000", "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'",
            "X-Content-Type-Options": "nosniff", "Server": "cloudflare"}
    c = by_id(ex.header_checks(good, ["sid=1; Path=/; Secure; HttpOnly"], "https://shop.com/"))
    assert set(c.values()) == {"ok"}
    bad = by_id(ex.header_checks({"Server": "nginx/1.18.0", "Strict-Transport-Security": "max-age=300"},
                                 ["sid=1; Path=/"], ""))
    assert bad == {"http_redirect": "fail", "hsts": "warn", "csp": "warn", "framing": "warn", "nosniff": "warn",
                   "version_leak": "warn", "cookies": "warn"}
    api = by_id(ex.header_checks({}, [], None, api=True))
    assert "csp" not in api and api["http_redirect"] == "unknown" and api["hsts"] == "fail"


def test_email_checks():
    recs = [rec("MX", "example.com", "mx.mail.com"), rec("TXT", "example.com", '"v=spf1 include:_spf.google.com ~all"'),
            rec("TXT", "_dmarc.example.com", "v=DMARC1; p=none; rua=mailto:x@example.com"),
            rec("TXT", "google._domainkey.example.com", "v=DKIM1; k=rsa; p=abc")]
    assert by_id(ex.email_checks("example.com", recs)) == {"spf": "ok", "dmarc": "warn", "dkim": "ok"}
    none = by_id(ex.email_checks("example.com", []))
    assert none == {"spf": "fail", "dmarc": "fail"}               # no MX: DKIM not required
    plus = by_id(ex.email_checks("example.com", [rec("TXT", "example.com", "v=spf1 +all"), rec("TXT", "example.com", "v=spf1 -all")]))
    assert plus["spf"] == "fail"


def test_posture_regressions():
    checks = [{"id": "ssl", "label": "SSL", "status": "fail", "detail": "flexible"},
              {"id": "hsts", "label": "HSTS", "status": "ok", "detail": ""},
              {"id": "bot", "label": "Bots", "status": "unknown", "detail": ""}]
    regs = ex.posture_regressions({"ssl": "ok", "hsts": "warn", "bot": "ok"}, checks)
    assert [r["id"] for r in regs] == ["ssl"]
    assert ex.posture_anomaly("example.com", regs)["severity"] == "high"
    assert ex.posture_regressions({}, checks) == [] and ex.posture_anomaly("x", []) is None


def test_integrator_spikes():
    today = date(2026, 12, 21)
    base = {"requests": 1000, "errors_4xx": 10, "paths": [{"method": "GET", "path": "/api/orders", "requests": 1000}]}
    days = {today - timedelta(days=i): base for i in range(2, 10)}
    assert ex.integrator_spikes({**days, today - timedelta(days=1): base}, today) is None
    spike = {"requests": 5000, "errors_4xx": 3000,
             "paths": [{"method": "GET", "path": "/api/orders", "requests": 4000}, {"method": "GET", "path": "/api/users", "requests": 1000}]}
    out = ex.integrator_spikes({**days, today - timedelta(days=1): spike}, today)
    assert len(out["reasons"]) == 3 and out["new_paths"][0]["path"] == "/api/users" and out["usual"] == 1000
    assert ex.integrator_spikes({today - timedelta(days=1): spike}, today) is None       # not enough history


def test_summarize_checks():
    assert ex.summarize_checks([{"status": "ok"}, {"status": "unknown"}]) == "ok"
    assert ex.summarize_checks([{"status": "warn"}, {"status": "fail"}]) == "fail"
    assert ex.summarize_checks([{"status": "unknown"}]) == "unknown"
