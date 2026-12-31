from datetime import datetime, timezone

import pytest

from app.services import security_redirects as rd

R = {"id": 3, "host": "api.tienda.com", "path": "/payments/v1", "match": "prefix", "target": "https://placa.pages.dev/",
     "status_code": 301, "preserve_query": False}


def test_parse_source():
    assert rd.parse_source("https://www.api.tienda.com/payments/v1/") == ("api.tienda.com", "/payments/v1")
    assert rd.parse_source("api.tienda.com//payments//v1") == ("api.tienda.com", "/payments/v1")
    for bad in ("", "/payments/v1", "https://tienda.com/", "https://tienda.com/a?x=1", "tienda.com/a b",
                "tienda.com/.well-known/acme", "tienda.com/a*"):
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


def test_summarize_hits_and_chat():
    g = [{"count": 10, "dimensions": {"edgeResponseStatus": 301, "clientIP": "1.1.1.1"}},
         {"count": 4, "dimensions": {"edgeResponseStatus": 404, "clientIP": "2.2.2.2"}},
         {"count": 1, "dimensions": {"edgeResponseStatus": 301, "clientIP": "2.2.2.2"}}]
    s = rd.summarize_hits(g)
    assert s == {"requests": 15, "redirected": 11, "ips": 2, "statuses": {"301": 11, "404": 4}}
    t = rd.chat_text("create", {**R, "note": "v1 dado de baja"}, "ana@x.com", datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc))
    assert "api.tienda.com/payments/v1/* → https://placa.pages.dev/ (301)" in t and "v1 dado de baja" in t
