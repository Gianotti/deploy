from datetime import datetime, timedelta, timezone

from app.services import security_firewall as fw

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def ev(**k):
    base = {"datetime": "2026-12-24T10:15:03Z", "rayName": "8f1", "action": "block", "source": "firewallCustom",
            "ruleId": "r1", "description": "Bloqueo PHP", "clientIP": "1.2.3.4", "clientCountryName": "RU",
            "clientAsn": "12345", "clientASNDescription": "EVILHOST", "clientRequestHTTPHost": "shop.x.com",
            "clientRequestHTTPMethodName": "GET", "clientRequestPath": "/wp-login.php", "userAgent": "curl/8"}
    return {**base, **k}


def test_from_firewall():
    e = fw.from_firewall([ev(), ev(action="managed_challenge_non_interactive_solved", rayName="8f2")], "x.com")
    assert e[0]["fingerprint"] == "x.com|8f1|r1|block" and e[0]["asn"] == 12345 and e[0]["stopped"]
    assert e[0]["occurred_at"] == datetime(2026, 12, 24, 10, 15, 3, tzinfo=timezone.utc)
    assert not e[1]["stopped"]                     # a person solved the challenge
    assert fw.from_firewall([ev(clientAsn=None)], "x.com")[0]["asn"] is None


def test_from_requests_keeps_only_cloudflare_stops():
    def g(n, **d):
        dims = {"datetimeFiveMinutes": "2026-12-24T10:15:00Z", "clientIP": "5.6.7.8", "clientCountryName": "CN",
                "clientRequestHTTPHost": "shop.x.com", "clientRequestHTTPMethodName": "POST", "clientRequestPath": "/login",
                "userAgent": "python", "edgeResponseStatus": 403, **d}
        return {"count": n, "dimensions": dims}
    rows = [g(7, originResponseStatus=0), g(3, originResponseStatus=403)]
    out = fw.from_requests(rows, "x.com", "origin")
    assert len(out) == 1 and out[0]["count"] == 7 and out[0]["action"] == "403" and out[0]["source"] == "edge"
    again = fw.from_requests(rows, "x.com", "origin")
    assert again[0]["fingerprint"] == out[0]["fingerprint"]         # stable: re-syncs update the count
    a = fw.from_requests([g(4, securityAction="block", securitySource="firewallCustom")], "x.com", "action")
    assert a[0]["action"] == "block" and a[0]["source"] == "firewallCustom"


def test_next_cursor():
    start, end = NOW - timedelta(hours=1), NOW
    assert fw.next_cursor([ev()], start, end, 10) == (end, True)
    rows = [ev(datetime="2026-12-24T11:20:00Z")] * 2
    assert fw.next_cursor(rows, start, end, 2) == (datetime(2026, 12, 24, 11, 20, tzinfo=timezone.utc), False)
    stuck = [ev(datetime="2026-12-24T11:00:00Z")] * 2
    assert fw.next_cursor(stuck, start, end, 2)[0] == start + timedelta(seconds=1)


def test_block_expression_respects_limit():
    ips = [f"10.0.{i // 256}.{i % 256}" for i in range(600)]
    b = fw.block_expression(ips)
    assert len(b["expression"]) <= fw.EXPR_MAX and b["included"] + b["left_out"] == 600 and b["left_out"] > 0
    assert fw.block_expression([])["expression"] is None


def h(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).replace(minute=0)


def test_summarize_recurrence_and_flags():
    ip_hours = [
        {"ip": "1.1.1.1", "hour": h(50), "events": 10, "stopped": 10},     # two different days → recurrent
        {"ip": "1.1.1.1", "hour": h(2), "events": 5, "stopped": 5},
        {"ip": "2.2.2.2", "hour": h(3), "events": 40, "stopped": 40},      # one burst → not recurrent
        {"ip": "3.3.3.3", "hour": h(30), "events": 3, "stopped": 0},
        {"ip": "3.3.3.3", "hour": h(5), "events": 3, "stopped": 3},        # integrator → never in the block rule
        {"ip": "4.4.4.4", "hour": h(26), "events": 2, "stopped": 2},
        {"ip": "4.4.4.4", "hour": h(9), "events": 2, "stopped": 2},        # allowlisted
    ]
    dims = [{"ip": r["ip"], "action": "block", "source": "firewallCustom", "rule": "PHP", "country": "RU",
             "asn_name": "EVIL", "host": "shop.x.com", "events": r["events"], "stopped": r["stopped"]} for r in ip_hours]
    s = fw.summarize(ip_hours, dims, NOW, 7, {"3.3.3.3": "Acme"}, {"4.4.4.4"})
    by = {r["ip"]: r for r in s["ips"]}
    assert by["1.1.1.1"]["recurrent"] and by["1.1.1.1"]["persistent"] and by["1.1.1.1"]["days_active"] == 2
    assert not by["2.2.2.2"]["recurrent"]
    assert by["3.3.3.3"]["integrator"] == "Acme" and s["totals"]["integrators_hit"] == 1
    assert s["block"]["list"] == "1.1.1.1"
    assert s["totals"]["events"] == 65 and s["totals"]["ips"] == 4
    assert s["rules"][0]["rule"] == "PHP" and s["rules"][0]["ips"] == 4
    assert s["by_source"][0]["label"] == "Reglas personalizadas"
    assert sum(x["events"] for x in s["series"]) == 65


def test_labels():
    assert fw.action_label("managed_challenge") == "Managed Challenge" and fw.action_label("weird") == "weird"
    assert fw.source_label("firewallManaged") == "WAF administrado"


def test_top_recurrent_is_the_most_recurrent_tenth():
    ip_hours, dims = [], []
    for i in range(20):                                  # 20 recurrent IPs, IP i active in i + 2 hours
        ip = f"8.8.8.{i}"
        for k in range(i + 2):
            ip_hours.append({"ip": ip, "hour": h(4 * k + 1), "events": 1, "stopped": 1})
        dims.append({"ip": ip, "action": "block", "source": "edge", "rule": None, "country": "BR",
                     "asn_name": "", "host": "a.com", "events": i + 2, "stopped": i + 2})
    ip_hours.append({"ip": "6.6.6.6", "hour": h(1), "events": 500, "stopped": 500})     # loud but one burst
    s = fw.summarize(ip_hours, dims, NOW, 7, {"8.8.8.18": "Acme"}, set())
    top = {r["ip"] for r in s["ips"] if r["top_recurrent"]}
    assert top == {"8.8.8.19", "8.8.8.18"} and s["totals"]["top_recurrent"] == 2
    assert s["totals"]["top_recurrent_min_hours"] == 20
    assert s["block_top"]["list"] == "8.8.8.19"           # integrators never in the rule
    one = fw.summarize([r for r in ip_hours if r["ip"] == "8.8.8.1"], dims[1:2], NOW, 7, {}, set())
    assert one["totals"]["top_recurrent"] == 1             # at least one when there are recurrent IPs
