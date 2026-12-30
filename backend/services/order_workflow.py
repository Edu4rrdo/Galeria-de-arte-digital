"""Orquestación de cotizaciones, guías Envia.com, rastreo, notificaciones y pagos MP."""

import os
import threading
import time

from backend.core import (
    _apply_shipping_fee_to_quotes,
    _clean_email,
    _log_security_event,
    _origin_from_settings,
    _resolve_app_base_url,
    _serialize_order,
)
from backend.data.db import get_setting, get_settings, utc_now
from backend.services.mailer import (
    MailerError,
    is_email_configured,
    send_damage_claim_email,
    send_order_notification_email,
)
import backend.services.payments_mp as mp_service
import backend.services.shipping_envia as envia_service
from backend.services.shipping_envia import EnviaError

_QUOTE_CACHE: dict[tuple, tuple[float, list[dict]]] = {}
_QUOTE_CACHE_TTL_SECONDS = 900

_TRACK_SYNC_LAST: dict[int, float] = {}
_TRACK_SYNC_TTL_SECONDS = 300


def _get_cached_or_live_quotes(origin: dict, dest_zip: str, artworks: list[dict], insured: bool) -> tuple[dict, list[dict]]:
    art_key = tuple(sorted((int(a["id"]), round(float(a["price_mxn"]), 2)) for a in artworks))
    cache_key = (art_key, dest_zip, bool(insured))
    dest_info = envia_service.lookup_mx_postal_code(dest_zip)
    destination = {
        "name": "Cliente",
        "phone": "5500000000",
        "street": "Centro",
        "number": "1",
        "district": (dest_info["suburbs"][0] if dest_info["suburbs"] else "Centro"),
        "city": dest_info["city"],
        "state": dest_info["state_code"],
        "postal_code": dest_info["postal_code"],
    }

    now_ts = time.time()
    cached = _QUOTE_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < _QUOTE_CACHE_TTL_SECONDS:
        return dest_info, cached[1]

    quotes = envia_service.quote_shipping_rates(origin, destination, artworks, insured=insured)
    if len(_QUOTE_CACHE) >= 200:
        expired_keys = [
            k for k, (ts, _) in _QUOTE_CACHE.items() if (now_ts - ts) >= _QUOTE_CACHE_TTL_SECONDS
        ]
        for ek in expired_keys:
            _QUOTE_CACHE.pop(ek, None)
        if len(_QUOTE_CACHE) >= 200:
            oldest_keys = [
                k for k, _ in sorted(_QUOTE_CACHE.items(), key=lambda kv: kv[1][0])[:50]
            ]
            for ok_key in oldest_keys:
                _QUOTE_CACHE.pop(ok_key, None)
    _QUOTE_CACHE[cache_key] = (now_ts, quotes)
    return dest_info, quotes


def _notify_owner_damage_claim_bg(
    recipients: list[str], order: dict, claim: dict, gallery_name: str, base_url: str
) -> None:
    if not recipients or not is_email_configured():
        return

    def _runner():
        for recipient in recipients:
            try:
                send_damage_claim_email(
                    to_email=recipient,
                    order=order,
                    claim=claim,
                    gallery_name=gallery_name,
                    base_url=base_url,
                )
            except MailerError as exc:
                print(f"[AVISO CORREO SINIESTRO] {order.get('order_code')} -> {recipient}: {exc}")

    threading.Thread(target=_runner, daemon=True).start()


def _get_owner_notification_emails(conn) -> list[str]:
    candidates: list[str] = []
    rows = conn.execute(
        "SELECT email FROM users WHERE role = 'owner' AND is_active = 1 ORDER BY id ASC"
    ).fetchall()
    for r in rows:
        email = str(r["email"] or "").strip().lower()
        if _clean_email(email):
            candidates.append(email)

    if not candidates:
        for fallback in (
            os.environ.get("OWNER_EMAIL", ""),
            get_setting(conn, "contact_email", ""),
        ):
            email = str(fallback or "").strip().lower()
            if _clean_email(email) and not email.endswith(".local"):
                candidates.append(email)

    seen: set[str] = set()
    unique: list[str] = []
    for email in candidates:
        if email not in seen:
            seen.add(email)
            unique.append(email)
    return unique


