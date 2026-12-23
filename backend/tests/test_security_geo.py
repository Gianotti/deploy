from datetime import datetime, timedelta, timezone

from app.services import security_geo as geo

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def H(hours_ago: int) -> datetime:
    return NOW - timedelta(hours=hours_ago)


def hour(countries: dict, uas: dict | None = None, ips: dict | None = None) -> dict:
    return {"total": sum(countries.values()), "countries": countries, "actions": {}, "uas": uas or {}, "ips": ips or {}}


def test_compact_blocked_keeps_only_cloudflare_stops():
    z = {
        "c": [{"count": 50, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "RU",
                                           "edgeResponseStatus": 403, "securityAction": "managed_challenge"}},
              {"count": 9, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "AR",
                                          "edgeResponseStatus": 403, "securityAction": "unknown"}}],
        "u": [{"count": 50, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "RU",
                                           "userAgent": "python-requests/2.31", "securityAction": "block"}}],
        "i": [{"count": 30, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "RU",
                                           "clientIP": "1.1.1.1", "securityAction": "block"}},
              {"count": 20, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "RU",
                                           "clientIP": "1.1.1.2", "securityAction": "block"}}],
    }
    out = geo.compact_blocked(z, "action")["2026-12-23T10:00:00Z"]
    assert out["total"] == 50 and out["countries"] == {"RU": 50}
    assert out["ips"] == {"RU": 2} and sum(out["uas"][next(iter(out["uas"]))].values()) == 50


def test_compact_blocked_origin_mode():
    z = {"c": [{"count": 5, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "CN",
                                           "edgeResponseStatus": 403, "originResponseStatus": 0}},
               {"count": 7, "dimensions": {"datetimeHour": "2026-12-23T10:00:00Z", "clientCountryName": "AR",
                                           "edgeResponseStatus": 403, "originResponseStatus": 403}}]}
    assert geo.compact_blocked(z, "origin")["2026-12-23T10:00:00Z"]["countries"] == {"CN": 5}


def test_ranking_and_change():
    hours = {H(2): hour({"RU": 100, "CN": 40}, ips={"RU": 12}), H(30): hour({"RU": 50}),
             H(24 * 8): hour({"RU": 30, "BR": 10})}
    r = geo.ranking(hours, NOW, 7)
    assert [x["country"] for x in r["rows"]] == ["RU", "CN"]
    ru = r["rows"][0]
    assert ru["blocked"] == 150 and ru["previous"] == 30 and ru["change"] == 4.0 and ru["peak_ips_hour"] == 12
    assert r["rows"][1]["new"] and r["total"] == 190 and r["previous_total"] == 40


def test_merge_hosts():
    m = geo.merge_hosts({"a": {H(1): hour({"RU": 3}, {"curl": {"RU": 3}})}, "b": {H(1): hour({"RU": 2, "CN": 1}, {"curl": {"RU": 2}})}})
    assert m[H(1)]["countries"] == {"RU": 5, "CN": 1} and m[H(1)]["uas"]["curl"] == {"RU": 5}


def test_new_countries_needs_history():
    hours = {H(2): hour({"KP": 30, "RU": 30}), H(48): hour({"RU": 10})}
    assert geo.new_countries(hours, NOW) == []          # not enough stored history yet
    hours[H(24 * 5)] = hour({"RU": 1})
    assert geo.new_countries(hours, NOW) == [{"country": "KP", "blocked": 30}]


def test_risers():
    hours = {H(2): hour({"RU": 700})}
    for d in range(2, 9):
        hours[H(24 * d)] = hour({"RU": 30})
    assert geo.risers(hours, NOW)[0]["country"] == "RU"
    assert geo.risers({H(2): hour({"RU": 700})}, NOW) == []     # never blocked before: that is "new", not a riser


def test_hops_detects_rotation():
    hours = {}
    for i, c in enumerate(["DE", "DE", "NL", "NL", "SG", "US"]):
        hours[H(10 - i)] = hour({c: 20}, {"python-requests/#": {c: 20}})
    out = geo.hops(hours, NOW)
    assert out and out[0]["family"] == "python-requests/#" and out[0]["countries"] == 4
    assert [s["country"] for s in out[0]["sequence"]] == ["DE", "NL", "SG", "US"]


def test_hops_ignores_simultaneous_countries():
    # a geo rule challenging Chrome from many countries at once: no country dominates, no hop
    hours = {H(i): hour({"DE": 10, "NL": 10, "SG": 10}, {"Chrome/#": {"DE": 10, "NL": 10, "SG": 10}}) for i in range(1, 8)}
    assert geo.hops(hours, NOW) == []


def test_hops_breaks_on_long_gaps():
    hours = {H(40): hour({"DE": 20}, {"x/#": {"DE": 20}}), H(30): hour({"NL": 20}, {"x/#": {"NL": 20}}),
             H(20): hour({"SG": 20}, {"x/#": {"SG": 20}})}
    assert geo.hops(hours, NOW) == []
