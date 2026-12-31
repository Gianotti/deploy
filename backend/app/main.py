from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.db.base import Base, engine
from app.scheduler import scheduler, rebuild_notification_jobs, rebuild_all_team_jobs
import app.models  # ensure all models are registered before create_all


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Crear tablas y levantar scheduler
    Base.metadata.create_all(bind=engine)
    if not scheduler.running:
        scheduler.start()

    # Restaurar jobs de notificación desde la DB
    from app.db.base import SessionLocal
    from app.models.notification_config import NotificationConfig
    db = SessionLocal()
    try:
        cfg = db.query(NotificationConfig).first()
        if cfg and cfg.is_active:
            rebuild_notification_jobs(cfg.time_1, cfg.time_2, cfg.time_3)
    finally:
        db.close()

    rebuild_all_team_jobs()

    # Refrescar en segundo plano los reportes GA4 de la vista CMO (/executive)
    from datetime import datetime as _dt
    from app.api.endpoints.executive import WARM_EVERY_MIN, warm_cache
    scheduler.add_job(warm_cache, "interval", minutes=WARM_EVERY_MIN, id="executive_warm",
                      next_run_time=_dt.utcnow(), replace_existing=True)

    # Tráfico diario de integradores (base del reporte mensual): cada hora, el primero a los 2 min
    from datetime import timedelta as _td
    from app.api.endpoints.integrator_reports import sync_job as integrator_sync_job
    scheduler.add_job(integrator_sync_job, "cron", minute=7, id="integrator_days", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=_dt.utcnow() + _td(minutes=2))

    # /security: anomalías de los endpoints vigilados cada 10 min (el primero al minuto)
    from app.api.endpoints.security import CHECK_EVERY_MIN, check_job as security_check_job
    scheduler.add_job(security_check_job, "interval", minutes=CHECK_EVERY_MIN, id="security_checks",
                      replace_existing=True, max_instances=1, coalesce=True,
                      next_run_time=_dt.utcnow() + _td(minutes=1))
    from app.api.endpoints.security import report_job as security_report_job
    scheduler.add_job(security_report_job, "interval", minutes=1, id="security_report", replace_existing=True,
                      max_instances=1, coalesce=True)
    from app.api.endpoints.security_exposure import exposure_job
    scheduler.add_job(exposure_job, "interval", minutes=60, id="exposure_checks", replace_existing=True,
                      max_instances=1, next_run_time=_dt.utcnow() + _td(minutes=3))
    from app.api.endpoints.security_firewall import sync_job as firewall_sync_job
    scheduler.add_job(firewall_sync_job, "interval", minutes=10, id="firewall_sync", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=_dt.utcnow() + _td(minutes=2))
    # /security → IPs: per-IP hourly verdicts on the watched hosts
    from app.api.endpoints.security_ips import sync_job as ip_sync_job
    scheduler.add_job(ip_sync_job, "interval", minutes=10, id="ip_sync", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=_dt.utcnow() + _td(minutes=4))
    # /security → Redirects: who still hits each old URL, per UTC hour
    from app.api.endpoints.security_redirects import sync_job as redirect_sync_job
    scheduler.add_job(redirect_sync_job, "interval", minutes=10, id="redirect_sync", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=_dt.utcnow() + _td(minutes=5))
    from app.api.endpoints.security import load_config as load_security_config
    from app.scheduler import rebuild_security_digest_job
    db5 = SessionLocal()
    try:
        rebuild_security_digest_job(load_security_config(db5))
    except Exception as e:
        print(f"[security] digest job not restored: {e}")
    finally:
        db5.close()

    # Envío programado del reporte mensual de integradores (IntegrationConfig "integrator_report_schedule")
    from app.api.endpoints.integrator_reports import load_schedule
    from app.scheduler import rebuild_integrator_report_job
    db4 = SessionLocal()
    try:
        rebuild_integrator_report_job(load_schedule(db4))
    except Exception as e:
        print(f"[integrator report] no se pudo programar: {e}")
    finally:
        db4.close()

    # Resumen semanal de negocio a Google Chat (config en IntegrationConfig "executive_digest")
    from app.api.endpoints.executive import load_digest_config
    from app.scheduler import rebuild_digest_job
    db3 = SessionLocal()
    try:
        rebuild_digest_job(load_digest_config(db3))
    except Exception as e:
        print(f"[executive digest] no se pudo programar: {e}")
    finally:
        db3.close()

    # Restaurar el pico de usuarios del día desde la DB
    from app.models.integration_config import IntegrationConfig
    from app.services import tracker
    import json
    db2 = SessionLocal()
    try:
        row = db2.query(IntegrationConfig).filter(IntegrationConfig.key == "ecosystem_peak_today").first()
        if row:
            data = json.loads(row.value)
            tracker.set_peak_state(data["date"], data["peak"])
    except Exception:
        pass
    finally:
        db2.close()

    yield

    scheduler.shutdown(wait=False)


app = FastAPI(
    title="Deploy Window Manager",
    description="Gestión de ventanas de deploy según calendario de promociones bancarias",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok"}
