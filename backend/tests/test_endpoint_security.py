"""Unit tests for per-endpoint security metrics (no network)."""

import pytest

from app.services.cloudflare_service import classify
from app.services.endpoint_security import analyze, analyze_firewall, likely_wrong_path, parse_endpoint, public_id, waf_expression

PREFIX = "/payments/intentions/"
BROWSER = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15"


def g(count, **dims):
    return {"count": count, "dimensions": dims}


def test_parse_endpoint_strips_params_and_scheme():
    assert parse_endpoint("https://api.secure.avenidamas.io/payments/intentions/:publicId") == (
        "api.secure.avenidamas.io", "/payments/intentions/")
    assert parse_endpoint("API.X.io/payments/intentions/{id}/confirm?a=1") == ("api.x.io", "/payments/intentions/")
    assert parse_endpoint("api.x.io/payments/intentions") == ("api.x.io", "/payments/intentions/")


@pytest.mark.parametrize("bad", ["", "https://api.x.io/", "https://api.x.io/:id", "nohost"])
def test_parse_endpoint_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        parse_endpoint(bad)


def test_public_id_takes_first_segment():
    assert public_id("/payments/intentions/abc123", PREFIX) == "abc123"
    assert public_id("/payments/intentions/abc123/status", PREFIX) == "abc123"
    assert public_id("/payments/other/abc", PREFIX) is None
    assert public_id("/payments/intentions/", PREFIX) is None


def _zone(attacker_ids=40):
    paths = [g(3, clientIP="6.6.6.6", clientRequestPath=f"{PREFIX}id{i}") for i in range(attacker_ids)]
    paths += [g(4, clientIP="1.1.1.1", clientRequestPath=f"{PREFIX}mine")]
    return {
        "total": [g(124)],
        "series": [g(60, datetimeMinute="2026-12-15T10:00:00Z"), g(64, datetimeMinute="2026-12-15T10:01:00Z")],
        "status": [g(80, edgeResponseStatus=404), g(44, edgeResponseStatus=200)],
        "methods": [g(124, clientRequestHTTPMethodName="GET")],
        "countries": [g(124, clientCountryName="AR")],
        "uas": [g(120, userAgent="python-requests/2.31"), g(4, userAgent=BROWSER)],
        "ips": [g(120, clientIP="6.6.6.6", clientCountryName="US", clientASNDescription="Telecom X"),
                g(4, clientIP="1.1.1.1", clientCountryName="AR", clientASNDescription="Telecom X")],
        "ipStatus": [g(80, clientIP="6.6.6.6", edgeResponseStatus=404), g(40, clientIP="6.6.6.6", edgeResponseStatus=200),
                     g(4, clientIP="1.1.1.1", edgeResponseStatus=200)],
        "ipUA": [g(120, clientIP="6.6.6.6", userAgent="python-requests/2.31"), g(4, clientIP="1.1.1.1", userAgent=BROWSER)],
        "ipMethod": [g(120, clientIP="6.6.6.6", clientRequestHTTPMethodName="GET")],
        "ipPaths": paths,
        "ipSeries": [g(60, clientIP="6.6.6.6", datetimeMinute="a"), g(60, clientIP="6.6.6.6", datetimeMinute="b"),
                     g(2, clientIP="1.1.1.1", datetimeMinute="a")],
    }


def test_attacker_is_flagged_and_real_user_is_not():
    r = analyze(_zone(), PREFIX, 15, has_asn=True)
    by_ip = {ip["ip"]: ip for ip in r["top_ips"]}
    attacker, user = by_ip["6.6.6.6"], by_ip["1.1.1.1"]

    assert attacker["suspicion"] == "likely"
    assert attacker["distinct_ids"] == 40 and attacker["peak_rpm"] == 60
    assert any("enumeración" in reason for reason in attacker["reasons"])
    assert user["suspicion"] == "none" and user["kind"] == "browser"

    assert r["top_ips"][0]["ip"] == "6.6.6.6"
    assert r["distinct_ids"] == 41 and r["unique_ips"] == 2
    assert r["status"]["4xx"] == 80 and r["error_4xx_share"] == round(80 / 124, 3)
    assert r["suspicious_ips"] == 1
    assert "6.6.6.6" in r["waf_expression"] and "1.1.1.1" not in r["waf_expression"]


