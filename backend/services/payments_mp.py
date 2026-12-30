"""Integración REST con Mercado Pago — Checkout Pro (API de Orders + webhooks HMAC)."""

import hashlib
import hmac
import os
import re
import time
import uuid

import requests

MP_API_BASE = "https://api.mercadopago.com"
REQUEST_TIMEOUT = 15
ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")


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


def _extract_error_detail(resp) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                return str(first.get("message") or first.get("code") or "")
        return str(body.get("message") or body.get("error") or "")
    return ""


def _extract_checkout_url(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    direct = data.get("checkout_url")
    if direct:
        return str(direct)
    cfg = data.get("config") or {}
    if isinstance(cfg, dict):
        cpro = cfg.get("checkout_pro") or {}
        if isinstance(cpro, dict) and cpro.get("checkout_url"):
            return str(cpro["checkout_url"])
    integ = data.get("integration_data") or {}
    if isinstance(integ, dict) and integ.get("checkout_url"):
        return str(integ["checkout_url"])
    return ""


def create_checkout_order(order: dict, items: list[dict], base_url: str) -> dict:
    """Crea una orden en Mercado Pago Checkout Pro usando la API de Orders (/v1/orders).

    Nota: Mercado Pago exige HTTPS público para auto_return.
    """
    token = get_access_token()
    if not token:
        raise MercadoPagoError(
            "Mercado Pago no está configurado todavía. Define MP_ACCESS_TOKEN en tu archivo .env."
        )

    clean_base = (base_url or "").strip().rstrip("/")
    is_https = clean_base.lower().startswith("https://")
    order_code = str(order["order_code"])

    mp_items = []
    computed_total = 0.0
    for it in items:
        title = it.get("title") or it.get("title_snapshot") or "Obra de arte"
        unit_price = round(float(it["price_mxn"]), 2)
        computed_total += unit_price
        mp_items.append(
            {
                "external_code": str(it.get("artwork_id") or it.get("id") or "obra"),
                "title": str(title)[:250],
                "quantity": 1,
                "unit_price": f"{unit_price:.2f}",
            }
        )

    shipping = round(float(order.get("shipping_mxn") or 0), 2)
    if shipping > 0:
        computed_total += shipping
        mp_items.append(
            {
                "external_code": "envio-asegurado",
                "title": "Envío asegurado y empaque museográfico",
                "quantity": 1,
                "unit_price": f"{shipping:.2f}",
            }
        )

    total_amount = round(float(order.get("total_mxn") if order.get("total_mxn") is not None else computed_total), 2)
    # Asegura consistencia exacta con la suma de items exigida por /v1/orders
    if abs(total_amount - round(computed_total, 2)) > 0.01:
        total_amount = round(computed_total, 2)

    online_cfg = {
        "success_url": f"{clean_base}/?payment_return=success&order_code={order_code}",
        "failure_url": f"{clean_base}/?payment_return=failure&order_code={order_code}",
        "pending_url": f"{clean_base}/?payment_return=pending&order_code={order_code}",
    }
    if is_https:
        online_cfg["auto_return"] = "approved"

    payload = {
        "type": "online",
        "processing_mode": "manual",
        "total_amount": f"{total_amount:.2f}",
        "external_reference": order_code,
        "items": mp_items,
        "config": {
            "online": online_cfg,
        },
    }

    payer_email = str(order.get("customer_email") or "").strip()[:120]
    if payer_email:
        payload["payer"] = {"email": payer_email}

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Idempotency-Key": str(uuid.uuid4()),
    }

    try:
        resp = requests.post(
            f"{MP_API_BASE}/v1/orders",
            json=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise MercadoPagoError("No fue posible conectar con Mercado Pago en este momento.") from exc

    if resp.status_code not in (200, 201):
        detail = _extract_error_detail(resp)
        msg = f"Mercado Pago rechazó la creación de la orden ({resp.status_code})."
        if detail:
            msg = f"{msg} {detail}"
        raise MercadoPagoError(msg)

    data = resp.json()
    mp_order_id = str(data.get("id") or "").strip()
    checkout_url = _extract_checkout_url(data)
    if not mp_order_id or not checkout_url:
        raise MercadoPagoError("Respuesta incompleta de Mercado Pago al generar el enlace de pago.")

    return {
        "mp_order_id": mp_order_id,
        "checkout_url": checkout_url,
        "sandbox": is_mp_sandbox(),
    }


def fetch_order(mp_order_id: str) -> dict:
    """Consulta el estado real de una orden en Mercado Pago Orders API (/v1/orders/{id})."""
    token = get_access_token()
    if not token:
        raise MercadoPagoError("Mercado Pago no está configurado (falta MP_ACCESS_TOKEN).")

    clean_id = str(mp_order_id or "").strip()
    if not clean_id or not ORDER_ID_RE.match(clean_id):
        raise MercadoPagoError("ID de orden de Mercado Pago inválido.")

    try:
        resp = requests.get(
            f"{MP_API_BASE}/v1/orders/{clean_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise MercadoPagoError("No fue posible consultar la orden en Mercado Pago.") from exc

    if resp.status_code != 200:
        raise MercadoPagoError(f"No se pudo verificar la orden en Mercado Pago ({resp.status_code}).")

    return resp.json()


def fetch_payment(payment_id: str) -> dict:
    """Compatibilidad: consulta el estado de un pago clásico (/v1/payments/{id})."""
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
    tolerance_seconds: int = 600,
) -> bool:
    """Valida el encabezado x-signature HMAC-SHA256 oficial de Mercado Pago con ventana anti-replay."""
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

    if not ts or not v1 or not ts.isdigit():
        return False

    ts_int = int(ts)
    ts_sec = ts_int / 1000.0 if ts_int > 10_000_000_000 else float(ts_int)
    if tolerance_seconds > 0 and abs(time.time() - ts_sec) > tolerance_seconds:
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


def map_mp_order_status(order_status: str, status_detail: str = "") -> tuple[str, str, str]:
    """Mapea estado de Orders API a (payment_status, order_status, artwork_status)."""
    st = (order_status or "").strip().lower()
    detail = (status_detail or "").strip().lower()

    if st == "processed":
        if detail == "refunded":
            return "reembolsado", "cancelado", "disponible"
        return "aprobado", "confirmado", "vendida"
    if st in ("created", "action_required", "in_process", "pending", "processing"):
        return "en_proceso", "pendiente", "reservada"
    if st in ("failed", "expired"):
        return "rechazado", "cancelado", "disponible"
    if st in ("canceled", "cancelled"):
        return "cancelado", "cancelado", "disponible"
    if st == "refunded":
        return "reembolsado", "cancelado", "disponible"
    return "pendiente", "pendiente", "reservada"


def map_mp_status(mp_status: str) -> tuple[str, str, str]:
    """Compatibilidad: mapea estado de Payments API a (payment_status, order_status, artwork_status)."""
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
