"""Month-to-date integrator statistics ("Enviar estadísticas del monitoreo").

Cloudflare keeps only a few days of per-request analytics, so each client's integrator traffic is
stored per UTC day in integrator_traffic_days: the scheduler job `integrator_days` (hourly) and
every report request fill the missing days (and refresh today). The math lives in the pure
services/integrator_monthly.py; this module does the I/O and the e-mail.

- GET  /integrators/{id}/monthly       one integrator, summed over all its clients (auth)
- POST /integrators/{id}/monthly/send  same, e-mailed to INTEGRATOR_REPORT_TO (auth)
- /public/integrators/monthly[/send]?client_id=  one client, all its integrators (landing)
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.endpoints.integrators import monitored_hosts
from app.core.config import settings
from app.db.base import get_db
from app.models.client import Client
from app.models.integrator import Integrator, IntegratorTrafficDay
from app.services import cloudflare_service, mailer
from app.services import integrator_monthly as monthly
from app.services import integrators as svc
from app.services.google_sso import split_list

router = APIRouter(prefix="/integrators", tags=["integrators"])

FETCH_WORKERS = 4                 # days asked to Cloudflare in parallel, per client
SEND_COOLDOWN_PUBLIC = 600        # s between e-mails of the same report from the public landing
SEND_COOLDOWN_AUTH = 60
_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
_last_sent: dict[tuple, float] = {}


def _lock(client_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(client_id, threading.Lock())


def _as_dicts(integrators: list[Integrator]) -> list[dict]:
    return [{"id": i.id, "name": i.name,
             "ips": [x.ip for x in i.ips], "user_agents": [x.pattern for x in i.user_agents],
             "consumes": svc.split_consumes(i.consumes), "client_ids": [c.id for c in i.clients]}
            for i in integrators]


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def sync_client(db: Session, creds: dict, c: Client, its: list[dict], days: list[date], now: datetime) -> None:
    """Stores the missing / outdated days of `c` (every active integrator linked to it)."""
    mine = [i for i in its if c.id in i["client_ids"]]
    owner = {ip: i["id"] for i in mine for ip in i["ips"]}
    ua_owner = [(p, i["id"]) for i in mine for p in i["user_agents"]]
    path_owner = {i["id"]: i["consumes"] for i in mine if i["consumes"]}
    cf_paths = sorted({p for i in mine for p in i["consumes"]}) if mine and all(i["consumes"] for i in mine) else None
    hosts = monitored_hosts(c)
    if not hosts or not (owner or ua_owner):
        return
    sig = monthly.signature(owner, ua_owner, path_owner)
    with _lock(c.id):
        stored = {r.day: r for r in db.query(IntegratorTrafficDay)
                  .filter(IntegratorTrafficDay.client_id == c.id, IntegratorTrafficDay.day.in_(days))}
        todo = monthly.days_to_fetch(days, {d: {"complete": r.complete, "error": r.error, "sig": r.sig,
                                                "updated_at": _aware(r.updated_at)} for d, r in stored.items()}, sig, now)
        if not todo:
            return

        def fetch(d: date):
            start, end = _day_bounds(d)
            end = min(end, now)
            rows, truncated, refused, failed = [], False, [], False
            for h in hosts:
                try:
                    raw = cloudflare_service.get_integrator_range(
                        creds["account_id"], creds["api_token"], h, sorted(owner), start, end,
                        user_agents=sorted({p for p, _ in ua_owner}), paths=cf_paths)
                    if raw:
                        rows += raw["rows"]
                        truncated = truncated or raw["truncated"]
                except cloudflare_service.CloudflareQueryError as e:
                    refused.append(f"{h}: {str(e)[:300]}")
                except Exception:  # noqa: BLE001 — network / rate limit: try again next sync
                    failed = True
            return d, rows, truncated, refused, failed

        with ThreadPoolExecutor(max_workers=min(FETCH_WORKERS, len(todo))) as pool:
            results = list(pool.map(fetch, todo))

        for d, rows, truncated, refused, failed in results:
            if failed:
                continue
            row = stored.get(d)
            complete = _day_bounds(d)[1] <= now
            if refused and not rows:
                if row and not row.error and row.data != "{}":
                    # Measured before (other setup or before the day ended) but no longer available: keep it.
                    row.complete, row.sig, row.updated_at = complete or row.complete, sig, now
                    continue
                data, error = {}, "; ".join(refused)
            else:
                summary = svc.summarize_zone({"paths": rows, "series": []}, owner, "datetime", [], ua_owner, path_owner)
                data, error = {str(iid): monthly.compact_day(s) for iid, s in summary.items()}, None
            if not row:
                row = IntegratorTrafficDay(day=d, client_id=c.id)
                db.add(row)
            row.complete, row.truncated, row.error, row.sig = complete, truncated, error, sig
            row.data, row.updated_at = json.dumps(data), now
        try:
            db.commit()
        except IntegrityError:   # another worker stored the same day meanwhile
            db.rollback()


def _creds(db: Session) -> dict | None:
    from app.api.endpoints.cloudflare import get_cf_creds

    return get_cf_creds(db)


def sync_job() -> None:
    """Scheduler: keeps every linked client's current month (and the last days of the previous
    one, so it ends complete) stored."""
    from app.db.base import SessionLocal

    db = SessionLocal()
    try:
        creds = _creds(db)
        if not creds:
            return
        now = datetime.now(timezone.utc).replace(microsecond=0)
        today = now.date()
        days = sorted(set(monthly.month_days(today.replace(day=1), today)) | {today - timedelta(days=k) for k in (1, 2)})
        its = _as_dicts(db.query(Integrator).filter(Integrator.active.is_(True)).all())
        ids = {cid for i in its for cid in i["client_ids"]}
        for c in db.query(Client).filter(Client.id.in_(ids)).order_by(Client.name).all() if ids else []:
            try:
                sync_client(db, creds, c, its, days, now)
            except Exception as e:  # noqa: BLE001
                db.rollback()
                print(f"[integrator days] {c.name}: {e}")
    finally:
        db.close()


def build_monthly(db: Session, *, client_id: int | None = None, integrator_id: int | None = None,
                  month: str | None = None) -> dict:
    """Report for one client (all its active integrators) or one integrator (all its clients)."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        first = monthly.parse_month(month, now.date())
    except ValueError as e:
        raise HTTPException(400, str(e))
    active = _as_dicts(db.query(Integrator).filter(Integrator.active.is_(True)).order_by(Integrator.name).all())
    if client_id is not None:
        client = db.get(Client, client_id)
        if not client:
            raise HTTPException(404, "Cliente no encontrado")
        scope, title, clients = "client", client.name, [client]
        its = [{**i, "client_ids": [client.id]} for i in active if client.id in i["client_ids"]]
    else:
        it = db.get(Integrator, integrator_id)
        if not it:
            raise HTTPException(404, "Integrador no encontrado")
        scope, title, clients = "integrator", it.name, list(it.clients)
        its = _as_dicts([it])
    days = monthly.month_days(first, now.date())
    creds = _creds(db)
    if creds and its:
        # Stored data covers every active integrator of each client, so sync with all of them.
        for c in clients:
            sync_client(db, creds, c, active, days, now)
    ids = [c.id for c in clients]
    rows = db.query(IntegratorTrafficDay).filter(
        IntegratorTrafficDay.client_id.in_(ids), IntegratorTrafficDay.day >= days[0],
        IntegratorTrafficDay.day <= days[-1]).all() if ids else []
    stored = [{"day": r.day, "client_id": r.client_id, "error": r.error, "data": json.loads(r.data or "{}")} for r in rows]
    report = monthly.build_report(stored, its, [{"id": c.id, "name": c.name} for c in clients], first, now, scope)
    return {**report, "title": title, "configured": bool(creds),
            "truncated": any(r.truncated for r in rows),
            "mail": {"configured": mailer.configured(), "to": split_list(settings.INTEGRATOR_REPORT_TO)}}