def test_peak_rpm_divides_by_bucket_size():
    z = _zone()
    r = analyze(z, PREFIX, 360, has_asn=True)   # buckets de 5 minutos
    assert r["bucket_minutes"] == 5
    assert {ip["ip"]: ip for ip in r["top_ips"]}["6.6.6.6"]["peak_rpm"] == 12


def test_empty_zone_has_no_waf_expression():
    empty = {k: [] for k in _zone()}
    r = analyze(empty, PREFIX, 60, has_asn=False)
    assert r["requests"] == 0 and r["top_ips"] == [] and r["waf_expression"] is None


def test_waf_expression_format():
    assert waf_expression(PREFIX, ["1.2.3.4", "5.6.7.8"]) == (
        '(starts_with(http.request.uri.path, "/payments/intentions/") and ip.src in {1.2.3.4 5.6.7.8})')


def test_firewall_counts_mitigated_actions_only():
    rows = [g(10, action="block", source="waf", description="Rate limit pagos", clientIP="6.6.6.6"),
            g(5, action="managed_challenge", source="firewallCustom", description="", clientIP="6.6.6.6"),
            g(3, action="log", source="waf", description="Log", clientIP="7.7.7.7")]
    f = analyze_firewall(rows)
    assert f["events"] == 18 and f["mitigated"] == 15
    assert f["top_ips"][0] == {"ip": "6.6.6.6", "requests": 15, "actions": {"block": 10, "managed_challenge": 5}}


def test_all_ips_and_user_agents_are_returned():
    z = _zone()
    extra = [g(1, clientIP=f"10.0.0.{i}", clientCountryName="AR", clientASNDescription="Telecom X") for i in range(60)]
    z["ips"] += extra
    z["ipUA"] += [g(1, clientIP="10.0.0.1", userAgent=BROWSER)]
    r = analyze(z, PREFIX, 60, has_asn=True)
    assert len(r["top_ips"]) == 62 and r["unique_ips"] == 62   # no se corta en un top fijo

    uas = {u["user_agent"]: u for u in r["user_agents"]}
    assert uas["python-requests/2.31"]["kind"] == "script" and uas["python-requests/2.31"]["ips"] == 1
    assert uas[BROWSER]["kind"] == "browser" and uas[BROWSER]["ips"] == 2
    attacker = next(ip for ip in r["top_ips"] if ip["ip"] == "6.6.6.6")
    assert attacker["user_agents"] == [{"user_agent": "python-requests/2.31", "requests": 120}]


def test_mostly_404_means_likely_wrong_path():
    assert likely_wrong_path({404: 9}, 9)
    assert not likely_wrong_path({404: 80, 200: 44}, 124)
    assert not likely_wrong_path({}, 0)
    assert analyze(_zone(), PREFIX, 60, has_asn=True)["likely_wrong_path"] is False


def test_link_previews_are_not_browsers_nor_suspicious():
    assert classify("WhatsApp/2.2644.101 W", None) == ("preview", "WhatsApp (vista previa)")
    assert classify("TelegramBot (like TwitterBot)", None)[0] == "preview"
    z = _zone()
    z["ipUA"] = [g(4, clientIP="1.1.1.1", userAgent="WhatsApp/2.23.20.0")] + z["ipUA"][:1]
    user = {ip["ip"]: ip for ip in analyze(z, PREFIX, 15, has_asn=True)["top_ips"]}["1.1.1.1"]
    assert user["kind"] == "preview" and user["suspicion"] == "none"
