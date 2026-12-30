"""Rutas de webhooks externos verificados (Mercado Pago y Envia.com)."""

import hmac
import os

from flask import Blueprint, jsonify, request

from backend.core import _client_ip, _enforce_rate_limit, _log_security_event
from backend.data.db import get_conn, utc_now
import backend.services.order_workflow as order_wf
import backend.services.payments_mp as mp_service
from backend.services.payments_mp import MercadoPagoError
import backend.services.shipping_envia as envia_service
from backend.services.shipping_envia import EnviaError

webhooks_bp = Blueprint("webhooks", __name__)


@webhooks_bp.route("/api/webhooks/mercadopago", methods=["POST"])
def mercadopago_webhook():
    limited = _enforce_rate_limit("mp_webhook", limit=60, window_seconds=60)
    if limited:
        return limited

    body = request.get_json(silent=True) or {}
    data_id = (
        request.args.get("data.id")
        or request.args.get("id")
        or str((body.get("data") or {}).get("id") or "")
    ).strip()
    event_type = (
        request.args.get("type")
        or request.args.get("topic")
        or str(body.get("type") or body.get("topic") or "")
    ).strip().lower()

    secret = mp_service.get_webhook_secret()
    x_request_id = (request.headers.get("x-request-id") or "").strip()
    if not secret and not mp_service.is_mp_sandbox():
        _log_security_event("webhook_missing_secret", data_id=data_id)
        return jsonify({"error": "Webhook no disponible: falta MP_WEBHOOK_SECRET en producción."}), 503
    if secret:
        x_signature = request.headers.get("x-signature", "")
        if not mp_service.verify_webhook_signature(x_signature, x_request_id, data_id, secret):
            _log_security_event("webhook_invalid_signature", data_id=data_id)
            return jsonify({"error": "Firma de webhook inválida."}), 401

    is_order_event = event_type in ("order", "orders", "orders_v2") or data_id.upper().startswith("ORD")
    is_payment_event = event_type == "payment"

    if not is_order_event and not is_payment_event:
        return jsonify({"ok": True, "ignored": event_type or "unknown"}), 200
    if not data_id:
        return jsonify({"ok": True, "ignored": "missing_id"}), 200
    if not mp_service.is_mp_configured():
        return jsonify({"ok": True, "ignored": "mp_not_configured"}), 200

    req_key = f"req:{x_request_id}"[:120] if x_request_id else ""
    conn = get_conn()
    try:
        if req_key:
            dup = conn.execute(
                "SELECT 1 FROM webhook_events WHERE event_key = ? LIMIT 1",
                (req_key,),
            ).fetchone()
            if dup is not None:
                return jsonify({"ok": True, "duplicate": True}), 200

        if is_order_event:
            try:
                mp_data = mp_service.fetch_order(data_id)
            except MercadoPagoError as exc:
                print(f"[AVISO MP WEBHOOK ORDER] {exc}")
                return jsonify({"ok": False, "error": "fetch_failed"}), 200
            updated_order, reason = order_wf._apply_mp_order_to_order(conn, mp_data)
        else:
            if not data_id.isdigit():
                return jsonify({"ok": True, "ignored": "invalid_payment_id"}), 200
            try:
                mp_data = mp_service.fetch_payment(data_id)
            except MercadoPagoError as exc:
                print(f"[AVISO MP WEBHOOK PAYMENT] {exc}")
                return jsonify({"ok": False, "error": "fetch_failed"}), 200
            updated_order, reason = order_wf._apply_mp_payment_to_order(conn, mp_data)

        if updated_order is None:
            print(f"[AVISO MP WEBHOOK] Evento {data_id} ignorado: {reason}")
            return jsonify({"ok": True, "status": "ignored", "reason": reason}), 200
        now_ev = utc_now()
        if req_key:
            conn.execute(
                "INSERT OR IGNORE INTO webhook_events (event_key, received_at) VALUES (?, ?)",
                (req_key, now_ev),
            )
        event_key = f"{data_id}:{updated_order.get('payment_status', '')}"[:120]
        conn.execute(
            "INSERT OR IGNORE INTO webhook_events (event_key, received_at) VALUES (?, ?)",
            (event_key, now_ev),
        )
        conn.commit()
        return jsonify({"ok": True, "order_code": updated_order["order_code"]}), 200
    finally:
        conn.close()


@webhooks_bp.route("/api/webhooks/envia", methods=["POST", "GET", "HEAD"])
def envia_webhook():
    if request.method in ("GET", "HEAD"):
        _log_security_event("envia_webhook_ping", method=request.method)
        return jsonify({"ok": True, "service": "envia_webhook"}), 200

    limited = _enforce_rate_limit("envia_webhook", limit=30, window_seconds=60)
    if limited:
        return limited

    secret = os.environ.get("ENVIA_WEBHOOK_SECRET", "").strip()
    if secret:
        provided = (
            request.headers.get("X-Webhook-Token")
            or request.args.get("token")
            or ""
        ).strip()
        if not provided or not hmac.compare_digest(provided, secret):
            _log_security_event("envia_webhook_invalid_token")
            return jsonify({"error": "Token de webhook inválido."}), 401

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        _log_security_event("envia_webhook_received", method="POST", has_tracking=False)
        return jsonify({"ok": True, "ignored": "invalid_payload"})

    shipment = payload.get("shipment") if isinstance(payload.get("shipment"), dict) else {}
    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    tn = str(
        payload.get("trackingNumber")
        or payload.get("tracking_number")
        or shipment.get("tracking_number")
        or shipment.get("trackingNumber")
        or data_obj.get("trackingNumber")
        or data_obj.get("tracking_number")
        or ""
    ).strip()
    _log_security_event("envia_webhook_received", method="POST", has_tracking=bool(tn))
    if not tn:
        return jsonify({"ok": True, "ignored": "missing_tracking_number"})

    conn = get_conn()
    try:
        order = conn.execute(
            "SELECT * FROM orders WHERE tracking_number = ? AND label_status != 'cancelada' "
            "AND status IN ('confirmado', 'enviado') ORDER BY id DESC LIMIT 1",
            (tn,),
        ).fetchone()
        if order is None:
            return jsonify({"ok": True, "ignored": "order_not_found"})
        if not envia_service.is_envia_configured():
            return jsonify({"ok": True, "ignored": "envia_not_configured"})
        # Seguridad anti-suplantación: siempre re-verifica el estado real contra la API de Envia.com
        try:
            changed, info_map = order_wf._sync_tracking_for_orders(conn, [order], force=True)
        except EnviaError as exc:
            _log_security_event("envia_webhook_verify_failed", tracking=tn)
            return jsonify({"ok": False, "error": str(exc)}), 502
        info = info_map.get(int(order["id"])) or {}
        return jsonify(
            {
                "ok": True,
                "updated": bool(changed),
                "status": info.get("status_mapped") or "",
            }
        )
    finally:
        conn.close()
