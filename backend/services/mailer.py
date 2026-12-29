"""Envío de correos transaccionales (verificación de cuenta y avisos de pedidos) por SMTP o Resend API."""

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


def _send_email(to_email: str, subject: str, text_body: str, html_body: str, gallery_name: str) -> None:
    if not is_email_configured():
        raise MailerError(
            "El envío de correos no está configurado todavía (falta SMTP o RESEND_API_KEY en .env)."
        )
    resend = _get_resend_config()
    if resend["api_key"] and resend["from_email"]:
        _send_via_resend(to_email, subject, text_body, html_body, resend)
        return
    smtp = _get_smtp_config()
    _send_via_smtp(to_email, subject, text_body, html_body, smtp, gallery_name)


def _fmt_mxn(value) -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return f"${amount:,.2f} MXN"


def _build_order_notification_content(
    order: dict,
    gallery_name: str,
    base_url: str = "",
    event: str = "created",
) -> tuple[str, str, str]:
    order_code = str(order.get("order_code") or "").strip()
    total_fmt = _fmt_mxn(order.get("total_mxn"))
    subtotal_fmt = _fmt_mxn(order.get("subtotal_mxn"))
    shipping_val = float(order.get("shipping_mxn") or 0)
    service_name = str(order.get("shipping_service_name") or "").strip()
    if shipping_val > 0:
        shipping_fmt = _fmt_mxn(shipping_val) + (f" ({service_name})" if service_name else "")
    else:
        shipping_fmt = "Por acordar"

    is_paid = event == "paid"
    eyebrow = "Pago aprobado en Mercado Pago" if is_paid else "Nuevo pedido recibido"
    headline = (
        f"Se confirmó el pago del pedido {order_code}"
        if is_paid
        else f"Tienes un nuevo pedido: {order_code}"
    )
    subject = (
        f"Pago confirmado {order_code} ({total_fmt}) — {gallery_name}"
        if is_paid
        else f"Nuevo pedido {order_code} ({total_fmt}) — {gallery_name}"
    )

    customer_name = str(order.get("customer_name") or "")
    customer_email = str(order.get("customer_email") or "")
    customer_phone = str(order.get("customer_phone") or "")
    shipping_address = str(order.get("shipping_address") or "")
    payment_method = str(order.get("payment_method") or "")
    payment_status = str(order.get("payment_status") or "pendiente")
    order_status = str(order.get("status") or "pendiente")
    notes = str(order.get("notes") or "").strip()

    tracking_number = str(order.get("tracking_number") or "").strip()
    label_url = str(order.get("label_url") or "").strip()
    label_status = str(order.get("label_status") or "").strip()
    label_error = str(order.get("label_error") or "").strip()
    has_active_label = bool(
        label_url and label_status != "cancelada" and label_url.lower().startswith(("http://", "https://"))
    )

    items = order.get("items") or []
    text_items = "\n".join(
        f"  - {it.get('title', 'Obra')} ({it.get('dimensions', '')}): {_fmt_mxn(it.get('price_mxn'))}"
        for it in items
    )
    text_lines = [
        eyebrow.upper(),
        headline,
        "",
        f"Folio: {order_code}",
        f"Estado del pedido: {order_status}",
        f"Método de pago: {payment_method} (estado: {payment_status})",
        "",
        "Obras:",
        text_items or "  (Sin detalle)",
        "",
        f"Subtotal: {subtotal_fmt}",
        f"Envío: {shipping_fmt}",
        f"Total: {total_fmt}",
        "",
        "Datos del cliente:",
        f"  Nombre: {customer_name}",
        f"  Correo: {customer_email}",
        f"  Teléfono/WhatsApp: {customer_phone}",
        f"  Dirección: {shipping_address}",
    ]
    if notes:
        text_lines.append(f"  Notas: {notes}")
    if has_active_label:
        text_lines.extend(["", f"Guía Envia.com: {tracking_number or 'Generada'}", f"Descargar PDF: {label_url}"])
    elif label_error:
        text_lines.extend(["", f"Aviso Envia.com: {label_error}"])
    if base_url:
        text_lines.extend(["", f"Ver en el Panel de Gestión: {base_url.rstrip('/')}/"])
    text_body = "\n".join(text_lines) + "\n"

    safe_gallery = html.escape(gallery_name)
    safe_eyebrow = html.escape(eyebrow)
    safe_headline = html.escape(headline)
    safe_code = html.escape(order_code)
    safe_order_status = html.escape(order_status)
    safe_payment_method = html.escape(payment_method)
    safe_payment_status = html.escape(payment_status)
    safe_name = html.escape(customer_name)
    safe_email = html.escape(customer_email)
    safe_phone = html.escape(customer_phone)
    safe_address = html.escape(shipping_address)
    safe_subtotal = html.escape(subtotal_fmt)
    safe_shipping = html.escape(shipping_fmt)
    safe_total = html.escape(total_fmt)

    html_items_rows = "".join(
        f"<tr>"
        f"<td style=\"padding:8px 0;border-bottom:1px solid rgba(244,239,230,0.08);font-size:14px;color:#f4efe6;\">"
        f"{html.escape(str(it.get('title', 'Obra')))} "
        f"<span style=\"color:#a69d8e;font-size:12px;\">({html.escape(str(it.get('dimensions', '')))})</span>"
        f"</td>"
        f"<td style=\"padding:8px 0;border-bottom:1px solid rgba(244,239,230,0.08);font-size:14px;color:#dfc088;text-align:right;white-space:nowrap;\">"
        f"{html.escape(_fmt_mxn(it.get('price_mxn')))}"
        f"</td>"
        f"</tr>"
        for it in items
    )

    notes_html = (
        f"<div style=\"margin-top:8px;font-size:13px;color:#dfc088;\"><strong>Notas:</strong> {html.escape(notes)}</div>"
        if notes
        else ""
    )

    label_html = ""
    if has_active_label:
        safe_track = html.escape(tracking_number or "Generada")
        safe_label_url = html.escape(label_url, quote=True)
        label_html = (
            f"<div style=\"margin-top:20px;padding:14px 16px;background:rgba(104,181,136,0.12);"
            f"border:1px solid rgba(104,181,136,0.35);border-radius:10px;\">"
            f"<div style=\"font-size:13px;color:#8ad6a7;margin-bottom:8px;\"><strong>Guía lista:</strong> {safe_track}</div>"
            f"<a href=\"{safe_label_url}\" style=\"display:inline-block;padding:9px 16px;border-radius:999px;"
            f"background:#c9a66b;color:#120f0b;font-size:13px;font-weight:600;text-decoration:none;\">Descargar guía PDF</a>"
            f"</div>"
        )
    elif label_error:
        label_html = (
            f"<div style=\"margin-top:20px;padding:12px 14px;background:rgba(217,107,107,0.14);"
            f"border:1px solid rgba(217,107,107,0.4);border-radius:10px;font-size:12.5px;color:#f4a3a3;\">"
            f"<strong>Aviso Envia.com:</strong> {html.escape(label_error)}"
            f"</div>"
        )

    panel_btn_html = ""
    if base_url and base_url.lower().startswith(("http://", "https://")):
        safe_base = html.escape(base_url.rstrip("/") + "/", quote=True)
        panel_btn_html = (
            f"<div style=\"margin-top:22px;text-align:center;\">"
            f"<a href=\"{safe_base}\" style=\"display:inline-block;padding:11px 22px;border-radius:999px;"
            f"border:1px solid #c9a66b;color:#dfc088;font-size:13px;font-weight:500;text-decoration:none;\">"
            f"Abrir Panel de Gestión"
            f"</a></div>"
        )

    badge_color = "#8ad6a7" if is_paid else "#c9a66b"
    html_body = f"""<!doctype html>
<html lang="es">
<body style="margin:0;padding:24px;background:#0d0c0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#f4efe6;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#161412;border:1px solid rgba(201,166,107,0.35);border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:24px 28px;border-bottom:1px solid rgba(244,239,230,0.08);">
        <div style="font-size:11px;letter-spacing:0.2em;text-transform:uppercase;color:{badge_color};margin-bottom:6px;">{safe_eyebrow}</div>
        <div style="font-family:Georgia,'Times New Roman',serif;font-size:25px;color:#f4efe6;margin-bottom:4px;">{safe_gallery}</div>
        <div style="font-size:14px;color:#a69d8e;">{safe_headline}</div>
      </td>
    </tr>
    <tr>
      <td style="padding:24px 28px;">
        <div style="font-size:13px;color:#a69d8e;margin-bottom:16px;">
          <strong style="color:#dfc088;">Folio:</strong> {safe_code} &nbsp;·&nbsp;
          <strong style="color:#f4efe6;">Estado:</strong> {safe_order_status}<br>
          <strong style="color:#f4efe6;">Pago:</strong> {safe_payment_method} ({safe_payment_status})
        </div>

        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:14px;">
          {html_items_rows}
          <tr>
            <td style="padding:8px 0 3px;font-size:13px;color:#a69d8e;">Subtotal</td>
            <td style="padding:8px 0 3px;font-size:13px;color:#f4efe6;text-align:right;">{safe_subtotal}</td>
          </tr>
          <tr>
            <td style="padding:3px 0;font-size:13px;color:#a69d8e;">Envío</td>
            <td style="padding:3px 0;font-size:13px;color:#f4efe6;text-align:right;">{safe_shipping}</td>
          </tr>
          <tr>
            <td style="padding:10px 0 0;border-top:1px solid rgba(201,166,107,0.35);font-size:16px;font-weight:600;color:#f4efe6;">Total MXN</td>
            <td style="padding:10px 0 0;border-top:1px solid rgba(201,166,107,0.35);font-size:16px;font-weight:600;color:#dfc088;text-align:right;">{safe_total}</td>
          </tr>
        </table>

        <div style="margin-top:18px;padding:14px 16px;background:#0d0c0b;border:1px solid rgba(244,239,230,0.08);border-radius:10px;font-size:13px;line-height:1.55;color:#f4efe6;">
          <div style="font-size:11px;letter-spacing:0.14em;text-transform:uppercase;color:#c9a66b;margin-bottom:6px;">Datos del cliente</div>
          <div><strong>{safe_name}</strong></div>
          <div style="color:#a69d8e;">{safe_email} · {safe_phone}</div>
          <div style="margin-top:4px;">{safe_address}</div>
          {notes_html}
        </div>

        {label_html}
        {panel_btn_html}
      </td>
    </tr>
  </table>
</body>
</html>"""
    return subject, text_body, html_body


