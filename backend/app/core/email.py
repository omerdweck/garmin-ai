"""
Minimal SMTP email sending. Uses Python's built-in smtplib/email
modules rather than a third-party library - for "send one plain-text
email" there's nothing a library would meaningfully simplify, and it's
one less dependency handling real mail credentials.
"""

import smtplib
from email.message import EmailMessage
from email.utils import formataddr

from app.core.config import settings


SENDER_NAME = "Garmin Assistant"
# Without one, a mail server that stops answering holds a worker for good.
SMTP_TIMEOUT_SECONDS = 30


def sender_address() -> str:
    """The address our mail comes from - also shown on the website, so people know what to look for."""
    # Gmail sends only as the signed-in account, so an empty "from" means that account.
    return settings.smtp_from_email or settings.smtp_username


class EmailNotConfiguredError(RuntimeError):
    """Raised when email is sent from a deployment that has no SMTP credentials."""


def send_email(to: str, subject: str, body: str) -> None:
    if not settings.is_email_configured:
        # Explicit failure rather than a confusing SMTP error about a None
        # username. Bot-only deployments intentionally have no mail
        # credentials, so this is a reachable state, not a bug.
        raise EmailNotConfiguredError("SMTP credentials are not configured")

    message = EmailMessage()
    message["Subject"] = subject
    # A name next to the address: "Garmin Assistant <...>" in the inbox
    # rather than a bare address that looks like anyone's.
    message["From"] = formataddr((SENDER_NAME, sender_address()))
    message["To"] = to
    message.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
        server.starttls()  # upgrade to an encrypted connection before sending the login credentials
        server.login(settings.smtp_username, settings.smtp_app_password)
        server.send_message(message)


def send_verification_email(to: str, token: str) -> None:
    verify_link = f"{settings.app_base_url}/auth/verify?token={token}"
    body = (
        "Welcome to Garmin AI!\n\n"
        "Please verify your email by opening this link:\n"
        f"{verify_link}\n\n"
        "This link expires in 24 hours."
    )
    send_email(to=to, subject="Verify your Garmin AI account", body=body)
