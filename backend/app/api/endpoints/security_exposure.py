"""/security → Exposición (admin only): DNS changes, certificates, our own sites (exposed files,
headers), e-mail authentication, posture regressions and integrator spikes.

The scheduler job `exposure_checks` runs every hour: DNS and posture are compared every run,
the rest (TLS, crt.sh, probes, headers, e-mail, integrators) once a day. Results are kept in
IntegrationConfig so the tab survives restarts; findings become `security_incidents` through the
same `_record()` as the anomalies (same dedup and Google Chat notification).
Probes are plain GETs to our own hosts with `probe_ua()`, which the anomaly checks ignore.
"""
from __future__ import annotations

import json
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import _watched, get_cf_creds
from app.api.endpoints.integrators import monitored_hosts
from app.schemas.client import split_hosts
from app.api.endpoints.security import _record, load_config, probe_ua
from app.db.base import SessionLocal, get_db
from app.models.client import Client
from app.models.integration_config import IntegrationConfig
from app.models.integrator import Integrator, IntegratorTrafficDay
from app.services import cloudflare_service as cf
from app.services import security_anomalies as sa
from app.services import security_exposure as ex
from app.services import security_posture as posture

router = APIRouter(prefix="/security/exposure", tags=["security"], dependencies=[Depends(require_admin)])

STATE_KEY = "security_exposure_state"
DNS_KEY = "security_dns_snapshot"
DNS_LOG_KEY = "security_dns_log"
CT_KEY = "security_ct_seen"
POSTURE_KEY = "security_posture_last"
FULL_EVERY = timedelta(hours=23)
_lock = threading.Lock()
_running = {"value": False}


# ── Storage helpers ───────────────────────────────────────────────────────────

def _get(db: Session, key: str, default):
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    try:
        return json.loads(row.value) if row else default
    except Exception:
        return default


def _set(db: Session, key: str, value) -> None:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    text = json.dumps(value, default=str)
    if row:
        row.value = text
    else:
        db.add(IntegrationConfig(key=key, value=text))
    db.commit()


def _hosts(db: Session) -> dict[str, bool]:
    """{host: is_api} — watched URLs' hosts plus every client's site and API hosts."""
    out: dict[str, bool] = {}
    for w in _watched(db):
        out[w["host"]] = out.get(w["host"], False) or w.get("kind") == "api"
    for c in db.query(Client).all():
        api = {cf.normalize_host(h) for h in split_hosts(c.api_hosts) if h}
        for h in monitored_hosts(c):
            out[h] = out.get(h, False) or h in api
    return out


# ── Fetches (network, no DB) ─────────────────────────────────────────────────

def _dns_records(token: str, zone_id: str) -> list[dict]:
    out, page = [], 1
    while True:
        d = cf._request(token, "GET", f"/zones/{zone_id}/dns_records?per_page=500&page={page}")
        if not d.get("success"):
            msg = "; ".join(str(e.get("message")) for e in d.get("errors") or []) or "error"
            raise RuntimeError(msg + (" — el token necesita Zone → DNS → Read" if "auth" in msg.lower() else ""))
        out += d["result"]
        info = d.get("result_info") or {}
        if page >= (info.get("total_pages") or 1):
            return out
        page += 1


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: D401
        return None


def _http(url: str, ua: str, follow: bool = True, max_bytes: int = 4096) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        resp = opener.open(req, timeout=10)
    except urllib.error.HTTPError as e:
        resp = e
    body = resp.read(max_bytes)
    return {"status": resp.getcode(),
            "headers": {k.lower(): v for k, v in resp.headers.items()},
            "cookies": resp.headers.get_all("Set-Cookie") or [], "body": body.decode("latin-1", "replace")}


def _cert(host: str) -> tuple[datetime | None, str, str | None]:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=10) as sock, ctx.wrap_socket(sock, server_hostname=host) as s:
            c = s.getpeercert()
    except ssl.SSLCertVerificationError as e:
        return None, "", f"certificado inválido: {e.verify_message}"
    except Exception as e:
        return None, "", str(e)[:200]
    not_after = datetime.fromtimestamp(ssl.cert_time_to_seconds(c["notAfter"]), timezone.utc)
    issuer = dict(x[0] for x in c.get("issuer") or [])
    return not_after, issuer.get("organizationName") or issuer.get("commonName") or "", None