def _notify_owner_order(conn, order_data: dict, event: str = "created") -> None:
    if not is_email_configured() or not order_data:
        return
    recipients = _get_owner_notification_emails(conn)
    if not recipients:
        return
    gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
    try:
        base_url = _resolve_app_base_url()
    except RuntimeError:
        base_url = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")
    order_snapshot = dict(order_data)

    def _send_job() -> None:
        for to_email in recipients:
            try:
                send_order_notification_email(
                    to_email=to_email,
                    order=order_snapshot,
                    gallery_name=gallery_name,
                    base_url=base_url,
                    event=event,
                )
            except (MailerError, Exception) as exc:
                print(
                    f"[AVISO CORREO PEDIDO] {order_snapshot.get('order_code')} -> {to_email}: {exc}"
                )

    t = threading.Thread(target=_send_job, daemon=True)
    t.start()


def _apply_mp_order_to_order(conn, mp_order_data: dict) -> tuple[dict | None, str]:
    """Aplica el estado real de una orden de Mercado Pago Orders API sobre el pedido y sus obras."""
    order_code = str(mp_order_data.get("external_reference") or "").strip()
    if not order_code:
        return None, "Orden MP sin external_reference."

    mp_order_id = str(mp_order_data.get("id") or "").strip()
    mp_status = str(mp_order_data.get("status") or "").strip().lower()
    mp_detail = str(mp_order_data.get("status_detail") or "").strip().lower()
    currency_id = str(mp_order_data.get("currency") or mp_order_data.get("currency_id") or "").strip().upper()
    country_code = str(mp_order_data.get("country_code") or "").strip().upper()

    try:
        tx_amount = float(mp_order_data.get("total_amount") or 0)
    except (TypeError, ValueError):
        tx_amount = 0.0

    # Extraer el primer ID de pago y moneda dentro de transactions.payments si viene incluido
    mp_payment_id = ""
    txs = mp_order_data.get("transactions") or {}
    if isinstance(txs, dict):
        payments = txs.get("payments") or []
        if isinstance(payments, list) and payments and isinstance(payments[0], dict):
            mp_payment_id = str(payments[0].get("id") or "").strip()
            if not currency_id:
                currency_id = str(
                    payments[0].get("currency_id") or payments[0].get("currency") or ""
                ).strip().upper()

    # Seguridad: validar moneda y monto exacto antes de confirmar una compra
    if mp_status == "processed" and mp_detail != "refunded":
        if currency_id:
            if currency_id != "MXN":
                return None, f"Moneda inválida en orden {mp_order_id}: {currency_id}"
        elif country_code:
            if country_code not in ("MEX", "MX"):
                return None, f"País inválido en orden {mp_order_id}: {country_code}"
        else:
            return None, f"Moneda ausente en orden {mp_order_id}"

    payment_status, base_order_status, artwork_status = mp_service.map_mp_order_status(mp_status, mp_detail)
    now = utc_now()

    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute("SELECT * FROM orders WHERE order_code = ?", (order_code,)).fetchone()
        if order is None:
            conn.commit()
            return None, f"Pedido no encontrado: {order_code}"

        if mp_status == "processed" and mp_detail != "refunded":
            if abs(tx_amount - float(order["total_mxn"])) > 0.05:
                conn.commit()
                return None, f"Monto no coincide en orden {mp_order_id}: {tx_amount} vs {order['total_mxn']}"

        prev_payment_status = str(order["payment_status"] or "").strip().lower()
        order_status = base_order_status
        # Idempotencia: no degradar pedidos ya enviados/entregados cuando llega un webhook repetido.
        if order["status"] in ("enviado", "entregado") and order_status == "confirmado":
            order_status = order["status"]
        paid_at = order["paid_at"] or (now if (mp_status == "processed" and mp_detail != "refunded") else "")

        conn.execute(
            """
            UPDATE orders
               SET payment_provider = 'mercadopago',
                   payment_status = ?,
                   status = ?,
                   mp_preference_id = ?,
                   mp_payment_id = ?,
                   paid_at = ?
             WHERE id = ?
            """,
            (
                payment_status,
                order_status,
                mp_order_id or order["mp_preference_id"],
                mp_payment_id or order["mp_payment_id"] or mp_order_id,
                paid_at,
                order["id"],
            ),
        )

        items = conn.execute(
            "SELECT artwork_id FROM order_items WHERE order_id = ? AND artwork_id IS NOT NULL",
            (order["id"],),
        ).fetchall()
        artwork_ids = [r["artwork_id"] for r in items]
        if artwork_ids:
            placeholders = ",".join("?" for _ in artwork_ids)
            conn.execute(
                f"UPDATE artworks SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
                [artwork_status, now, *artwork_ids],
            )

        order_id = order["id"]
        newly_approved = payment_status == "aprobado" and prev_payment_status != "aprobado"
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    _handle_mp_label_automation(conn, order_id, payment_status)
    updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    serialized = _serialize_order(conn, updated)
    if newly_approved:
        _notify_owner_order(conn, serialized, event="paid")
    return serialized, "ok"


