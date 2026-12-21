from datetime import datetime, timedelta, timezone

import pytz

from app.services import security_report as sr

TZ = pytz.timezone("America/Argentina/Buenos_Aires")
WEEK = [0, 1, 2, 3, 4]


def local(y, mo, d, h, mi):
    return TZ.localize(datetime(y, mo, d, h, mi))


def test_report_slots():
    s = sr.report_slots("09:00", "18:00", 45)
    assert s[:3] == ["09:00", "09:45", "10:30"] and s[-1] == "18:00" and len(s) == 13
    assert sr.report_slots("09:00", "10:00", 45) == ["09:00", "09:45"]
    assert sr.report_slots("18:00", "09:00", 45) == []


def test_due_slot():
    mon = local(2026, 12, 21, 10, 31)                       # Monday
    assert sr.due_slot(mon, "09:00", "18:00", 45, WEEK, None) == "2026-12-21 10:30"
    assert sr.due_slot(mon, "09:00", "18:00", 45, WEEK, "2026-12-21 10:30") is None
    assert sr.due_slot(local(2026, 12, 21, 10, 50), "09:00", "18:00", 45, WEEK, None) is None   # missed by >10 min
    assert sr.due_slot(local(2026, 12, 21, 8, 59), "09:00", "18:00", 45, WEEK, None) is None
    assert sr.due_slot(local(2026, 12, 21, 18, 5), "09:00", "18:00", 45, WEEK, None) == "2026-12-21 18:00"
    assert sr.due_slot(local(2026, 12, 21, 18, 50), "09:00", "18:00", 45, WEEK, None) is None
    assert sr.due_slot(local(2026, 12, 26, 10, 30), "09:00", "18:00", 45, WEEK, None) is None   # Saturday


def test_period_start():
    assert sr.period_start(local(2026, 12, 21, 10, 30), "09:00", "18:00", 45, WEEK) == local(2026, 12, 21, 9, 45)
    # Monday's first slot covers the weekend: from Friday's last slot
    assert sr.period_start(local(2026, 12, 21, 9, 0), "09:00", "18:00", 45, WEEK) == local(2026, 12, 18, 18, 0)
    assert sr.period_start(local(2026, 12, 22, 9, 0), "09:00", "17:00", 45, WEEK) == local(2026, 12, 21, 16, 30)


def test_day_so_far():
    day = datetime(2026, 12, 21, 3, tzinfo=timezone.utc)
    now = day + timedelta(hours=2, minutes=10)
    row = {"requests": 100, "status": {"4xx": 5, "5xx": 1}, "countries": {"AR": 90, "BR": 8, "XX": 2}}
    hist = {day: row, day + timedelta(hours=1): row, day + timedelta(hours=2): row,
            day - timedelta(days=1): {"requests": 50}, day - timedelta(days=1) + timedelta(hours=1): {"requests": 50}}
    t = sr.day_so_far(hist, day, now, ["AR"])
    assert t["requests"] == 300 and t["usual"] == 100 and t["errors_4xx"] == 15 and t["outside"] == 24
    assert t["outside_countries"] == [{"country": "BR", "requests": 24}]
    assert sr.day_so_far({}, day, now, ["AR"])["usual"] is None


def inc(**k):
    base = {"id": 1, "endpoint_key": "h/login", "endpoint_label": "Login", "kind": "geo", "severity": "high",
            "title": "Tráfico desde BR", "status": "open", "hits": 3, "resolved_at": None}
    return {**base, **k}


