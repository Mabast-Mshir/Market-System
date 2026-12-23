"""SMTP delivery. Certificate and host name verification are never switched off."""

import base64
import logging
import smtplib
import ssl
from email.message import EmailMessage

from supermarket.core.settings import Settings

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30


class MessageNotSupported(smtplib.SMTPException):
    """The server lacks something this one message needs (e.g. SMTPUTF8 for its address).
    smtplib raises SMTPNotSupportedError for that and also when the server lacks STARTTLS or
    a usable login, which concerns every message."""


def auth_forms(user: str, password: str) -> tuple[str, ...]:
    """The password as SMTP AUTH puts it on the wire (LOGIN and PLAIN, base64), which a
    server may echo in an error: scrubbed along with the password itself."""
    return tuple(
        base64.b64encode(raw.encode()).decode("ascii")
        for raw in (password, f"\0{user}\0{password}")
    )


def refuse_plaintext_login(settings: Settings) -> None:
    """Credentials never travel in clear: a login needs STARTTLS."""
    if settings.smtp_user and not settings.smtp_starttls:
        raise RuntimeError("smtp_login_requires_tls")


def send(settings: Settings, message: EmailMessage) -> None:
    assert settings.smtp_host
    refuse_plaintext_login(settings)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=TIMEOUT_SECONDS) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        else:
            log.warning("SMTP STARTTLS is off: mail travels unencrypted")
        if settings.smtp_user and settings.smtp_password:
            smtp.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        try:
            smtp.send_message(message)
        except smtplib.SMTPNotSupportedError as exc:
            raise MessageNotSupported(str(exc)) from exc
