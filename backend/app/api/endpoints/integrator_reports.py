"""Month-to-date integrator statistics ("Enviar estadísticas del monitoreo").

Cloudflare keeps only a few days of per-request analytics, so integrator traffic is stored per
client × integrator × UTC day in integrator_traffic_days. Each (client, integrator) pair is
fetched on its own (only that integrator's IPs/UAs/paths), so every query stays small.

Report requests never wait for Cloudflare: they answer with what is stored and start a
background sync of the missing days (`syncing` / `pending_days` in the response; the UI polls
until it is done). The scheduler job `integrator_days` (hourly) keeps the month filled. The math
lives in the pure services/integrator_monthly.py; this module does the I/O and the e-mail.

- GET  /integrators/{id}/monthly       one integrator, summed over all its clients (auth)
- POST /integrators/{id}/monthly/send  same, e-mailed to INTEGRATOR_REPORT_TO (auth)
- /public/integrators/monthly[/send]?client_id=&integrator_id=  one integrator on one client (landing)
- GET/POST /integrators/report-schedule, POST /integrators/report-schedule/run  scheduled sending (admin):
  on the chosen days of the month (e.g. 10, 20 and the last day) each selected integrator's
  month-to-date report is e-mailed; config in IntegrationConfig "integrator_report_schedule".
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.api.endpoints.integrators import monitored_hosts
from app.core.config import settings
from app.db.base import get_db
from app.models.client import Client
from app.models.integration_config import IntegrationConfig
from app.models.integrator import Integrator, IntegratorTrafficDay
from app.services import cloudflare_service, mailer
from app.services import integrator_monthly as monthly
from app.services import integrators as svc
from app.services.google_sso import split_list

router = APIRouter(prefix="/integrators", tags=["integrators"])

FETCH_WORKERS = 3                 # days asked to Cloudflare in parallel, per (client, integrator)
SEND_COOLDOWN_PUBLIC = 600        # s between e-mails of the same report from the public landing
SEND_COOLDOWN_AUTH = 60
_locks: dict[tuple[int, int], threading.Lock] = {}
_locks_guard = threading.Lock()
_last_sent: dict[tuple, float] = {}
# Background syncs started by report requests (at most 2 pairs at a time against Cloudflare).
_bg = ThreadPoolExecutor(max_workers=2, thread_name_prefix="integrator-days")
_inflight: set[tuple[int, int]] = set()


def _lock(key: tuple[int, int]) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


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


def _sig(it: dict) -> str:
    return monthly.signature({ip: it["id"] for ip in it["ips"]}, [(p, it["id"]) for p in it["user_agents"]],
                             {it["id"]: it["consumes"]} if it["consumes"] else {})


def _stored(db: Session, client_id: int, integrator_id: int, days: list[date]) -> dict[date, IntegratorTrafficDay]:
    return {r.day: r for r in db.query(IntegratorTrafficDay).filter(
        IntegratorTrafficDay.client_id == client_id, IntegratorTrafficDay.integrator_id == integrator_id,
        IntegratorTrafficDay.day.in_(days))}


def _todo(db: Session, c: Client, it: dict, days: list[date], now: datetime) -> list[date]:
    """Days of the (client, integrator) pair still to ask Cloudflare ([] when it can't be measured)."""
    if not monitored_hosts(c) or not (it["ips"] or it["user_agents"]):
        return []
    stored = _stored(db, c.id, it["id"], days)
    return monthly.days_to_fetch(days, {d: {"complete": r.complete, "error": r.error, "sig": r.sig,
                                            "updated_at": _aware(r.updated_at)} for d, r in stored.items()},
                                 _sig(it), now)


def sync_pair(db: Session, creds: dict, c: Client, it: dict, active: list[dict], days: list[date],
              now: datetime) -> None:
    """Stores the missing / outdated days of integrator `it` on client `c`. Cloudflare is asked
    only for `it`'s IPs/UAs/paths; attribution still uses every active integrator of the client
    (a registered IP wins over a User-Agent match)."""
    hosts = monitored_hosts(c)
    if not hosts or not (it["ips"] or it["user_agents"]):
        return
    mine = [i for i in active if c.id in i["client_ids"] and i["id"] != it["id"]] + [it]
    owner = {ip: i["id"] for i in mine for ip in i["ips"]}
    ua_owner = [(p, i["id"]) for i in mine for p in i["user_agents"]]
    path_owner = {i["id"]: i["consumes"] for i in mine if i["consumes"]}
    sig = _sig(it)
    with _lock((c.id, it["id"])):
        todo = _todo(db, c, it, days, now)
        if not todo:
            return
        stored = _stored(db, c.id, it["id"], todo)

        def fetch(d: date):
            start, end = _day_bounds(d)
            end = min(end, now)
            rows, truncated, refused, failed = [], False, [], False
            for h in hosts:
                try:
                    raw = cloudflare_service.get_integrator_range(
                        creds["account_id"], creds["api_token"], h, sorted(it["ips"]), start, end,
                        user_agents=sorted(it["user_agents"]), paths=it["consumes"] or None)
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
                if row and not row.error:
                    # Measured before (other setup or before the day ended) but no longer available: keep it.
                    row.complete, row.sig, row.updated_at = complete or row.complete, sig, now
                    continue
                data, error = {}, "; ".join(refused)
            else:
                summary = svc.summarize_zone({"paths": rows, "series": []}, owner, "datetime", [], ua_owner, path_owner)
                entry = summary.get(it["id"])
                data, error = (monthly.compact_day(entry) if entry else {}), None
            if not row:
                row = IntegratorTrafficDay(day=d, client_id=c.id, integrator_id=it["id"])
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


def _active(db: Session) -> list[dict]:
    return _as_dicts(db.query(Integrator).filter(Integrator.active.is_(True)).order_by(Integrator.name).all())


def _sync_in_background(client_id: int, integrator_id: int, days: list[date]) -> None:
    from app.db.base import SessionLocal

    db = SessionLocal()
    try:
        creds, c = _creds(db), db.get(Client, client_id)
        active = _active(db)
        it = next((i for i in active if i["id"] == integrator_id), None)
        if creds and c and it:
            sync_pair(db, creds, c, it, active, days, datetime.now(timezone.utc).replace(microsecond=0))
    except Exception as e:  # noqa: BLE001
        db.rollback()
        print(f"[integrator days] client {client_id} integrator {integrator_id}: {e}")
    finally:
        db.close()
        with _locks_guard:
            _inflight.discard((client_id, integrator_id))


def _start_sync(key: tuple[int, int], days: list[date]) -> None:
    with _locks_guard:
        if key in _inflight:
            return
        _inflight.add(key)
    _bg.submit(_sync_in_background, key[0], key[1], days)


def sync_job() -> None:
    """Scheduler: keeps every linked (client, integrator) pair's current month (and the last days
    of the previous one, so it ends complete) stored."""
    from app.db.base import SessionLocal

    db = SessionLocal()
    try:
        creds = _creds(db)
        if not creds:
            return
        now = datetime.now(timezone.utc).replace(microsecond=0)
        today = now.date()
        days = sorted(set(monthly.month_days(today.replace(day=1), today)) | {today - timedelta(days=k) for k in (1, 2)})
        active = _active(db)
        ids = {cid for i in active for cid in i["client_ids"]}
        for c in db.query(Client).filter(Client.id.in_(ids)).order_by(Client.name).all() if ids else []:
            for it in active:
                if c.id not in it["client_ids"]:
                    continue
                try:
                    sync_pair(db, creds, c, it, active, days, now)
                except Exception as e:  # noqa: BLE001
                    db.rollback()
                    print(f"[integrator days] {c.name} / {it['name']}: {e}")
    finally:
        db.close()


def build_monthly(db: Session, integrator_id: int, *, client_id: int | None = None,
                  month: str | None = None) -> dict:
    """Report for one integrator over all its clients, or only on `client_id`. Answers right away
    with what is stored; missing days are fetched in the background (`syncing`)."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        first = monthly.parse_month(month, now.date())
    except ValueError as e:
        raise HTTPException(400, str(e))
    model = db.get(Integrator, integrator_id)
    if not model:
        raise HTTPException(404, "Integrador no encontrado")
    it = _as_dicts([model])[0]
    clients = list(model.clients)
    title = it["name"]
    if client_id is not None:
        clients = [c for c in clients if c.id == client_id]
        if not clients:
            raise HTTPException(404, "El integrador no está vinculado a ese cliente")
        title = f"{it['name']} · {clients[0].name}"
    days = monthly.month_days(first, now.date())
    creds = _creds(db)
    pending = 0
    if creds and model.active:
        for c in clients:
            todo = _todo(db, c, it, days, now)
            pending += len(todo)
            if todo:
                _start_sync((c.id, it["id"]), days)
    ids = [c.id for c in clients]
    rows = db.query(IntegratorTrafficDay).filter(
        IntegratorTrafficDay.integrator_id == it["id"], IntegratorTrafficDay.client_id.in_(ids),
        IntegratorTrafficDay.day >= days[0], IntegratorTrafficDay.day <= days[-1]).all() if ids else []
    stored = [{"day": r.day, "client_id": r.client_id, "error": r.error,
               "data": {str(it["id"]): json.loads(r.data or "{}")}} for r in rows]
    report = monthly.build_report(stored, [{**it, "client_ids": ids}],
                                  [{"id": c.id, "name": c.name} for c in clients], first, now, "integrator")
    return {**report, "title": title, "configured": bool(creds),
            "syncing": pending > 0, "pending_days": pending,
            "truncated": any(r.truncated for r in rows),
            "mail": {"configured": mailer.configured(), "to": split_list(settings.INTEGRATOR_REPORT_TO)}}


def send_monthly(report: dict, key: tuple, cooldown: int) -> dict:
    to = report["mail"]["to"]
    if not report["mail"]["configured"] or not to:
        raise HTTPException(400, "El envío de correo no está configurado en el servidor (Postmark)")
    if report["syncing"]:
        raise HTTPException(409, "Todavía se están cargando días desde Cloudflare; probá en unos segundos")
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
    return build_monthly(db, integrator_id, month=month)


@router.post("/{integrator_id}/monthly/send")
def send_integrator_monthly(integrator_id: int, month: str | None = Query(None), db: Session = Depends(get_db),
                            _=Depends(get_current_user)):
    report = build_monthly(db, integrator_id, month=month)
    return send_monthly(report, ("integrator", integrator_id, report["month"]), SEND_COOLDOWN_AUTH)


# ── Scheduled sending (admin) ─────────────────────────────────────────────────

SCHEDULE_KEY = "integrator_report_schedule"
_run_lock = threading.Lock()


class ScheduleConfig(BaseModel):
    enabled: bool = False
    days: list[str] = ["10", "20", "last"]   # day of month, "last" = último día
    time: str = "21:00"                      # HH:MM UTC (18:00 Argentina)
    integrator_ids: list[int] = []           # empty = every active integrator linked to a client

    @field_validator("days", mode="before")
    @classmethod
    def _days(cls, v):
        return monthly.schedule_days(v)

    @field_validator("time")
    @classmethod
    def _time(cls, v: str) -> str:
        try:
            h, m = map(int, v.split(":"))
            ok = 0 <= h < 24 and 0 <= m < 60
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("time debe tener formato HH:MM")
        return f"{h:02d}:{m:02d}"


def _config_row(db: Session) -> IntegrationConfig | None:
    return db.query(IntegrationConfig).filter(IntegrationConfig.key == SCHEDULE_KEY).first()


def _load_raw(db: Session) -> dict:
    row = _config_row(db)
    try:
        return json.loads(row.value) if row else {}
    except Exception:  # noqa: BLE001 — corrupt row → defaults (disabled)
        return {}


def load_schedule(db: Session) -> ScheduleConfig:
    raw = _load_raw(db)
    try:
        return ScheduleConfig(**{k: v for k, v in raw.items() if k != "last_run"})
    except Exception:  # noqa: BLE001
        return ScheduleConfig()


def _store(db: Session, cfg: ScheduleConfig, last_run: dict | None) -> None:
    value = json.dumps({**cfg.model_dump(), "last_run": last_run})
    row = _config_row(db)
    if row:
        row.value = value
    else:
        db.add(IntegrationConfig(key=SCHEDULE_KEY, value=value))
    db.commit()


def _schedule_payload(db: Session) -> dict:
    cfg = load_schedule(db)
    job = None
    try:
        from app.scheduler import scheduler

        job = scheduler.get_job("integrator_report")
    except Exception:  # noqa: BLE001
        pass
    nxt = job.next_run_time if job else None
    return {**cfg.model_dump(), "last_run": _load_raw(db).get("last_run"),
            "next_run": nxt.isoformat() if nxt else None, "running": _run_lock.locked(),
            "mail": {"configured": mailer.configured(), "to": split_list(settings.INTEGRATOR_REPORT_TO)},
            "cloudflare": bool(_creds(db))}


def run_scheduled(manual: bool = False) -> None:
    """Brings each selected integrator's month up to date (waiting for Cloudflare, unlike the
    report endpoints) and e-mails its month-to-date report, one e-mail per integrator."""
    from app.db.base import SessionLocal

    if not _run_lock.acquire(blocking=False):
        return
    db = SessionLocal()
    started = datetime.now(timezone.utc).replace(microsecond=0)
    sent, errors = [], []
    try:
        cfg = load_schedule(db)
        if not manual and not cfg.enabled:
            return
        to = split_list(settings.INTEGRATOR_REPORT_TO)
        creds = _creds(db)
        if not mailer.configured() or not to:
            errors.append("El envío de correo no está configurado en el servidor (Postmark)")
        elif not creds:
            errors.append("Cloudflare no está configurado")
        else:
            now = started
            days = monthly.month_days(now.date().replace(day=1), now.date())
            active = _active(db)
            wanted = set(cfg.integrator_ids)
            targets = [i for i in active if i["client_ids"] and (not wanted or i["id"] in wanted)]
            clients = {c.id: c for c in db.query(Client).filter(
                Client.id.in_({cid for i in targets for cid in i["client_ids"]})).all()} if targets else {}
            for it in targets:
                try:
                    for cid in it["client_ids"]:
                        if cid in clients:
                            sync_pair(db, creds, clients[cid], it, active, days, now)
                    report = build_monthly(db, it["id"])
                    title = report["title"]
                    mailer.send_mail(to, monthly.report_subject(report, title), monthly.report_text(report, title),
                                     monthly.report_html(report, title))
                    sent.append(it["name"])
                except Exception as e:  # noqa: BLE001 — one integrator failing doesn't stop the rest
                    db.rollback()
                    detail = e.detail if isinstance(e, HTTPException) else str(e)
                    errors.append(f"{it['name']}: {str(detail)[:200]}")
            if not targets:
                errors.append("No hay integradores activos vinculados a clientes")
        _store(db, cfg, {"at": started.isoformat(), "manual": manual, "sent": sent, "errors": errors})
    except Exception as e:  # noqa: BLE001
        db.rollback()
        print(f"[integrator report] {e}")
    finally:
        db.close()
        _run_lock.release()


def scheduled_job() -> None:
    run_scheduled(manual=False)


@router.get("/report-schedule", dependencies=[Depends(require_admin)])
def get_report_schedule(db: Session = Depends(get_db)):
    return _schedule_payload(db)


@router.post("/report-schedule", dependencies=[Depends(require_admin)])
def save_report_schedule(payload: ScheduleConfig, db: Session = Depends(get_db)):
    from app.scheduler import rebuild_integrator_report_job

    if payload.enabled and not payload.days:
        raise HTTPException(400, "Elegí al menos un día del mes")
    _store(db, payload, _load_raw(db).get("last_run"))
    rebuild_integrator_report_job(payload)
    return _schedule_payload(db)


@router.post("/report-schedule/run", status_code=202, dependencies=[Depends(require_admin)])
def run_report_schedule_now(db: Session = Depends(get_db)):
    """Sends now in the background (it waits for Cloudflare, which can take minutes)."""
    if _run_lock.locked():
        raise HTTPException(409, "Ya hay un envío en curso")
    if not mailer.configured() or not split_list(settings.INTEGRATOR_REPORT_TO):
        raise HTTPException(400, "El envío de correo no está configurado en el servidor (Postmark)")
    threading.Thread(target=run_scheduled, kwargs={"manual": True}, daemon=True,
                     name="integrator-report-run").start()
    return {"started": True}
