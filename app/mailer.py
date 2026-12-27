"""Email over any free SMTP account. Optional: without config, the app falls back to WhatsApp links."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from .config import settings


def send_email(to_addr: str, subject: str, body: str) -> tuple[bool, str]:
    if not settings.email_ready:
        return False, "smtp_not_configured"
    if not to_addr:
        return False, "no_recipient"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from))
    msg["To"] = to_addr
    msg.set_content(body)
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=12, context=ssl.create_default_context()) as s:
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_pass)
                s.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=12) as s:
                if settings.smtp_starttls:
                    s.starttls(context=ssl.create_default_context())
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_pass)
                s.send_message(msg)
        return True, "sent"
    except Exception as exc:  # never let a mail failure touch the booking
        return False, f"failed: {type(exc).__name__}"
