"""Outgoing e-mail through Postmark's API (settings POSTMARK_*). Used by the integrator monthly report."""
import requests

from app.core.config import settings

POSTMARK_URL = "https://api.postmarkapp.com/email"


def configured() -> bool:
    return bool(settings.POSTMARK_SERVER_TOKEN and settings.MAIL_FROM)


def send_mail(to: list[str], subject: str, text: str, html: str | None = None) -> None:
    if not configured():
        raise RuntimeError("El envío de correo no está configurado (POSTMARK_SERVER_TOKEN / MAIL_FROM)")
    body = {"From": settings.MAIL_FROM, "To": ", ".join(to), "Subject": subject, "TextBody": text,
            "MessageStream": settings.POSTMARK_MESSAGE_STREAM, "Tag": "integradores-mensual"}
    if html:
        body["HtmlBody"] = html
    r = requests.post(POSTMARK_URL, json=body, timeout=20, headers={
        "Accept": "application/json", "X-Postmark-Server-Token": settings.POSTMARK_SERVER_TOKEN})
    if r.status_code != 200:
        # Postmark answers {"ErrorCode": n, "Message": "..."} (e.g. unverified sender signature).
        try:
            msg = r.json().get("Message") or r.text
        except ValueError:
            msg = r.text
        raise RuntimeError(f"Postmark {r.status_code}: {msg[:200]}")