def send_verification_email(
    to_email: str,
    full_name: str,
    code: str,
    gallery_name: str = "Galería Galán",
    expires_minutes: int = 15,
) -> None:
    subject, text_body, html_body = _build_verification_content(
        full_name=full_name,
        code=code,
        gallery_name=gallery_name,
        expires_minutes=expires_minutes,
    )
    _send_email(to_email, subject, text_body, html_body, gallery_name)


def _build_otp_content(
    full_name: str,
    code: str,
    gallery_name: str,
    expires_minutes: int,
    eyebrow: str,
    subject_prefix: str,
    intro_text: str,
    ignore_text: str,
) -> tuple[str, str, str]:
    safe_gallery = html.escape(gallery_name)
    safe_name = html.escape(full_name)
    safe_code = html.escape(code)
    safe_eyebrow = html.escape(eyebrow)
    safe_intro = html.escape(intro_text)
    safe_ignore = html.escape(ignore_text)
    subject = f"{subject_prefix} ({code}) — {gallery_name}"

    text_body = (
        f"Hola {full_name},\n\n"
        f"{intro_text}\n\n"
        f"    {code}\n\n"
        f"Este código expira en {expires_minutes} minutos.\n"
        f"{ignore_text}\n"
    )

    html_body = f"""<!doctype html>
<html lang="es">
<body style="margin:0;padding:24px;background:#0d0c0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#f4efe6;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background:#161412;border:1px solid rgba(201,166,107,0.35);border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:28px 32px;text-align:center;border-bottom:1px solid rgba(244,239,230,0.08);">
        <div style="font-size:11px;letter-spacing:0.22em;text-transform:uppercase;color:#c9a66b;margin-bottom:6px;">{safe_eyebrow}</div>
        <div style="font-family:Georgia,'Times New Roman',serif;font-size:26px;color:#f4efe6;">{safe_gallery}</div>
      </td>
    </tr>
    <tr>
      <td style="padding:28px 32px;">
        <p style="margin:0 0 14px;font-size:15px;color:#f4efe6;">Hola <strong>{safe_name}</strong>,</p>
        <p style="margin:0 0 22px;font-size:14px;line-height:1.6;color:#a69d8e;">{safe_intro}</p>
        <div style="margin:0 auto 22px;padding:18px 24px;background:#0d0c0b;border:1px solid #c9a66b;border-radius:10px;text-align:center;font-size:34px;font-weight:700;letter-spacing:0.28em;color:#dfc088;font-family:Consolas,monospace;">
          {safe_code}
        </div>
        <p style="margin:0 0 10px;font-size:13px;color:#a69d8e;text-align:center;">
          Este código expira en <strong style="color:#f4efe6;">{expires_minutes} minutos</strong>.
        </p>
        <p style="margin:18px 0 0;font-size:12px;color:#80786c;text-align:center;">{safe_ignore}</p>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return subject, text_body, html_body


def send_password_reset_email(
    to_email: str,
    full_name: str,
    code: str,
    gallery_name: str = "Galería Galán",
    expires_minutes: int = 15,
) -> None:
    subject, text_body, html_body = _build_otp_content(
        full_name=full_name,
        code=code,
        gallery_name=gallery_name,
        expires_minutes=expires_minutes,
        eyebrow="Recuperación de contraseña",
        subject_prefix="Código para restablecer tu contraseña",
        intro_text="Recibimos una solicitud para restablecer tu contraseña. Usa el siguiente código de 6 dígitos:",
        ignore_text="Si tú no solicitaste cambiar tu contraseña, ignora este correo; tu cuenta sigue segura.",
    )
    _send_email(to_email, subject, text_body, html_body, gallery_name)


def send_email_change_code(
    to_email: str,
    full_name: str,
    code: str,
    gallery_name: str = "Galería Galán",
    expires_minutes: int = 15,
) -> None:
    subject, text_body, html_body = _build_otp_content(
        full_name=full_name,
        code=code,
        gallery_name=gallery_name,
        expires_minutes=expires_minutes,
        eyebrow="Cambio de correo electrónico",
        subject_prefix="Confirma tu nuevo correo",
        intro_text="Usa el siguiente código de 6 dígitos para confirmar este correo en tu cuenta:",
        ignore_text="Si tú no solicitaste este cambio, puedes ignorar este correo de forma segura.",
    )
    _send_email(to_email, subject, text_body, html_body, gallery_name)


def send_order_notification_email(
    to_email: str,
    order: dict,
    gallery_name: str = "Galería Galán",
    base_url: str = "",
    event: str = "created",
) -> None:
    subject, text_body, html_body = _build_order_notification_content(
        order=order,
        gallery_name=gallery_name,
        base_url=base_url,
        event=event,
    )
    _send_email(to_email, subject, text_body, html_body, gallery_name)


def send_vip_welcome_email(
    to_email: str,
    full_name: str = "",
    gallery_name: str = "Galería Galán",
    base_url: str = "",
    unsubscribe_token: str = "",
) -> None:
    safe_gallery = html.escape(gallery_name)
    greeting = f"Hola {html.escape(full_name)}," if full_name else "Hola,"
    plain_greeting = f"Hola {full_name}," if full_name else "Hola,"
    clean_base = (base_url or "").rstrip("/")
    unsub_url = f"{clean_base}/api/promotions/unsubscribe/{unsubscribe_token}" if (clean_base and unsubscribe_token) else ""
    gallery_url = f"{clean_base}/" if clean_base else ""

    cta_html = (
        f'<p style="margin:24px 0 0"><a href="{html.escape(gallery_url)}" '
        f'style="display:inline-block;padding:12px 22px;background:#c9a66b;color:#141210;'
        f'text-decoration:none;border-radius:999px;font-weight:600;font-size:14px">'
        f'Explorar la galería</a></p>'
        if gallery_url
        else ""
    )
    unsub_html = (
        f'<p style="margin:22px 0 0;font-size:11px;color:#8e8678">'
        f'Puedes darte de baja en cualquier momento en '
        f'<a href="{html.escape(unsub_url)}" style="color:#c9a66b">este enlace</a>.</p>'
        if unsub_url
        else ""
    )

    subject = f"Suscripción a promociones activada — {gallery_name}"
    text_body = (
        f"{plain_greeting}\n\n"
        f"Activaste los avisos de promociones y nuevas obras de {gallery_name}.\n"
        + (f"\nExplorar: {gallery_url}\n" if gallery_url else "")
        + (f"\nCancelar suscripción: {unsub_url}\n" if unsub_url else "")
    )
    html_body = f"""<!doctype html>
