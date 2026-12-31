from datetime import datetime, timezone

import pytest

from app.services import security_redirects as rd

R = {"id": 3, "host": "api.tienda.com", "path": "/payments/v1", "match": "prefix", "target": "https://placa.pages.dev/",
     "status_code": 301, "preserve_query": False}


def test_parse_source():
    assert rd.parse_source("https://www.api.tienda.com/payments/v1/") == ("api.tienda.com", "/payments/v1")
    assert rd.parse_source("api.tienda.com//payments//v1") == ("api.tienda.com", "/payments/v1")
    for bad in ("", "https://tienda.com/", "https://tienda.com/a?x=1", "tienda.com/a b",
                "tienda.com/.well-known/acme", "*/*", "/*", "*/.well-known/x", "*/*known*"):
        with pytest.raises(ValueError):
            rd.parse_source(bad)


def test_check_target_refuses_loops_and_bad_urls():
    assert rd.check_target("ftp://x.com", "a.com", "/old", "prefix")
    assert rd.check_target("https://www.a.com/old/sub", "a.com", "/old", "prefix")
    assert rd.check_target("https://a.com/OLD", "a.com", "/old", "exact")
    assert rd.check_target("https://a.com/old/sub", "a.com", "/old", "exact") is None
    assert rd.check_target("https://a.com/", "a.com", "/old", "prefix") is None
    assert rd.check_target(rd.NOWHERE, "a.com", "/old", "prefix") is None


def test_expression_and_body():
    e = rd.expression("tienda.com", "/payments/v1", "prefix")
    assert '(http.host in {"tienda.com" "www.tienda.com"})' in e
    assert 'wildcard "/payments/v1" or http.request.uri.path wildcard "/payments/v1/*"' in e
    assert 'starts_with(http.request.uri.path, "/payments/v1/")' in rd.expression("t.com", "/payments/v1", "prefix", "starts_with")
    assert rd.expression("t.com", "/x", "exact", "starts_with").endswith('(http.request.uri.path eq "/x")')
    b = rd.rule_body(R)
    fv = b["action_parameters"]["from_value"]
    assert fv["status_code"] == 301 and fv["target_url"]["value"] == R["target"] and fv["preserve_query_string"] is False
    assert rd.is_ours(b, 3) and not rd.is_ours(b, 30) and rd.is_ours(b) and rd.rule_id_of(b) == 3
    assert not rd.is_ours({"description": "[Deploy WM] Antipánico #3 X"})


def test_rule_state():
    b = rd.rule_body(R)
    assert rd.rule_state(None, R) == "missing"
    assert rd.rule_state(b, R) == "active"
    assert rd.rule_state(rd.rule_body(R, "starts_with"), R) == "active"
    assert rd.rule_state({**b, "enabled": False}, R) == "disabled"
    assert rd.rule_state(rd.rule_body({**R, "target": "https://otro.com/"}), R) == "outdated"
    assert rd.rule_state(rd.rule_body({**R, "status_code": 302}), R) == "outdated"


def test_clean_uses_default_target_and_validates():
    c = rd.clean({"source": "api.tienda.com/payments/v1", "note": " viejo "}, default_target=rd.NOWHERE)
    assert c["target"] == rd.NOWHERE and c["status_code"] == 301 and c["match"] == "prefix" and c["enabled"] and c["note"] == "viejo"
    with pytest.raises(ValueError):
        rd.clean({"source": "a.com/x"})                       # no target and no default
    with pytest.raises(ValueError):
        rd.clean({"source": "a.com/x", "target": "https://b.com", "status_code": 200})
    items = [{"id": 1, "host": "a.com", "path": "/X"}]
    assert rd.duplicate(items, "a.com", "/x") and rd.duplicate(items, "a.com", "/x", skip_id=1) is None
    assert rd.next_id(items) == 2 and rd.next_id([]) == 1


def test_chat_text():
    t = rd.chat_text("create", {**R, "note": "v1 dado de baja"}, "ana@x.com", datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc))
    assert "api.tienda.com/payments/v1/* → https://placa.pages.dev/ (301)" in t and "v1 dado de baja" in t


def grp(n, hour="2026-12-31T10:00:00Z", ip="1.1.1.1", path="/payments/v1", edge=301, origin=0, country="AR"):
    return {"count": n, "dimensions": {"datetimeHour": hour, "clientIP": ip, "clientCountryName": country,
                                        "clientRequestPath": path, "edgeResponseStatus": edge, "originResponseStatus": origin}}


def test_matching_and_filter():
    r = {"id": 1, "host": "api.tienda.com", "path": "/payments/v1", "match": "prefix"}
    assert rd.path_matches("/Payments/V1/pay", r) and rd.path_matches("/payments/v1", r)
    assert not rd.path_matches("/payments/v10", r) and not rd.path_matches("/payments/v1/x", {**r, "match": "exact"})
    f = rd.hits_filter(r, "a", "b")
    assert {"clientRequestPath": "/PAYMENTS/V1"} in f["OR"] and {"clientRequestPath_like": "/payments/v1/%"} in f["OR"]
    assert "www.api.tienda.com" in f["clientRequestHTTPHost_in"]
    assert rd.outcome(301, 0) == "redirected" and rd.outcome(200, 200) == "origin" and rd.outcome(403, 0) == "stopped"