def _generate_label_for_order(conn, order_id: int, mark_shipped: bool = True) -> tuple[dict, dict, bool]:
    """Genera y guarda la guía PDF en Envia.com de forma atómica e idempotente."""
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        raise LookupError("Pedido no encontrado.")
    keys = order.keys()
    cur_label_status = order["label_status"] if "label_status" in keys else ""
    if (order["label_url"] and cur_label_status != "cancelada") or cur_label_status == "generando":
        return _serialize_order(conn, order), {}, True

    carrier = str(order["shipping_carrier"] or "").strip()
    service = str(order["shipping_service"] or "").strip()
    dest_cp = str(order["dest_postal_code"] or "").strip()
    if not carrier or not service or len(dest_cp) != 5:
        raise ValueError("Este pedido no tiene paquetería o código postal estructurado de Envia.com.")

    items = conn.execute(
        """
        SELECT oi.artwork_id, oi.title_snapshot AS title, oi.dimensions_snapshot AS dimensions, oi.price_mxn
          FROM order_items oi
         WHERE oi.order_id = ?
        """,
        (order_id,),
    ).fetchall()
    artworks = [dict(it) for it in items]
    settings = get_settings(conn)
    origin = _origin_from_settings(settings)

    dest_city = order["dest_city"]
    dest_state = order["dest_state"]
    if not dest_city or not dest_state:
        try:
            info = envia_service.lookup_mx_postal_code(dest_cp)
            dest_city = dest_city or info["city"]
            dest_state = dest_state or info["state_code"]
        except EnviaError:
            pass

    destination = {
        "name": order["customer_name"],
        "email": order["customer_email"],
        "phone": order["customer_phone"],
        "street": order["dest_street"] or order["shipping_address"],
        "number": order["dest_number"] or "S/N",
        "district": order["dest_district"] or "Centro",
        "city": dest_city,
        "state": dest_state,
        "postal_code": dest_cp,
    }

    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        locked_order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if locked_order is None:
            conn.commit()
            raise LookupError("Pedido no encontrado.")
        l_keys = locked_order.keys()
        l_status = locked_order["label_status"] if "label_status" in l_keys else ""
        if (locked_order["label_url"] and l_status != "cancelada") or l_status == "generando":
            conn.commit()
            return _serialize_order(conn, locked_order), {}, True
        conn.execute(
            "UPDATE orders SET label_status = 'generando', label_error = '' WHERE id = ?",
            (order_id,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    try:
        label_info = envia_service.generate_shipping_label(
            origin=origin,
            destination=destination,
            artworks=artworks,
            carrier=carrier,
            service=service,
            insured=bool(order["shipping_insured"]),
            comments=f"Pedido {order['order_code']} — Obra de arte frágil",
        )
    except Exception as exc:
        conn.execute(
            "UPDATE orders SET label_status = 'error', label_error = ? WHERE id = ? AND label_url = ''",
            (str(exc)[:240], order_id),
        )
        conn.commit()
        raise

    now = utc_now()
    if mark_shipped:
        conn.execute(
            """
            UPDATE orders
               SET tracking_number = ?,
                   label_url = ?,
                   track_url = ?,
                   label_status = 'generada',
                   label_error = '',
                   status = 'enviado'
             WHERE id = ?
            """,
            (
                label_info["tracking_number"],
                label_info["label_url"],
                label_info["track_url"],
                order_id,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE orders
               SET tracking_number = ?,
                   label_url = ?,
                   track_url = ?,
                   label_status = 'generada',
                   label_error = ''
             WHERE id = ?
            """,
            (
                label_info["tracking_number"],
                label_info["label_url"],
                label_info["track_url"],
                order_id,
            ),
        )
    artwork_ids = [r["artwork_id"] for r in items if r["artwork_id"]]
    if artwork_ids:
        placeholders = ",".join("?" for _ in artwork_ids)
        conn.execute(
            f"UPDATE artworks SET status = 'vendida', updated_at = ? WHERE id IN ({placeholders})",
            [now, *artwork_ids],
        )
    conn.commit()
    updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return _serialize_order(conn, updated), label_info, False


def _cancel_label_for_order(conn, order_id: int) -> dict:
    """Cancela la guía activa de Envia.com si aún no ha sido escaneada."""
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        return {"cancelled": False, "skipped": True}
    keys = order.keys()
    cur_label_status = order["label_status"] if "label_status" in keys else ""
    if (
        not order["label_url"]
        or not order["tracking_number"]
        or not order["shipping_carrier"]
        or cur_label_status == "cancelada"
    ):
        return {"cancelled": False, "skipped": True}

    res = envia_service.cancel_shipping_label(order["shipping_carrier"], order["tracking_number"])
    conn.execute(
        """
        UPDATE orders
           SET label_status = 'cancelada',
               label_url = '',
               label_error = ''
         WHERE id = ?
        """,
        (order_id,),
    )
    conn.commit()
    return res


def _handle_mp_label_automation(conn, order_id: int, payment_status: str) -> None:
    """Genera o cancela automáticamente la guía PDF según el estado de pago en Mercado Pago."""
    if not envia_service.is_envia_configured():
        return
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        return
    keys = order.keys()
    cur_label_status = order["label_status"] if "label_status" in keys else ""

    if payment_status == "aprobado":
        if get_setting(conn, "auto_generate_label", "true") != "true":
            return
        if order["label_url"] and cur_label_status != "cancelada":
            return
        if not (order["shipping_carrier"] and order["shipping_service"] and len(str(order["dest_postal_code"] or "")) == 5):
            return
        try:
            _generate_label_for_order(conn, order_id, mark_shipped=False)
        except (EnviaError, ValueError, LookupError) as exc:
            print(f"[AVISO AUTO-GUIA MP] Pedido {order['order_code']}: {exc}")
            conn.execute(
                "UPDATE orders SET label_status = 'error', label_error = ? WHERE id = ?",
                (str(exc)[:240], order_id),
            )
            conn.commit()
    elif payment_status in ("reembolsado", "cancelado"):
        if order["label_url"] and order["tracking_number"] and cur_label_status != "cancelada":
            try:
                _cancel_label_for_order(conn, order_id)
            except EnviaError as exc:
                print(f"[AVISO AUTO-CANCELAR GUIA MP] Pedido {order['order_code']}: {exc}")
                conn.execute(
                    "UPDATE orders SET label_error = ? WHERE id = ?",
                    (f"No se pudo anular guía automáticamente: {exc}"[:240], order_id),
                )
                conn.commit()


def _apply_mp_payment_to_order(conn, payment_data: dict) -> tuple[dict | None, str]:
    """Aplica el estado real de un pago de Mercado Pago sobre la orden y sus obras."""
    order_code = str(payment_data.get("external_reference") or "").strip()
    if not order_code:
        return None, "Pago sin external_reference."

    mp_status = str(payment_data.get("status") or "").strip().lower()
    currency_id = str(payment_data.get("currency_id") or "").strip().upper()
    mp_payment_id = str(payment_data.get("id") or "").strip()

    try:
        tx_amount = float(payment_data.get("transaction_amount") or 0)
    except (TypeError, ValueError):
        tx_amount = 0.0

    # Seguridad: no aprobar si la moneda o el monto no coinciden con la orden real en BD.
    if mp_status == "approved":
        if currency_id != "MXN":
            return None, f"Moneda inválida en pago {mp_payment_id}: {currency_id or 'ausente'}"

    payment_status, base_order_status, artwork_status = mp_service.map_mp_status(mp_status)
    now = utc_now()

    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute("SELECT * FROM orders WHERE order_code = ?", (order_code,)).fetchone()
        if order is None:
            conn.commit()
            return None, f"Pedido no encontrado: {order_code}"

        if mp_status == "approved":
            if abs(tx_amount - float(order["total_mxn"])) > 0.05:
                conn.commit()
                return None, f"Monto no coincide en pago {mp_payment_id}: {tx_amount} vs {order['total_mxn']}"

        prev_payment_status = str(order["payment_status"] or "").strip().lower()
        order_status = base_order_status
        # Idempotencia: no degradar pedidos ya enviados/entregados cuando llega un webhook repetido.
        if order["status"] in ("enviado", "entregado") and order_status == "confirmado":
            order_status = order["status"]
        paid_at = order["paid_at"] or (now if mp_status == "approved" else "")

        conn.execute(
            """
            UPDATE orders
               SET payment_provider = 'mercadopago',
                   payment_status = ?,
                   status = ?,
                   mp_payment_id = ?,
                   paid_at = ?
             WHERE id = ?
            """,
            (payment_status, order_status, mp_payment_id or order["mp_payment_id"], paid_at, order["id"]),
        )

        items = conn.execute(
            "SELECT artwork_id FROM order_items WHERE order_id = ? AND artwork_id IS NOT NULL",
            (order["id"],),
        ).fetchall()
        artwork_ids = [r["artwork_id"] for r in items]
        if artwork_ids:
            placeholders = ",".join("?" for _ in artwork_ids)
            conn.execute(
                f"UPDATE artworks SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
                [artwork_status, now, *artwork_ids],
            )

        order_id = order["id"]
        newly_approved = payment_status == "aprobado" and prev_payment_status != "aprobado"
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    _handle_mp_label_automation(conn, order_id, payment_status)
    updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    serialized = _serialize_order(conn, updated)
    if newly_approved:
        _notify_owner_order(conn, serialized, event="paid")
    return serialized, "ok"


def _apply_tracking_info_to_order(conn, order_row, info: dict) -> bool:
    """Aplica el estado verificado de Envia.com a la orden sin retroceder estados."""
    mapped = str(info.get("status_mapped") or "").strip()
    cur_status = str(order_row["status"] or "")
    oid = int(order_row["id"])
    keys = order_row.keys()
    cur_delivered_at = str(order_row["delivered_at"] or "") if "delivered_at" in keys else ""

    if mapped == "entregado" and cur_status in ("confirmado", "enviado"):
        deliv_ts = str(info.get("delivered_at") or "").strip() or utc_now()
        conn.execute(
            "UPDATE orders SET status = 'entregado', delivered_at = ? WHERE id = ?",
            (cur_delivered_at or deliv_ts, oid),
        )
        _log_security_event("order_tracking_delivered", order_id=oid, delivered_at=cur_delivered_at or deliv_ts)
        return True
    if mapped == "enviado" and cur_status == "confirmado":
        conn.execute("UPDATE orders SET status = 'enviado' WHERE id = ?", (oid,))
        _log_security_event("order_tracking_shipped", order_id=oid)
        return True
    return False


def _sync_tracking_for_orders(conn, order_rows, force: bool = False) -> tuple[bool, dict[int, dict]]:
    """Sincroniza en lote guías activas contra Envia.com con throttle de 5 min."""
    if not envia_service.is_envia_configured() or not order_rows:
        return False, {}
    now_mono = time.monotonic()
    candidates = []
    for r in order_rows:
        keys = r.keys()
        tn = str(r["tracking_number"] or "").strip() if "tracking_number" in keys else ""
        lst = str(r["label_status"] or "").strip() if "label_status" in keys else ""
        st = str(r["status"] or "")
        if not tn or lst == "cancelada" or st not in ("confirmado", "enviado"):
            continue
        oid = int(r["id"])
        if not force and (now_mono - _TRACK_SYNC_LAST.get(oid, 0.0)) < _TRACK_SYNC_TTL_SECONDS:
            continue
        candidates.append((oid, tn, r))
    if not candidates:
        return False, {}

    tnums = [tn for _, tn, _ in candidates]
    tracked = envia_service.track_shipments(tnums)
    changed = False
    info_by_order: dict[int, dict] = {}
    for oid, tn, row in candidates:
        _TRACK_SYNC_LAST[oid] = now_mono
        info = tracked.get(tn)
        if not info:
            continue
        info_by_order[oid] = info
        if _apply_tracking_info_to_order(conn, row, info):
            changed = True
    if changed:
        conn.commit()
    return changed, info_by_order