<html lang="es"><body style="margin:0;padding:24px;background:#0d0c0a;font-family:Arial,sans-serif;color:#f5f0e6">
  <div style="max-width:540px;margin:0 auto;padding:28px 26px;background:#171512;border:1px solid #3c3426;border-radius:14px">
    <p style="margin:0 0 8px;font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:#c9a66b">Promociones · {safe_gallery}</p>
    <h1 style="margin:0 0 14px;font-size:22px;font-weight:600;color:#fff7e8">Gracias por suscribirte</h1>
    <p style="margin:0 0 12px;font-size:14px;line-height:1.6;color:#d6cec0">{greeting}</p>
    <p style="margin:0;font-size:14px;line-height:1.6;color:#d6cec0">
      A partir de ahora recibirás correos de <strong style="color:#e5c890">promociones y nuevas obras</strong> de {safe_gallery}.
    </p>
    {cta_html}
    {unsub_html}
  </div>
</body></html>"""
    _send_email(to_email, subject, text_body, html_body, gallery_name)


def send_vip_early_access_email(
    to_email: str,
    full_name: str,
    artwork: dict,
    gallery_name: str = "Galería Galán",
    base_url: str = "",
    unsubscribe_token: str = "",
) -> None:
    safe_gallery = html.escape(gallery_name)
    title = str(artwork.get("title") or "Nueva obra")
    dimensions = str(artwork.get("dimensions") or "")
    technique = str(artwork.get("technique") or "")
    slug = str(artwork.get("slug") or "")
    price_val = artwork.get("price_mxn")
    status = str(artwork.get("status") or "disponible")
    price_text = "" if status == "exhibicion" or price_val is None else f"${float(price_val):,.0f} MXN"

    clean_base = (base_url or "").rstrip("/")
    art_url = f"{clean_base}/obra/{slug}" if (clean_base and slug) else f"{clean_base}/"
    unsub_url = f"{clean_base}/api/promotions/unsubscribe/{unsubscribe_token}" if (clean_base and unsubscribe_token) else ""

    greeting = f"Hola {html.escape(full_name)}," if full_name else "Hola,"
    plain_greeting = f"Hola {full_name}," if full_name else "Hola,"
    meta_parts = [p for p in (dimensions, technique, price_text) if p]
    meta_line = " · ".join(meta_parts)

    subject = f"Nueva obra en {gallery_name}: {title}"
    text_body = (
        f"{plain_greeting}\n\n"
        f"Te compartimos una novedad en {gallery_name}:\n"
        f"{title}\n"
        f"{meta_line}\n\n"
        f"Ver obra: {art_url}\n"
        + (f"\nCancelar suscripción: {unsub_url}\n" if unsub_url else "")
    )
    unsub_html = (
        f'<p style="margin:22px 0 0;font-size:11px;color:#8e8678">'
        f'¿No deseas recibir más avisos? '
        f'<a href="{html.escape(unsub_url)}" style="color:#c9a66b">Darse de baja</a>.</p>'
        if unsub_url
        else ""
    )
    html_body = f"""<!doctype html>
