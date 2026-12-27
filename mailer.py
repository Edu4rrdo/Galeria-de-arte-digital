"""Envío de correos transaccionales (códigos de verificación) por SMTP o Resend API."""

import html
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

import requests

logger = logging.getLogger(__name__)
RESEND_API_URL = "https://api.resend.com/emails"
REQUEST_TIMEOUT = 15


class MailerError(Exception):
    """Error controlado al enviar correo electrónico."""


def _clean(value: str) -> str:
    stripped = (value or "").strip()
    if not stripped or stripped.upper().startswith("CHANGE_ME_"):
        return ""
    return stripped


def _get_smtp_config() -> dict:
    return {
        "host": _clean(os.environ.get("SMTP_HOST", "")),
        "port": int(os.environ.get("SMTP_PORT", "587") or 587),
        "user": _clean(os.environ.get("SMTP_USER", "")),
        "password": _clean(os.environ.get("SMTP_PASSWORD", "")),
        "from_email": _clean(os.environ.get("SMTP_FROM", "")) or _clean(os.environ.get("SMTP_USER", "")),
        "use_ssl": os.environ.get("SMTP_USE_SSL", "false").strip().lower() in ("1", "true", "yes", "si", "sí"),
    }


def _get_resend_config() -> dict:
    return {
        "api_key": _clean(os.environ.get("RESEND_API_KEY", "")),
        "from_email": _clean(os.environ.get("RESEND_FROM", "")) or _clean(os.environ.get("SMTP_FROM", "")),
    }


def is_email_configured() -> bool:
    resend = _get_resend_config()
    if resend["api_key"] and resend["from_email"]:
        return True
    smtp = _get_smtp_config()
    return bool(smtp["host"] and smtp["user"] and smtp["password"] and smtp["from_email"])


def _build_verification_content(
    full_name: str,
    code: str,
    gallery_name: str,
    expires_minutes: int,
) -> tuple[str, str, str]:
    safe_gallery = html.escape(gallery_name)
    safe_name = html.escape(full_name)
    safe_code = html.escape(code)
    subject = f"{code} es tu código de verificación — {gallery_name}"

    text_body = (
        f"Hola {full_name},\n\n"
        f"Gracias por registrarte en {gallery_name}.\n"
        f"Tu código de verificación de correo es:\n\n"
        f"    {code}\n\n"
        f"Este código expira en {expires_minutes} minutos.\n"
        f"Si no solicitaste crear una cuenta, puedes ignorar este mensaje.\n"
    )

    html_body = f"""<!doctype html>
<html lang="es">
<body style="margin:0;padding:24px;background:#0d0c0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#f4efe6;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background:#161412;border:1px solid rgba(201,166,107,0.35);border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:28px 32px;text-align:center;border-bottom:1px solid rgba(244,239,230,0.08);">
        <div style="font-size:11px;letter-spacing:0.22em;text-transform:uppercase;color:#c9a66b;margin-bottom:6px;">Verificación de cuenta</div>
        <div style="font-family:Georgia,'Times New Roman',serif;font-size:26px;color:#f4efe6;">{safe_gallery}</div>
      </td>
    </tr>
    <tr>
      <td style="padding:28px 32px;">
        <p style="margin:0 0 14px;font-size:15px;color:#f4efe6;">Hola <strong>{safe_name}</strong>,</p>
        <p style="margin:0 0 22px;font-size:14px;line-height:1.6;color:#a69d8e;">
          Usa el siguiente código de 6 dígitos para confirmar tu correo electrónico y activar tu cuenta de coleccionista:
        </p>
        <div style="margin:0 auto 22px;padding:18px 24px;background:#0d0c0b;border:1px solid #c9a66b;border-radius:10px;text-align:center;font-size:34px;font-weight:700;letter-spacing:0.28em;color:#dfc088;font-family:Consolas,monospace;">
          {safe_code}
        </div>
        <p style="margin:0 0 10px;font-size:13px;color:#a69d8e;text-align:center;">
          Este código expira en <strong style="color:#f4efe6;">{expires_minutes} minutos</strong>.
        </p>
        <p style="margin:18px 0 0;font-size:12px;color:#80786c;text-align:center;">
          Si tú no solicitaste esta cuenta, puedes ignorar este correo de forma segura.
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return subject, text_body, html_body


def _send_via_resend(to_email: str, subject: str, text_body: str, html_body: str, resend: dict) -> None:
    try:
        resp = requests.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {resend['api_key']}",
                "Content-Type": "application/json",
            },
            json={
                "from": resend["from_email"],
                "to": [to_email],
                "subject": subject,
                "text": text_body,
                "html": html_body,
            },
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        logger.warning("Fallo de conexión con Resend API: %s", exc.__class__.__name__)
        raise MailerError("No fue posible conectar con el servicio de correo.") from exc

    if resp.status_code not in (200, 201):
        logger.warning("Resend API rechazó envío con HTTP %s", resp.status_code)
        raise MailerError(f"El servicio de correo rechazó el envío ({resp.status_code}).")


def _send_via_smtp(to_email: str, subject: str, text_body: str, html_body: str, smtp: dict, gallery_name: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    from_addr = smtp["from_email"]
    msg["From"] = f"{gallery_name} <{from_addr}>" if "<" not in from_addr else from_addr
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    try:
        if smtp["use_ssl"] or smtp["port"] == 465:
            with smtplib.SMTP_SSL(smtp["host"], smtp["port"], timeout=REQUEST_TIMEOUT, context=context) as server:
                server.login(smtp["user"], smtp["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp["host"], smtp["port"], timeout=REQUEST_TIMEOUT) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(smtp["user"], smtp["password"])
                server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        logger.warning("Fallo al enviar correo por SMTP (%s:%s): %s", smtp["host"], smtp["port"], exc.__class__.__name__)
        raise MailerError("No fue posible enviar el correo de verificación por SMTP.") from exc


def send_verification_email(
    to_email: str,
    full_name: str,
    code: str,
    gallery_name: str = "Galán Galería Digital",
    expires_minutes: int = 15,
) -> None:
    if not is_email_configured():
        raise MailerError(
            "El envío de correos no está configurado todavía (falta SMTP o RESEND_API_KEY en .env)."
        )

    subject, text_body, html_body = _build_verification_content(
        full_name=full_name,
        code=code,
        gallery_name=gallery_name,
        expires_minutes=expires_minutes,
    )

    resend = _get_resend_config()
    if resend["api_key"] and resend["from_email"]:
        _send_via_resend(to_email, subject, text_body, html_body, resend)
        return

    smtp = _get_smtp_config()
    _send_via_smtp(to_email, subject, text_body, html_body, smtp, gallery_name)
