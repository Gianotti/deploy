from datetime import date, datetime, timedelta, timezone

import pytest

from app.services import integrator_monthly as m
from app.services.integrators import summarize_zone

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)   # today = half elapsed


def day(n: int) -> date:
    return date(2026, 12, n)


def entry(req, by=1000, e4=0, e5=0, status=None, paths=None):
    return {"requests": req, "bytes": by, "cached": 0, "errors_4xx": e4, "errors_5xx": e5,
            "status": status or {"200": req - e4 - e5}, "paths": paths or []}


def test_month_days_and_parse():
    assert m.month_days(date(2026, 12, 1), date(2026, 12, 18))[-1] == day(18)
    assert len(m.month_days(date(2026, 11, 1), date(2026, 12, 18))) == 30
    assert m.parse_month(None, day(18)) == date(2026, 12, 1)
    assert m.parse_month("2026-02", day(18)) == date(2026, 2, 1)
    with pytest.raises(ValueError):
        m.parse_month("2027-01", day(18))
    with pytest.raises(ValueError):
        m.parse_month("dic", day(18))


def test_days_to_fetch():
    sig = "abc"
    old = NOW - timedelta(hours=1)
    stored = {
        day(1): {"complete": True, "error": None, "sig": sig, "updated_at": old},     # done
        day(2): {"complete": False, "error": None, "sig": sig, "updated_at": old},    # measured mid-day
        day(3): {"complete": True, "error": None, "sig": "other", "updated_at": old}, # other setup
        day(4): {"complete": True, "error": "too old", "sig": "other", "updated_at": old},  # refused: final
        day(18): {"complete": False, "error": None, "sig": sig, "updated_at": NOW - timedelta(minutes=3)},
    }
    days = [day(1), day(2), day(3), day(4), day(5), day(18)]
    assert m.days_to_fetch(days, stored, sig, NOW) == [day(2), day(3), day(5)]
    # Today is refreshed once its copy is old enough.
    assert day(18) in m.days_to_fetch(days, stored, sig, NOW + timedelta(minutes=10))


def test_report_for_one_client_sums_days_and_averages_by_measured_days():
    stored = [
        {"day": day(1), "client_id": 7, "error": None,
         "data": {"1": entry(100, 2 * m.MB, e4=10, status={"200": 90, "404": 10},
                             paths=[{"method": "GET", "path": "/api/p/:id", "requests": 100, "bytes": 5, "errors_4xx": 10, "errors_5xx": 0}])}},
        {"day": day(2), "client_id": 7, "error": None,
         "data": {"1": entry(300, m.MB, e5=3, status={"200": 297, "502": 3}), "2": entry(50)}},
        {"day": day(3), "client_id": 7, "error": "fuera de la retención", "data": {}},
        {"day": day(18), "client_id": 7, "error": None, "data": {"1": entry(50)}},
        {"day": day(2), "client_id": 99, "error": None, "data": {"1": entry(9999)}},   # another client: ignored
    ]
    its = [{"id": 1, "name": "Sincro", "client_ids": [7]}, {"id": 2, "name": "Otro", "client_ids": [7]}]
    r = m.build_report(stored, its, [{"id": 7, "name": "Tienda"}], date(2026, 12, 1), NOW, "client")
    a = r["integrators"][0]
    assert a["name"] == "Sincro" and a["requests"] == 450
    assert a["bytes"] == 3 * m.MB + 1000 and a["mb"] == 3.0
    assert a["errors_4xx"] == 10 and a["errors_5xx"] == 3
    assert a["status_classes"] == {"2xx": 437, "3xx": 0, "4xx": 10, "5xx": 3}
    # Measured: days 1, 2 and half of today.
    assert a["days_measured"] == 3
    assert a["avg_per_day"] == round(450 / 2.5, 1)
    assert a["peak_day"] == {"day": "2026-12-02", "requests": 300}
    assert a["paths"][0]["path"] == "/api/p/:id"
    assert r["totals"]["requests"] == 500
    assert "2026-12-03" in r["unmeasured_days"] and "2026-12-01" not in r["unmeasured_days"]
    assert r["client_errors"] == [{"client_id": 7, "client_name": "Tienda", "days": 1}]
    assert r["partial"] is True and r["from"] == "2026-12-01" and r["to"] == "2026-12-18"


def test_report_for_one_integrator_adds_up_its_clients():
    stored = [
        {"day": day(1), "client_id": 1, "error": None, "data": {"5": entry(100)}},
        {"day": day(1), "client_id": 2, "error": None, "data": {"5": entry(40), "6": entry(1000)}},
    ]
    its = [{"id": 5, "name": "Sincro", "client_ids": [1, 2]}]
    r = m.build_report(stored, its, [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
                       date(2026, 12, 1), NOW, "integrator")
    it = r["integrators"][0]
    assert it["requests"] == 140 and r["totals"]["requests"] == 140    # integrator 6 is not in scope
    assert [(c["client_name"], c["requests"]) for c in it["clients"]] == [("A", 100), ("B", 40)]


def test_compact_day_from_summarize_zone_keeps_every_status_code():
    rows = [{"count": n, "sum": {"edgeResponseBytes": 10},
             "dimensions": {"clientIP": "1.2.3.4", "userAgent": "x", "clientRequestPath": f"/api/{i}",
                            "clientRequestHTTPMethodName": "GET", "edgeResponseStatus": code, "cacheStatus": "miss"}}
            for i, (n, code) in enumerate([(5, 200), (2, 404), (1, 503)])]
    s = summarize_zone({"paths": rows, "series": []}, {"1.2.3.4": 3}, "datetime", [])
    c = m.compact_day(s[3])
    assert c["requests"] == 8 and c["status"] == {"200": 5, "404": 2, "503": 1}
    assert c["errors_4xx"] == 2 and c["errors_5xx"] == 1 and c["bytes"] == 30


def test_signature_changes_with_setup():
    a = m.signature({"1.1.1.1": 1}, [("Faraday", 1)], {1: ["/api/"]})
    assert a == m.signature({"1.1.1.1": 1}, [("Faraday", 1)], {1: ["/api/"]})
    assert a != m.signature({"1.1.1.1": 1}, [("Faraday", 1)], {1: ["/api/v2/"]})


def test_email_renders_and_escapes():
    stored = [{"day": day(1), "client_id": 1, "error": None,
               "data": {"1": entry(1234, paths=[{"method": "GET", "path": "/a<b>", "requests": 1234, "bytes": 0,
                                                 "errors_4xx": 0, "errors_5xx": 0}])}}]
    r = m.build_report(stored, [{"id": 1, "name": "Sin<cro>", "client_ids": [1]}], [{"id": 1, "name": "A"}],
                       date(2026, 12, 1), NOW, "client")
    text = m.report_text(r, "Tienda")
    html = m.report_html(r, "Tienda")
    assert "Requests: 1.234" in text and "diciembre 2026" in text
    assert "Sin&lt;cro&gt;" in html and "/a&lt;b&gt;" in html and "<cro>" not in html
    assert m.report_subject(r, "Tienda") == "Estadísticas de integradores · Tienda · diciembre 2026"


def test_schedule_days_sorted_dedup_last_at_end():
    assert m.schedule_days(["last", "20", "10", 10, "Último"]) == ["10", "20", "last"]
    assert m.cron_days(m.schedule_days(["10", "20", "last"])) == "10,20,last"
    assert m.schedule_days([]) == []


@pytest.mark.parametrize("bad", ["0", "29", "31", "x"])
def test_schedule_days_rejects_days_not_in_every_month(bad):
    with pytest.raises(ValueError):
        m.schedule_days([bad])
