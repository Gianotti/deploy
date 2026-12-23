"""Countries Cloudflare blocks the most ("Países bloqueados" in /security). Pure: no DB, no network.

Every security check stores, per watched host and UTC hour, what Cloudflare stopped (see
`endpoint_security.is_mitigated()`) by country, by User-Agent family × country and the distinct IPs
per country (`compact_blocked()`). From those hours:
- `ranking()`: top countries of the period vs. the previous period of the same length.
- `new_countries()`: countries blocked in the last 24 h that were never blocked in the 7 days before.
- `risers()`: countries blocked far more than their usual daily volume.
- `hops()`: "country hopping" — the same client (UA family) stopped from one country and, once that
  stops, showing up from another one, and another (rotating proxies/VPNs to dodge geo rules).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.services.endpoint_security import is_mitigated
from app.services.security_anomalies import UNKNOWN_COUNTRIES, ua_family

KEY_PREFIX = "blocked|"          # SecurityEndpointHour.endpoint_key = KEY_PREFIX + host
UA_KEEP = 60                     # UA families stored per hour (top by blocked requests)
HOP_MIN_REQUESTS = 10            # a country counts in a hop sequence with at least this many blocked requests
HOP_MIN_COUNTRIES = 3
HOP_DOMINANCE = 0.6              # share of the family's blocked requests in that hour
HOP_MIN_HOURLY = 3
HOP_MAX_GAP_HOURS = 3
HOP_WINDOW_HOURS = 48
NEW_MIN_REQUESTS = 20
NEW_MIN_HISTORY_DAYS = 3
RISER_FACTOR = 3.0
RISER_MIN_REQUESTS = 100


def _iso(h: str) -> str:
    return h.replace("+00:00", "Z")


def compact_blocked(z: dict, mode: str) -> dict[str, dict]:
    """Rows of the blocked-hours query (aliases `c`: hour×country, `u`: hour×country×UA,
    `i`: hour×country×IP, each with the mode's dims) → {iso hour: {total, countries, actions, uas, ips}}."""
    out: dict[str, dict] = {}

    def hour(d: dict) -> dict:
        return out.setdefault(_iso(d["datetimeHour"]), {"total": 0, "countries": {}, "actions": {}, "uas": {}, "ips": {}})

    for g in z.get("c") or []:
        d = g["dimensions"]
        if not is_mitigated(d, mode):
            continue
        h, c, n = hour(d), d.get("clientCountryName") or "", g["count"]
        h["total"] += n
        h["countries"][c] = h["countries"].get(c, 0) + n
        act = (d.get("securityAction") or "?") if mode == "action" else str(d.get("edgeResponseStatus"))
        h["actions"][act] = h["actions"].get(act, 0) + n
    fams: dict[str, dict[str, dict[str, int]]] = {}
    for g in z.get("u") or []:
        d = g["dimensions"]
        if not is_mitigated(d, mode):
            continue
        f = fams.setdefault(_iso(d["datetimeHour"]), {}).setdefault(ua_family(d.get("userAgent") or ""), {})
        c = d.get("clientCountryName") or ""
        f[c] = f.get(c, 0) + g["count"]
    for k, by_fam in fams.items():
        top = sorted(by_fam.items(), key=lambda kv: -sum(kv[1].values()))[:UA_KEEP]
        out.setdefault(k, {"total": 0, "countries": {}, "actions": {}, "uas": {}, "ips": {}})["uas"] = dict(top)
    ips: dict[str, dict[str, set]] = {}
    for g in z.get("i") or []:
        d = g["dimensions"]
        if is_mitigated(d, mode):
            ips.setdefault(_iso(d["datetimeHour"]), {}).setdefault(d.get("clientCountryName") or "", set()).add(d["clientIP"])
    for k, by_c in ips.items():
        if k in out:
            out[k]["ips"] = {c: len(s) for c, s in by_c.items()}
    return out


def merge_hosts(per_host: dict[str, dict[datetime, dict]]) -> dict[datetime, dict]:
    """{host: {hour: data}} → {hour: data summed across hosts}."""
    out: dict[datetime, dict] = {}
    for hours in per_host.values():
        for h, d in hours.items():
            m = out.setdefault(h, {"total": 0, "countries": {}, "actions": {}, "uas": {}, "ips": {}})
            m["total"] += d.get("total") or 0
            for f in ("countries", "actions", "ips"):
                for k, n in (d.get(f) or {}).items():
                    m[f][k] = m[f].get(k, 0) + n
            for fam, cs in (d.get("uas") or {}).items():
                mf = m["uas"].setdefault(fam, {})
                for c, n in cs.items():
                    mf[c] = mf.get(c, 0) + n
    return out


def _span(hours: dict[datetime, dict], a: datetime, b: datetime) -> dict[str, int]:
    tot: dict[str, int] = {}
    for h, d in hours.items():
        if a <= h < b:
            for c, n in (d.get("countries") or {}).items():
                tot[c] = tot.get(c, 0) + n
    return tot


def _known(c: str) -> bool:
    return c not in UNKNOWN_COUNTRIES


def ranking(hours: dict[datetime, dict], now: datetime, days: int, limit: int = 20) -> dict:
    """Top blocked countries in the last `days` vs. the `days` before, with a daily series and the
    peak of distinct IPs in one hour."""
    start, prev_start = now - timedelta(days=days), now - timedelta(days=2 * days)
    cur, prev = _span(hours, start, now), _span(hours, prev_start, start)
    total = sum(cur.values())
    first_seen: dict[str, datetime] = {}
    for h in sorted(hours):
        for c, n in (hours[h].get("countries") or {}).items():
            if n:
                first_seen.setdefault(c, h)
    peak_ips: dict[str, int] = {}
    daily: dict[str, dict[str, int]] = {}
    bucket = "%Y-%m-%dT%H:00:00Z" if days <= 1 else "%Y-%m-%d"
    for h, d in hours.items():
        if start <= h < now:
            for c, n in (d.get("ips") or {}).items():
                peak_ips[c] = max(peak_ips.get(c, 0), n)
            for c, n in (d.get("countries") or {}).items():
                daily.setdefault(c, {})
                k = h.strftime(bucket)
                daily[c][k] = daily[c].get(k, 0) + n
    rows = []
    for c, n in sorted(cur.items(), key=lambda kv: -kv[1])[:limit]:
        p = prev.get(c, 0)
        rows.append({"country": c, "blocked": n, "share": round(n / total, 3) if total else 0.0, "previous": p,
                     "change": round((n - p) / p, 2) if p else None, "new": p == 0,
                     "peak_ips_hour": peak_ips.get(c, 0),
                     "first_seen": first_seen[c].strftime("%Y-%m-%dT%H:%M:%SZ") if c in first_seen else None,
                     "series": [{"t": k, "blocked": v} for k, v in sorted(daily.get(c, {}).items())]})
    series: dict[str, int] = {}
    for h, d in hours.items():
        if start <= h < now:
            k = h.strftime(bucket)
            series[k] = series.get(k, 0) + (d.get("total") or 0)
    return {"total": total, "previous_total": sum(prev.values()), "countries": len([c for c in cur if cur[c]]),
            "rows": rows, "series": [{"t": k, "blocked": v} for k, v in sorted(series.items())]}


def new_countries(hours: dict[datetime, dict], now: datetime) -> list[dict]:
    """Countries with ≥ NEW_MIN_REQUESTS blocked in the last 24 h and none in the 7 days before
    (only once there are NEW_MIN_HISTORY_DAYS of stored history)."""
    day = now - timedelta(hours=24)
    if not hours or (day - min(hours)).days < NEW_MIN_HISTORY_DAYS:
        return []
    cur, before = _span(hours, day, now), _span(hours, day - timedelta(days=7), day)
    return [{"country": c, "blocked": n} for c, n in sorted(cur.items(), key=lambda kv: -kv[1])
            if _known(c) and n >= NEW_MIN_REQUESTS and not before.get(c)]


def risers(hours: dict[datetime, dict], now: datetime) -> list[dict]:
    """Countries whose last 24 h are ≥ RISER_FACTOR × their average day of the previous 7 (that had blocks)."""
    day = now - timedelta(hours=24)
    cur, before = _span(hours, day, now), _span(hours, day - timedelta(days=7), day)
    out = []
    for c, n in cur.items():
        usual = before.get(c, 0) / 7
        if _known(c) and n >= RISER_MIN_REQUESTS and usual and n >= usual * RISER_FACTOR:
            out.append({"country": c, "blocked": n, "usual_day": round(usual), "ratio": round(n / usual, 1)})
    return sorted(out, key=lambda r: -r["ratio"])


def hops(hours: dict[datetime, dict], now: datetime, window_hours: int = HOP_WINDOW_HOURS) -> list[dict]:
    """Clients (UA families) whose blocked traffic moves from one country to another, and another:
    per hour, the family's dominant country (≥ HOP_DOMINANCE of its blocked requests); consecutive
    hours with the same one form a run, and a hop is a change of country between runs at most
    HOP_MAX_GAP_HOURS apart. Countries blocked at the same time (a geo rule challenging every
    browser from abroad) have no dominant one, so they never make a hop."""
    start = now - timedelta(hours=window_hours)
    per_fam: dict[str, list[tuple[datetime, str, int]]] = {}
    for h in sorted(hours):
        if not start <= h < now:
            continue
        for fam, cs in (hours[h].get("uas") or {}).items():
            known = {c: n for c, n in cs.items() if _known(c)}
            tot = sum(cs.values())
            if not known or not tot:
                continue
            c, n = max(known.items(), key=lambda kv: kv[1])
            if n >= tot * HOP_DOMINANCE and n >= HOP_MIN_HOURLY:
                per_fam.setdefault(fam, []).append((h, c, n))
    out = []
    for fam, points in per_fam.items():
        runs: list[dict] = []
        for h, c, n in points:
            r = runs[-1] if runs else None
            if r and r["country"] == c and h - r["last"] <= timedelta(hours=HOP_MAX_GAP_HOURS):
                r["last"], r["blocked"] = h, r["blocked"] + n
            else:
                runs.append({"country": c, "first": h, "last": h, "blocked": n})
        runs = [r for r in runs if r["blocked"] >= HOP_MIN_REQUESTS]
        best: list[dict] = []
        seq: list[dict] = []
        for r in runs:
            if seq and r["first"] - seq[-1]["last"] > timedelta(hours=HOP_MAX_GAP_HOURS):
                seq = []
            if seq and seq[-1]["country"] == r["country"]:
                seq[-1] = {**seq[-1], "last": r["last"], "blocked": seq[-1]["blocked"] + r["blocked"]}
            else:
                seq.append(r)
            if len({x["country"] for x in seq}) > len({x["country"] for x in best}):
                best = list(seq)
        if len({x["country"] for x in best}) >= HOP_MIN_COUNTRIES:
            out.append({"family": fam or "(sin User-Agent)", "hops": len(best) - 1,
                        "countries": len({x["country"] for x in best}),
                        "blocked": sum(x["blocked"] for x in best),
                        "sequence": [{"country": x["country"], "blocked": x["blocked"],
                                      "from": x["first"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                                      "to": (x["last"] + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")} for x in best]})
    return sorted(out, key=lambda r: (-r["countries"], -r["blocked"]))[:15]


def summary(hours: dict[datetime, dict], now: datetime, days: int) -> dict:
    return {"ranking": ranking(hours, now, days), "new_countries": new_countries(hours, now),
            "risers": risers(hours, now), "hops": hops(hours, now)}
