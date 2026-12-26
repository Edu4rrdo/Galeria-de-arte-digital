"""Integración REST con Mercado Pago (Checkout Pro + validación HMAC de webhooks)."""

import hashlib
import hmac
import os
import uuid

import requests

MP_API_BASE = "https://api.mercadopago.com"
REQUEST_TIMEOUT = 15


class MercadoPagoError(Exception):
    """Error controlado al comunicarse con la API de Mercado Pago."""


def _clean_secret(value: str) -> str:
    stripped = (value or "").strip()
    if not stripped or stripped.upper().startswith("CHANGE_ME_"):
        return ""
    return stripped


def get_access_token() -> str:
    return _clean_secret(os.environ.get("MP_ACCESS_TOKEN", ""))


def get_webhook_secret() -> str:
    return _clean_secret(os.environ.get("MP_WEBHOOK_SECRET", ""))


def is_mp_configured() -> bool:
    return bool(get_access_token())


def is_mp_sandbox() -> bool:
    env_flag = os.environ.get("MP_SANDBOX", "").strip().lower()
    if env_flag in ("true", "1", "yes", "si", "sí"):
        return True
    if env_flag in ("false", "0", "no"):
        return False
    token = get_access_token()
    return token.startswith("TEST-")


def create_checkout_preference(order: dict, items: list[dict], base_url: str) -> dict:
    """Crea una preferencia de pago en Mercado Pago Checkout Pro.

    Nota: Mercado Pago rechaza auto_return y notification_url cuando el host no es HTTPS público.
    """
    token = get_access_token()
    if not token:
        raise MercadoPagoError(
            "Mercado Pago no está configurado todavía. Define MP_ACCESS_TOKEN en tu archivo .env."
        )

    clean_base = (base_url or "").strip().rstrip("/")
    is_https = clean_base.lower().startswith("https://")
    order_code = order["order_code"]

    mp_items = []
    for it in items:
        title = it.get("title") or it.get("title_snapshot") or "Obra de arte"
        mp_items.append(
            {
                "id": str(it.get("artwork_id") or it.get("id") or "obra"),
                "title": str(title)[:250],
                "quantity": 1,
                "currency_id": "MXN",
                "unit_price": round(float(it["price_mxn"]), 2),
            }
        )

    shipping = round(float(order.get("shipping_mxn") or 0), 2)
    if shipping > 0:
        mp_items.append(
            {
                "id": "envio-asegurado",
                "title": "Envío asegurado y empaque museográfico",
                "quantity": 1,
                "currency_id": "MXN",
                "unit_price": shipping,
            }
        )

    payload = {
        "items": mp_items,
        "external_reference": order_code,
        "payer": {
            "name": str(order.get("customer_name") or "").strip()[:120],
            "email": str(order.get("customer_email") or "").strip()[:120],
        },
        "statement_descriptor": "GALAN ARTE",
        "back_urls": {
            "success": f"{clean_base}/?payment_return=success&order_code={order_code}",
            "failure": f"{clean_base}/?payment_return=failure&order_code={order_code}",
            "pending": f"{clean_base}/?payment_return=pending&order_code={order_code}",
        },
    }

    if is_https:
        payload["auto_return"] = "approved"
        payload["notification_url"] = f"{clean_base}/api/webhooks/mercadopago"

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Idempotency-Key": str(uuid.uuid4()),
    }

    try:
        resp = requests.post(
            f"{MP_API_BASE}/checkout/preferences",
            json=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise MercadoPagoError("No fue posible conectar con Mercado Pago en este momento.") from exc

    if resp.status_code not in (200, 201):
        detail = ""
        try:
            body = resp.json()
            detail = body.get("message") or body.get("error") or ""
        except ValueError:
            detail = ""
        msg = f"Mercado Pago rechazó la creación del pago ({resp.status_code})."
        if detail:
            msg = f"{msg} {detail}"
        raise MercadoPagoError(msg)

    data = resp.json()
    preference_id = str(data.get("id") or "")
    sandbox = is_mp_sandbox()
    checkout_url = (
        data.get("sandbox_init_point") if sandbox and data.get("sandbox_init_point") else data.get("init_point")
    )
    if not preference_id or not checkout_url:
        raise MercadoPagoError("Respuesta incompleta de Mercado Pago al generar el enlace de pago.")

    return {
        "preference_id": preference_id,
        "checkout_url": str(checkout_url),
        "sandbox": sandbox,
    }


def fetch_payment(payment_id: str) -> dict:
    """Consulta el estado real de un pago directamente en Mercado Pago."""
    token = get_access_token()
    if not token:
        raise MercadoPagoError("Mercado Pago no está configurado (falta MP_ACCESS_TOKEN).")

    clean_id = str(payment_id or "").strip()
    if not clean_id or not clean_id.isdigit():
        raise MercadoPagoError("ID de pago de Mercado Pago inválido.")

    try:
        resp = requests.get(
            f"{MP_API_BASE}/v1/payments/{clean_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise MercadoPagoError("No fue posible consultar el pago en Mercado Pago.") from exc

    if resp.status_code != 200:
        raise MercadoPagoError(f"No se pudo verificar el pago en Mercado Pago ({resp.status_code}).")

    return resp.json()


def verify_webhook_signature(
    x_signature: str,
    x_request_id: str,
    data_id: str,
    secret: str,
) -> bool:
    """Valida el encabezado x-signature HMAC-SHA256 oficial de Mercado Pago."""
    if not secret or not x_signature:
        return False

    ts = ""
    v1 = ""
    for part in x_signature.split(","):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip().lower()
        val = val.strip()
        if key == "ts":
            ts = val
        elif key == "v1":
            v1 = val

    if not ts or not v1:
        return False

    manifest_parts = []
    if data_id:
        manifest_parts.append(f"id:{str(data_id).lower()};")
    if x_request_id:
        manifest_parts.append(f"request-id:{x_request_id};")
    manifest_parts.append(f"ts:{ts};")
    manifest = "".join(manifest_parts)

    expected = hmac.new(
        secret.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected, v1.lower())


def map_mp_status(mp_status: str) -> tuple[str, str, str]:
    """Devuelve (payment_status, order_status, artwork_status)."""
    st = (mp_status or "").strip().lower()
    if st == "approved":
        return "aprobado", "confirmado", "vendida"
    if st in ("pending", "in_process", "authorized", "in_mediation"):
        return "en_proceso", "pendiente", "reservada"
    if st in ("rejected", "cancelled"):
        return "rechazado" if st == "rejected" else "cancelado", "cancelado", "disponible"
    if st in ("refunded", "charged_back"):
        return "reembolsado", "cancelado", "disponible"
    return "pendiente", "pendiente", "reservada"