<html lang="es"><body style="margin:0;padding:24px;background:#0d0c0a;font-family:Arial,sans-serif;color:#f5f0e6">
  <div style="max-width:540px;margin:0 auto;padding:28px 26px;background:#171512;border:1px solid #3c3426;border-radius:14px">
    <p style="margin:0 0 8px;font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:#c9a66b">Promociones y Novedades · {safe_gallery}</p>
    <h1 style="margin:0 0 10px;font-size:22px;font-weight:600;color:#fff7e8">{html.escape(title)}</h1>
    <p style="margin:0 0 12px;font-size:13px;color:#c9a66b">{html.escape(meta_line)}</p>
    <p style="margin:0 0 18px;font-size:14px;line-height:1.6;color:#d6cec0">
      {greeting} Te invitamos a conocer esta obra disponible en {safe_gallery}.
    </p>
    <p style="margin:0">
      <a href="{html.escape(art_url)}"
         style="display:inline-block;padding:12px 22px;background:#c9a66b;color:#141210;text-decoration:none;border-radius:999px;font-weight:600;font-size:14px">
        Ver obra ahora
      </a>
    </p>
    {unsub_html}
  </div>
</body></html>"""
    _send_email(to_email, subject, text_body, html_body, gallery_name)


send_promo_artwork_email = send_vip_early_access_email


def send_damage_claim_email(
    to_email: str,
    order: dict,
    claim: dict,
    gallery_name: str = "Galería Galán",
    base_url: str = "",
) -> None:
    order_code = str(order.get("order_code") or "")
    customer_name = str(order.get("customer_name") or "Cliente")
    customer_email = str(order.get("customer_email") or "")
    customer_phone = str(order.get("customer_phone") or "")
    tracking = str(order.get("tracking_number") or "Sin guía")
    carrier = str(order.get("shipping_service_name") or order.get("shipping_carrier") or "Paquetería")
    description = str(claim.get("description") or "")
    photo_count = int(claim.get("photo_count") or len(claim.get("photos") or []))
    clean_base = (base_url or "").rstrip("/")
    panel_url = f"{clean_base}/" if clean_base else ""

    safe_gallery = html.escape(gallery_name)
    safe_code = html.escape(order_code)
    safe_name = html.escape(customer_name)
    safe_email = html.escape(customer_email)
    safe_phone = html.escape(customer_phone)
    safe_tracking = html.escape(tracking)
    safe_carrier = html.escape(carrier)
    safe_desc = html.escape(description).replace("\n", "<br>")

    btn_html = (
        f'<p style="margin:22px 0 0"><a href="{html.escape(panel_url)}" '
        f'style="display:inline-block;padding:12px 22px;background:#c9a66b;color:#141210;'
        f'text-decoration:none;border-radius:999px;font-weight:600;font-size:14px">'
        f'Abrir Panel de Gestión → Pedidos</a></p>'
        if panel_url
        else ""
    )

    subject = f"Reporte de daño en envío — Pedido {order_code} — {gallery_name}"
    text_body = (
        f"Nuevo reporte de daño en envío en {gallery_name}\n\n"
        f"Pedido: {order_code}\n"
        f"Cliente: {customer_name} ({customer_email} · {customer_phone})\n"
        f"Paquetería: {carrier}\n"
        f"Guía: {tracking}\n"
        f"Fotos adjuntas (comprimidas): {photo_count}\n\n"
        f"Descripción del cliente:\n{description}\n\n"
        f"Revisa y descarga la evidencia desde Panel de Gestión → Pedidos para levantar el siniestro en Envia.com.\n"
        + (f"\nIr al panel: {panel_url}\n" if panel_url else "")
    )
    html_body = f"""<!doctype html>