def test_collect_and_summarize():
    r = {"id": 1, "host": "a.com", "path": "/payments/v1", "match": "prefix"}
    z = {"ips": [grp(10), grp(4, ip="2.2.2.2", edge=200, origin=200, country="RU", path="/payments/v1/x"),
                 grp(3, ip="2.2.2.2", path="/payments/v10"),                     # not ours (Cloudflare's LIKE is wider)
                 grp(5, hour="2026-12-31T11:00:00Z", edge=403)],
         "uas": [{"count": 10, "dimensions": {"datetimeHour": "2026-12-31T10:00:00Z", "clientIP": "1.1.1.1", "userAgent": "curl/8"}}]}
    hours = rd.collect_hits(z, r)
    h = hours["2026-12-31T10:00:00Z"]
    assert h["requests"] == 14 and h["redirected"] == 10 and h["origin"] == 4 and h["ips_total"] == 2
    assert h["ips"]["1.1.1.1"]["uas"] == {"curl/8": 10} and h["ips"]["2.2.2.2"]["country"] == "RU"
    s = rd.summarize(sorted(hours.items()), 7)
    assert s["totals"] == {"requests": 19, "redirected": 10, "origin": 4, "stopped": 5, "ips": 2}
    assert s["series"] == [{"t": "2026-12-31", "requests": 19, "redirected": 10, "origin": 4, "stopped": 5}]
    top = s["ips"][0]
    assert top["ip"] == "1.1.1.1" and top["requests"] == 15 and top["hours"] == 2 and top["ua"] == "curl/8"
    assert len(rd.summarize(sorted(hours.items()), 1)["series"]) == 2
    aggs = rd.ip_aggs([r], {1: hours})
    a = aggs[("2026-12-31T10:00:00Z", "2.2.2.2", "a.com")]
    assert a["paths"] == {"/payments/v1": 4} and a["status"] == {"200": 4}


def test_alerts_spike_origin_and_dedup():
    now = datetime(2026, 12, 31, 10, 30, tzinfo=timezone.utc)
    r = {"id": 1, "host": "a.com", "path": "/payments/v1", "match": "prefix", "enabled": True,
         "applied_at": "2026-12-30T00:00:00Z"}
    quiet = {f"2026-12-{d}T{h:02d}:00:00Z": {"requests": 2} for d in (28, 29, 30) for h in range(24)}
    hit = {"requests": 300, "origin": 25, "ips_total": 3, "ips": {"6.6.6.6": {"requests": 290, "country": "RU"}}}
    found = rd.alerts(r, {**quiet, "2026-12-31T10:00:00Z": hit}, now)
    assert [a["kind"] for a in found] == ["spike", "origin"]
    assert found[0]["usual"] == 0 or found[0]["usual"] <= 2
    assert not rd.alerts(r, {**quiet, "2026-12-31T10:00:00Z": {"requests": 8}}, now)
    alerted = {"1|spike": "2026-12-31T08:00:00Z"}
    assert [a["kind"] for a in rd.to_alert(r, found, alerted, now)] == ["origin"]
    t = rd.alert_text(r, found[0], "https://x.com")
    assert "6.6.6.6 (RU) 290" in t and "https://x.com/security" in t


def test_wildcards():
    assert rd.parse_source("*/payments/v1") == ("*", "/payments/v1") == rd.parse_source("/payments/v1/")
    assert rd.parse_source("https://*.Tienda.com/x") == ("*.tienda.com", "/x")
    assert rd.parse_source("tienda.com/*/payments/v1") == ("tienda.com", "/*/payments/v1")
    assert rd.zone_hint("*") is None and rd.zone_hint("*.tienda.com") == "tienda.com" and rd.zone_hint("a.com") == "a.com"
    assert rd.expression("*", "/payments/v1", "exact") == '(http.request.uri.path wildcard "/payments/v1")'
    assert rd.expression("*.t.com", "/x", "exact").startswith('(http.host wildcard "*.t.com") and ')
    r = {"host": "*.t.com", "path": "/*/v1", "match": "prefix"}
    assert rd.needs_wildcard(r) and not rd.needs_wildcard(R)
    assert rd.host_matches("api.t.com", r) and not rd.host_matches("t.org", r) and rd.host_matches("x.org", {**r, "host": "*"})
    assert rd.path_matches("/api/V1/pay", r) and not rd.path_matches("/v1", r)
    assert rd.check_target("https://api.t.com/x/v1/ok", "*.t.com", "/*/v1", "prefix")
    assert rd.check_target("https://otro.com/x/v1", "*.t.com", "/*/v1", "prefix") is None
    f = rd.hits_filter(r, "a", "b")
    assert f["clientRequestHTTPHost_like"] == "%.t.com" and {"clientRequestPath_like": "/%/v1/%"} in f["OR"]
    assert "clientRequestHTTPHost_in" not in rd.hits_filter({**r, "host": "*"}, "a", "b")
    z = {"ips": [grp(5, path="/x/v1") | {"dimensions": {**grp(5, path="/x/v1")["dimensions"], "clientRequestHTTPHost": "api.t.com"}},
                 {"count": 7, "dimensions": {**grp(7, path="/x/v1")["dimensions"], "clientRequestHTTPHost": "t.org"}}]}
    h = rd.collect_hits(z, r)["2026-12-31T10:00:00Z"]
    assert h["requests"] == 5 and h["hosts"] == {"api.t.com": 5}
    m = rd.merge_hours([{"h": {"requests": 2, "redirected": 2, "hosts": {"a": 2}, "ips": {"1": {}}}},
                        {"h": {"requests": 3, "redirected": 1, "hosts": {"b": 3}, "ips": {"2": {}}}}])["h"]
    assert m["requests"] == 5 and m["redirected"] == 3 and m["hosts"] == {"a": 2, "b": 3} and set(m["ips"]) == {"1", "2"}
    aggs = rd.ip_aggs([{**r, "id": 1}], {1: rd.collect_hits(z, r)})
    assert list(aggs) == [("2026-12-31T10:00:00Z", "1.1.1.1", "api.t.com")]