def send_monthly(report: dict, key: tuple, cooldown: int) -> dict:
    to = report["mail"]["to"]
    if not report["mail"]["configured"] or not to:
        raise HTTPException(400, "El envío de correo no está configurado en el servidor (Postmark)")
    last = _last_sent.get(key)
    if last and time.time() - last < cooldown:
        wait = int(cooldown - (time.time() - last)) // 60 + 1
        raise HTTPException(429, f"Este reporte ya se envió hace poco; probá de nuevo en {wait} min")
    title = report["title"]
    try:
        mailer.send_mail(to, monthly.report_subject(report, title), monthly.report_text(report, title),
                         monthly.report_html(report, title))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"No se pudo enviar el correo: {str(e)[:200]}")
    _last_sent[key] = time.time()
    return {"sent": True, "to": to, "report": report}


@router.get("/{integrator_id}/monthly")
def integrator_monthly(integrator_id: int, month: str | None = Query(None), db: Session = Depends(get_db),
                       _=Depends(get_current_user)):
    return build_monthly(db, integrator_id=integrator_id, month=month)


@router.post("/{integrator_id}/monthly/send")
def send_integrator_monthly(integrator_id: int, month: str | None = Query(None), db: Session = Depends(get_db),
                            _=Depends(get_current_user)):
    report = build_monthly(db, integrator_id=integrator_id, month=month)
    return send_monthly(report, ("integrator", integrator_id, report["month"]), SEND_COOLDOWN_AUTH)