def test_report_text():
    now, since = local(2026, 12, 21, 10, 30), local(2026, 12, 21, 9, 45)
    incidents = [inc(first_seen=now - timedelta(minutes=10), last_seen=now),
                 inc(id=2, severity="medium", title="Ráfagas", first_seen=now - timedelta(days=1), last_seen=now),
                 inc(id=3, kind="tor", status="resolved", first_seen=now - timedelta(days=1), last_seen=since,
                     resolved_at=now - timedelta(minutes=5))]
    endpoints = [{"label": "Login", "live": {"requests": 900, "rpm": 60, "rpm_peak": 120, "unique_ips": 40,
                                             "error_4xx_share": 0.12, "error_5xx_share": 0, "scripted_share": 0.05,
                                             "outside_share": 0.08,
                                             "countries": [{"country": "AR", "requests": 800, "expected": True},
                                                           {"country": "BR", "requests": 72, "expected": False}]},
                  "today": {"requests": 5000, "usual": 4000, "errors_4xx": 300, "errors_5xx": 2, "outside": 72,
                            "outside_countries": []},
                  "anomalies": [{"severity": "high", "title": "Tráfico desde BR"}]}]
    scanners = [{"host": "shop.com", "requests": 40, "ips": [{"ip": "1.1.1.1"}],
                 "families": [{"label": "WordPress", "requests": 30, "hints": ["Fuerza bruta del login de WordPress"]}]}]
    exposure = {"sites": [{"host": "shop.com", "exposed": [], "cert": {"days_left": 5}}],
                "zones": [{"zone": "shop.com", "email": [{"label": "DMARC", "status": "fail"}]}],
                "dns_recent": [{"zone": "shop.com", "changes": [{}, {}]}]}
    txt = sr.report_text(now_local=now, since_local=since, every=45, incidents=incidents, endpoints=endpoints,
                         scanners=scanners, exposure=exposure, offenders=[{"ip": "1.1.1.1", "country": "BR", "incidents": 2, "endpoints": ["Login"]}],
                         checked_at_local=now - timedelta(minutes=3), check_error=None, base_url="https://x.com/")
    assert "reporte de las 10:30" in txt and "Período 09:45–10:30" in txt
    assert "🔴 1 alta · 🟠 1 media" in txt
    assert "*Nuevos en el período (1):*" in txt and "*Siguen abiertos (1):*" in txt and "Resueltos en el período: 1 (Tor)" in txt
    assert "900 pedidos (60/min, pico 120/min)" in txt and "4xx 12%" in txt and "BR 72" in txt
    assert "Hoy: 5.000 pedidos (habitual 4.000, +25%)" in txt
    assert "WordPress 30" in txt and "Fuerza bruta del login" in txt
    assert "vence en 5 días" in txt and "falta DMARC" in txt and "shop.com (2)" in txt
    assert "1.1.1.1 (BR)" in txt and txt.endswith("https://x.com/security")
    quiet = sr.report_text(now_local=now, since_local=now - timedelta(days=3), every=45, incidents=[], endpoints=[],
                           scanners=[], exposure={}, offenders=[], checked_at_local=None, check_error="boom")
    assert "✅ *Sin incidentes abiertos*" in quiet and "La última revisión falló: boom" in quiet and "18/12" in quiet


def test_report_separates_what_cloudflare_stops():
    now = local(2026, 12, 21, 10, 30)
    inc = dict(endpoint_key="k", endpoint_label="Login", hits=1, status="open", first_seen=now - timedelta(minutes=10),
               last_seen=now, resolved_at=None)
    incidents = [{**inc, "kind": "enumeration", "severity": "low", "title": "Enumeración", "evidence": {"mitigated": True}},
                 {**inc, "kind": "geo", "severity": "medium", "title": "Países", "evidence": {}}]
    endpoints = [{"label": "Login", "live": {"requests": 100, "rpm": 6, "unique_ips": 3, "error_4xx_share": 0.5,
                                            "error_5xx_share": 0, "scripted_share": 0, "mitigated": 50, "mitigated_share": 0.5,
                                            "mitigated_actions": {"bloqueo": 50}},
                  "anomalies": [{"severity": "low", "title": "Enumeración", "mitigated": True}]}]
    txt = sr.report_text(now_local=now, since_local=now - timedelta(minutes=45), every=45, incidents=incidents,
                         endpoints=endpoints, scanners=[], exposure={}, offenders=[], checked_at_local=now,
                         check_error=None)
    assert "🟠 1 media" in txt and "baja" not in txt
    assert "🛡️ Ya frenados por Cloudflare (1)" in txt and "Nuevos en el período (1)" in txt
    assert "🛡️ Cloudflare frenó 50 (50%): bloqueo 50" in txt and "Enumeración (ya frenado)" in txt