def _site(host: str, api: bool, ua: str) -> dict:
    out: dict = {"host": host, "api": api}
    not_after, issuer, err = _cert(host)
    out["cert"] = ex.cert_status(host, not_after, issuer, datetime.now(timezone.utc), err)
    if err and err.startswith("certificado inválido"):
        out["cert"].update(status="fail", detail=err)
    try:
        home = _http(f"https://{host}/", ua)
        try:
            plain = _http(f"http://{host}/", ua, follow=False)
            redirect = plain["headers"].get("location", "") if 300 <= plain["status"] < 400 else ""
        except Exception:
            redirect = None
        out["headers"] = ex.header_checks(home["headers"], home["cookies"], redirect, api)
        out["challenged"] = home["status"] in (403, 503) and "cf-mitigated" in home["headers"]
    except Exception as e:
        out["headers_error"] = str(e)[:200]
        out.update(exposed=[], anomaly=None, probes=0)     # the host doesn't answer: nothing to probe
        return out
    results = []
    for path, _, _ in ex.PROBES:
        try:
            r = _http(f"https://{host}{path}", ua)
            results.append({"path": path, "status": r["status"], "body": r["body"]})
        except Exception:
            results.append({"path": path, "status": None, "body": ""})
    out["exposed"], out["anomaly"] = ex.probe_findings(host, results)
    out["probes"] = len(results)
    return out


def _crtsh(zone: str) -> list[dict]:
    url = "https://crt.sh/?" + urllib.parse.urlencode({"q": f"%.{zone}", "output": "json", "exclude": "expired"})
    req = urllib.request.Request(url, headers={"User-Agent": ex.PROBE_UA})
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.load(r)


# ── The job ───────────────────────────────────────────────────────────────────

def run(force_full: bool = False) -> dict:
    if not _lock.acquire(blocking=False):
        return {"running": True}
    _running["value"] = True
    db = SessionLocal()
    try:
        return _run(db, force_full)
    except Exception as e:
        print(f"[exposure] failed: {e}")
        return {"error": str(e)[:300]}
    finally:
        _running["value"] = False
        db.close()
        _lock.release()