<html lang="es"><body style="margin:0;padding:24px;background:#0d0c0a;font-family:Arial,sans-serif;color:#f5f0e6">
  <div style="max-width:560px;margin:0 auto;padding:28px 26px;background:#171512;border:1px solid #6b4338;border-radius:14px">
    <p style="margin:0 0 8px;font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:#f2a68d">Reporte de Siniestro · {safe_gallery}</p>
    <h1 style="margin:0 0 12px;font-size:22px;font-weight:600;color:#fff7e8">Pedido {safe_code}</h1>
    <p style="margin:0 0 14px;font-size:13.5px;line-height:1.55;color:#d6cec0">
      <strong>{safe_name}</strong> ({safe_email} · {safe_phone}) reportó un daño en el envío.<br>
      Paquetería: <strong>{safe_carrier}</strong> · Guía: <strong>{safe_tracking}</strong> · Fotos: <strong>{photo_count}</strong>
    </p>
    <div style="padding:14px 16px;background:#0d0c0b;border:1px solid rgba(244,239,230,0.12);border-radius:10px;font-size:13.5px;line-height:1.55;color:#f4efe6">
      {safe_desc}
    </div>
    <p style="margin:14px 0 0;font-size:12.5px;color:#b8afa0">
      Entra a <strong>Panel de Gestión → Pedidos</strong> para ver y descargar las fotos de evidencia y levantar el reclamo en tu cuenta de <strong>Envia.com</strong>.
    </p>
    {btn_html}
  </div>
</body></html>"""
    _send_email(to_email, subject, text_body, html_body, gallery_name)
