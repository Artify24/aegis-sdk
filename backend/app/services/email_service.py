"""Outbound email sender abstraction (SMTP for prod, in-memory/console for dev & tests)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from email.message import EmailMessage
import logging
import os
import smtplib
from typing import Protocol

from app.config import settings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SentEmail:
    to: str
    subject: str
    text_body: str
    html_body: str = ""


class EmailSender(Protocol):
    async def send(self, *, to: str, subject: str, text_body: str, html_body: str = "") -> None: ...


class ConsoleEmailSender:
    """Dev/test sender that logs outbound emails and records them for test assertions."""

    def __init__(self) -> None:
        self.outbox: list[SentEmail] = []

    async def send(self, *, to: str, subject: str, text_body: str, html_body: str = "") -> None:
        self.outbox.append(SentEmail(to=to, subject=subject, text_body=text_body, html_body=html_body))
        logger.info("[Email:Console] To=%s Subject=%r", to, subject)


class SMTPEmailSender:
    """Production SMTP email sender executed on a background worker thread."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        username: str | None = None,
        password: str | None = None,
        from_addr: str = "no-reply@aegis.local",
        use_tls: bool = True,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.from_addr = from_addr
        self.use_tls = bool(use_tls)

    def _send_sync(self, *, to: str, subject: str, text_body: str, html_body: str) -> None:
        msg = EmailMessage()
        msg["From"] = self.from_addr
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(text_body)
        if html_body:
            msg.add_alternative(html_body, subtype="html")

        with smtplib.SMTP(self.host, self.port, timeout=15) as server:
            if self.use_tls:
                server.starttls()
            if self.username and self.password:
                server.login(self.username, self.password)
            server.send_message(msg)

    async def send(self, *, to: str, subject: str, text_body: str, html_body: str = "") -> None:
        await asyncio.to_thread(
            self._send_sync,
            to=to,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )


_console_sender = ConsoleEmailSender()


def get_email_sender() -> EmailSender:
    backend = str(
        os.environ.get("EMAIL_BACKEND") or getattr(settings, "EMAIL_BACKEND", "console")
    ).strip().lower()
    if backend == "smtp":
        host = os.environ.get("SMTP_HOST") or settings.SMTP_HOST
        if not host:
            raise RuntimeError("EMAIL_BACKEND='smtp' requires SMTP_HOST to be configured.")
        return SMTPEmailSender(
            host=host,
            port=int(os.environ.get("SMTP_PORT") or settings.SMTP_PORT),
            username=os.environ.get("SMTP_USER") or settings.SMTP_USER,
            password=os.environ.get("SMTP_PASSWORD") or settings.SMTP_PASSWORD,
            from_addr=os.environ.get("SMTP_FROM") or settings.SMTP_FROM,
            use_tls=bool(settings.SMTP_USE_TLS),
        )
    return _console_sender


def get_console_outbox() -> list[SentEmail]:
    return _console_sender.outbox