def _run(db: Session, force_full: bool) -> dict:
    now = sa.now_utc()
    cfg = load_config(db)
    creds = get_cf_creds(db)
    state = _get(db, STATE_KEY, {})
    full_at = state.get("full_at")
    full = force_full or not full_at or now - datetime.fromisoformat(full_at) >= FULL_EVERY

    def record(key: str, label: str, anomaly: dict | None) -> None:
        if anomaly and cfg.enabled:
            _record(db, cfg, key, label, anomaly, now)

    zones_out: list[dict] = []
    if creds:
        zones = cf.list_zones(creds["account_id"], creds["api_token"])
        snap = _get(db, DNS_KEY, {})
        log = _get(db, DNS_LOG_KEY, [])
        prev_zone = {z["zone"]: z for z in state.get("zones") or []}
        ct_seen = _get(db, CT_KEY, {}) if full else {}
        for z in zones:
            entry: dict = {"zone": z["name"], "plan": z.get("plan")}
            try:
                records = ex.compact_records(_dns_records(creds["api_token"], z["id"]))
                entry["records"] = len(records)
                if z["id"] in snap:
                    changes = ex.diff_dns(snap[z["id"]], records)
                    if changes:
                        log.insert(0, {"at": now.isoformat(), "zone": z["name"], "changes": changes[:50]})
                        record(z["name"], z["name"], ex.dns_anomaly(z["name"], changes))
                snap[z["id"]] = records
                entry["email"] = ex.email_checks(z["name"], records)
                names = {r["name"] for r in records}
            except Exception as e:
                entry["dns_error"] = str(e)[:300]
                entry["email"] = prev_zone.get(z["name"], {}).get("email")
                names = set()
            if full:
                try:
                    seen = set(ct_seen.get(z["name"]) or [])
                    fresh, anomaly = ex.new_certs(_crtsh(z["name"]), seen, names, z["name"])
                    entry["ct_new"] = [c for c in fresh if seen][:20]   # first run is the baseline
                    ct_seen[z["name"]] = sorted(seen | {c["id"] for c in fresh})[-ex.CT_KEEP:]
                    if names:   # without DNS every name looks unknown: don't alert
                        record(z["name"], z["name"], anomaly)
                except Exception as e:
                    entry["ct_error"] = f"crt.sh: {str(e)[:200]}"
                    entry["ct_new"] = prev_zone.get(z["name"], {}).get("ct_new") or []
            else:
                entry["ct_new"] = prev_zone.get(z["name"], {}).get("ct_new") or []
                entry["ct_error"] = prev_zone.get(z["name"], {}).get("ct_error")
            zones_out.append(entry)
        _set(db, DNS_KEY, snap)
        _set(db, DNS_LOG_KEY, log[:100])
        if full:
            _set(db, CT_KEY, ct_seen)

        # Posture regressions (zones with watched URLs)
        last = _get(db, POSTURE_KEY, {})
        try:
            for zp in posture.get_posture(creds["account_id"], creds["api_token"], _watched(db), cfg.countries, refresh=True):
                regs = ex.posture_regressions(last.get(zp["zone"]) or {}, zp["checks"])
                record(zp["zone"], zp["zone"], ex.posture_anomaly(zp["zone"], regs))
                last[zp["zone"]] = {c["id"]: c["status"] for c in zp["checks"]}
                if regs:
                    state.setdefault("posture_regressions", []).insert(0, {"at": now.isoformat(), "zone": zp["zone"], "checks": regs})
            _set(db, POSTURE_KEY, last)
        except Exception as e:
            print(f"[exposure] posture failed: {e}")
    else:
        state["error"] = "Cloudflare no está configurado: solo se revisan certificados, sitios e integradores"

    state["zones"] = zones_out
    state["posture_regressions"] = (state.get("posture_regressions") or [])[:20]

    if full:
        ua = probe_ua(db)
        hosts = _hosts(db)
        with ThreadPoolExecutor(max_workers=4) as pool:
            sites = list(pool.map(lambda h: _site(h, hosts[h], ua), sorted(hosts)))
        for s in sites:
            record(s["host"], s["host"], s.pop("anomaly", None))
            record(s["host"], s["host"], s["cert"].pop("anomaly", None))
        state["sites"] = sites
        state["integrators"] = _integrator_spikes(db, now, record)
        state["full_at"] = now.isoformat()
    state["checked_at"] = now.isoformat()
    if creds:
        state.pop("error", None)
    _set(db, STATE_KEY, state)
    return state


def _integrator_spikes(db: Session, now: datetime, record) -> list[dict]:
    since = now.date() - timedelta(days=16)
    rows = db.query(IntegratorTrafficDay).filter(IntegratorTrafficDay.day >= since, IntegratorTrafficDay.complete.is_(True),
                                                 IntegratorTrafficDay.error.is_(None)).all()
    pairs: dict[tuple[int, int], dict] = {}
    for r in rows:
        try:
            pairs.setdefault((r.integrator_id, r.client_id), {})[r.day] = json.loads(r.data or "{}")
        except Exception:
            continue
    names = {i.id: i.name for i in db.query(Integrator).all()}
    clients = {c.id: c.name for c in db.query(Client).all()}
    out = []
    for (iid, cid), days in pairs.items():
        spike = ex.integrator_spikes(days, now.date())
        if not spike:
            continue
        key = f"{names.get(iid, iid)} → {clients.get(cid, cid)}"
        out.append({"integrator": names.get(iid, str(iid)), "client": clients.get(cid, str(cid)), **spike})
        record(key, key, ex._anomaly("integrator_spike", "medium", f"Tráfico inusual de {key}", "; ".join(spike["reasons"])
                                     + ". Si el integrador no lo explica, puede tener una credencial filtrada.", **spike))
    return out


def exposure_job() -> None:
    run()


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("")
def overview(db: Session = Depends(get_db)):
    state = _get(db, STATE_KEY, {})
    return {**state, "running": _running["value"], "dns_log": _get(db, DNS_LOG_KEY, [])[:30],
            "configured": bool(get_cf_creds(db))}


@router.post("/check", status_code=202)
def check_now():
    if _running["value"]:
        raise HTTPException(409, "Ya hay una revisión en curso")
    threading.Thread(target=run, kwargs={"force_full": True}, daemon=True).start()
    return {"running": True}
