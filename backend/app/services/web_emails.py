"""
The website's emails, as plain data. Built here, in the API process, and
sent by the worker (app.tasks.send_email_task), which holds the SMTP
connection and retries.

Plain text only: no HTML means no tracking pixel to worry about, nothing for
a mail client to render oddly, and a link that is visibly the address it
leads to.

Links open the page itself (settings.miniapp_url) with the token in the
query string. The page reads it, sends it to the API, and removes it from
the address bar at once; Referrer-Policy: no-referrer (Caddyfile) keeps it
from leaking to any other site in the meantime.
"""

from dataclasses import dataclass
from urllib.parse import quote

from app.core.config import settings


@dataclass
class Email:
    to: str
    subject: str
    body: str


def _link(param: str, token: str) -> str:
    return f"{settings.miniapp_url.rstrip('/')}/?{param}={quote(token)}"


def _home() -> str:
    return settings.miniapp_url.rstrip("/") + "/"


SIGNATURE = "\n\n— המאמן האישי שלך\n(אם לא ביקשת את זה, אפשר פשוט להתעלם מהמייל.)"


def verify_email(to: str, display_name: str, token: str) -> Email:
    return Email(
        to=to,
        subject="אימות כתובת המייל",
        body=(
            f"היי {display_name},\n\n"
            "כדי להשלים את בקשת ההצטרפות, פתח את הקישור הזה:\n"
            f"{_link('verify', token)}\n\n"
            f"הקישור תקף ל־{settings.web_verify_link_hours} שעות ועובד פעם אחת.\n"
            "אחרי האימות הבקשה עוברת לאישור, ונעדכן אותך במייל כשהיא תאושר."
            + SIGNATURE
        ),
    )


def link_verify_email(to: str, display_name: str, token: str) -> Email:
    """A Telegram member adding a website login: the address proves itself, then the login works."""
    return Email(
        to=to,
        subject="אימות המייל לכניסה לאתר",
        body=(
            f"היי {display_name},\n\n"
            "ביקשת להוסיף כניסה לאתר לחשבון הטלגרם שלך. כדי לסיים, פתח את הקישור:\n"
            f"{_link('verify', token)}\n\n"
            f"הקישור תקף ל־{settings.web_verify_link_hours} שעות ועובד פעם אחת. "
            "מיד אחריו אפשר להתחבר לאתר עם המייל והסיסמה שבחרת, ולראות שם את כל הנתונים ואת השיחה עם המאמן."
            + SIGNATURE
        ),
    )


def already_registered(to: str) -> Email:
    """
    Someone tried to sign up with an address we already know. Told only to
    the address itself - the page said the same "check your email" it says
    to everyone.
    """
    return Email(
        to=to,
        subject="ניסיון הרשמה עם הכתובת שלך",
        body=(
            "היי,\n\n"
            "מישהו ניסה עכשיו להירשם עם כתובת המייל הזו, אבל היא כבר קיימת אצלנו "
            "(כחשבון פעיל, או כבקשה שכבר נשלחה).\n\n"
            "אם זה היית אתה:\n"
            f"• להתחברות: {_home()}\n"
            "• שכחת סיסמה? בעמוד ההתחברות לחץ \"שכחתי סיסמה\"."
            + SIGNATURE
        ),
    )


def reset_password(to: str, token: str) -> Email:
    return Email(
        to=to,
        subject="איפוס סיסמה",
        body=(
            "היי,\n\n"
            "ביקשת לאפס את הסיסמה. לבחירת סיסמה חדשה, פתח את הקישור:\n"
            f"{_link('reset', token)}\n\n"
            f"הקישור תקף ל־{settings.web_reset_link_minutes} דקות ועובד פעם אחת. "
            "אחרי האיפוס תנותק מכל המכשירים, ותתחבר מחדש עם הסיסמה החדשה."
            + SIGNATURE
        ),
    )


def signup_approved(to: str, display_name: str) -> Email:
    return Email(
        to=to,
        subject="הבקשה שלך אושרה 🎉",
        body=(
            f"היי {display_name},\n\n"
            "הבקשה שלך להצטרף אושרה. אפשר להתחבר עכשיו עם המייל והסיסמה שבחרת:\n"
            f"{_home()}"
            + SIGNATURE
        ),
    )


def signup_rejected(to: str, display_name: str) -> Email:
    return Email(
        to=to,
        subject="עדכון לגבי בקשת ההצטרפות",
        body=f"היי {display_name},\n\nהבקשה שלך להצטרף לא אושרה הפעם." + SIGNATURE,
    )
