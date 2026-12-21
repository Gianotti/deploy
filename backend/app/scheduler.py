"""
APScheduler setup.
Los jobs de notificación se reconstruyen cada vez que la config cambia.
"""

from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

scheduler = BackgroundScheduler(timezone="UTC")


# ── Global deploy-status notifications ────────────────────────────────────────

def _notify_job():
    from app.db.base import SessionLocal
    from app.models.notification_config import NotificationConfig
    from app.services.google_chat import collect_client_statuses, build_status_message, send_to_webhook

    db = SessionLocal()
    try:
        cfg = db.query(NotificationConfig).first()
        if not cfg or not cfg.is_active or not cfg.webhook_url:
            return
        statuses = collect_client_statuses(db)
        msg = build_status_message(statuses)
        send_to_webhook(cfg.webhook_url, msg)
    finally:
        db.close()


def rebuild_notification_jobs(time_1: str | None, time_2: str | None, time_3: str | None):
    """Elimina jobs anteriores y recrea los 3 slots de horario globales."""
    for job_id in ("notify_1", "notify_2", "notify_3"):
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)

    for job_id, t in [("notify_1", time_1), ("notify_2", time_2), ("notify_3", time_3)]:
        if t:
            hour, minute = map(int, t.split(":"))
            scheduler.add_job(
                _notify_job,
                CronTrigger(hour=hour, minute=minute, timezone="UTC"),
                id=job_id,
                replace_existing=True,
                max_instances=1,
            )


# ── Weekly CMO digest ─────────────────────────────────────────────────────────

def rebuild_digest_job(cfg) -> None:
    """(Re)creates the `executive_digest` job from a DigestConfig (or removes it)."""
    from app.api.endpoints.executive import digest_job

    if scheduler.get_job("executive_digest"):
        scheduler.remove_job("executive_digest")
    if not cfg or not cfg.enabled or not cfg.webhook_url:
        return
    hour, minute = map(int, cfg.time.split(":"))
    scheduler.add_job(
        digest_job,
        CronTrigger(day_of_week=cfg.weekday, hour=hour, minute=minute, timezone="UTC"),
        id="executive_digest",
        replace_existing=True,
        max_instances=1,
    )


def rebuild_security_digest_job(cfg) -> None:
    """(Re)creates the weekly `security_digest` job from a SecurityConfig (or removes it)."""
    from app.api.endpoints.security import digest_job

    if scheduler.get_job("security_digest"):
        scheduler.remove_job("security_digest")
    if not cfg or not cfg.digest_enabled or not cfg.webhook_url:
        return
    hour, minute = map(int, cfg.digest_time.split(":"))
    scheduler.add_job(
        digest_job,
        CronTrigger(day_of_week=cfg.digest_weekday, hour=hour, minute=minute, timezone="UTC"),
        id="security_digest",
        replace_existing=True,
        max_instances=1,
    )


# ── Integrator monthly report e-mail ─────────────────────────────────────────

def rebuild_integrator_report_job(cfg) -> None:
    """(Re)creates the `integrator_report` job (days of the month, e.g. 10,20,last) or removes it."""
    from app.api.endpoints.integrator_reports import scheduled_job
    from app.services.integrator_monthly import cron_days

    if scheduler.get_job("integrator_report"):
        scheduler.remove_job("integrator_report")
    if not cfg or not cfg.enabled or not cfg.days:
        return
    hour, minute = map(int, cfg.time.split(":"))
    scheduler.add_job(
        scheduled_job,
        CronTrigger(day=cron_days(cfg.days), hour=hour, minute=minute, timezone="UTC"),
        id="integrator_report",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,   # a restart around the send time still sends
    )


# ── Team notifications ─────────────────────────────────────────────────────────

def _team_notify_job(team_id: int, slot_id: int):
    """Envía el mensaje del slot al equipo si hoy es día de deploy."""
    from app.db.base import SessionLocal
    from app.models.team import Team, TeamNotificationSlot
    from app.services.team_notify import send_slot

    db = SessionLocal()
    try:
        team = db.get(Team, team_id)
        if not team:
            return

        # Solo enviar en días de deploy del equipo (0=Lun … 6=Dom, UTC)
        if team.deploy_days and datetime.utcnow().weekday() not in team.deploy_days:
            return

        slot = db.get(TeamNotificationSlot, slot_id)
        if not slot or slot.team_id != team_id:
            return
        if not slot.message_ok and not slot.message_blocked:
            return

        errors = send_slot(team, slot)
        for err in errors:
            print(f"[Team {team.name}] {err}")
    finally:
        db.close()


def rebuild_team_jobs(team_id: int, slots, channels, deploy_days):
    """Elimina y recrea los jobs del scheduler para un equipo."""
    # Remove all existing jobs for this team
    for job in scheduler.get_jobs():
        if job.id.startswith(f"team_{team_id}_slot_"):
            scheduler.remove_job(job.id)

    if not channels:
        return

    for slot in slots:
        if not slot.time:
            continue
        hour, minute = map(int, slot.time.split(":"))
        scheduler.add_job(
            _team_notify_job,
            CronTrigger(hour=hour, minute=minute, timezone="UTC"),
            id=f"team_{team_id}_slot_{slot.id}",
            args=[team_id, slot.id],
            replace_existing=True,
            max_instances=1,
        )


def remove_team_jobs(team_id: int):
    for job in scheduler.get_jobs():
        if job.id.startswith(f"team_{team_id}_slot_"):
            scheduler.remove_job(job.id)


def rebuild_all_team_jobs():
    """Restaura todos los jobs de equipos desde la DB (llamado al startup)."""
    from app.db.base import SessionLocal
    from app.models.team import Team

    db = SessionLocal()
    try:
        teams = db.query(Team).all()
        for team in teams:
            rebuild_team_jobs(team.id, team.slots, team.channels, team.deploy_days)
    finally:
        db.close()
