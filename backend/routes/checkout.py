"""Rutas de envíos, checkout Mercado Pago, direcciones, pedidos del cliente y reclamos."""

import json
import os
import re
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, send_file, session

import backend.core as core
from backend.core import (
    CLAIM_MAX_PHOTOS,
    CLAIM_WINDOW_HOURS,
    MP_PAYMENT_METHOD,
    VALID_PAYMENT_METHODS,
    _apply_shipping_fee_to_quotes,
    _check_allowed_fields,
    _clean_email,
    _client_ip,
    _current_user,
    _enforce_rate_limit,
    _generate_order_code,
    _gross_up_artwork_price,
    _log_security_event,
    _parse_bool,
    _parse_utc,
    _resolve_app_base_url,
    _save_compressed_claim_photo,
    _serialize_order,
    require_auth,
)
from backend.data.db import get_conn, get_setting, get_settings, utc_now
import backend.services.order_workflow as order_wf
import backend.services.payments_mp as mp_service
from backend.services.payments_mp import MercadoPagoError
import backend.services.shipping_envia as envia_service
from backend.services.shipping_envia import EnviaError

checkout_bp = Blueprint("checkout", __name__)


def _format_address_text(
    street: str, number: str, district: str, city: str, state: str, postal_code: str
) -> str:
    parts = [f"{street} {number}".strip()]
    if district:
        parts.append(f"Col. {district}")
    if city or state:
        parts.append(", ".join(p for p in (city, state) if p))
    if postal_code:
        parts.append(f"CP {postal_code}")
    return ", ".join(parts)


def _serialize_address(row) -> dict:
    return {
        "id": int(row["id"]),
        "label": row["label"],
        "recipient_name": row["recipient_name"],
        "phone": row["phone"],
        "postal_code": row["postal_code"],
        "district": row["district"],
        "street": row["street"],
        "number": row["number"],
        "city": row["city"],
        "state": row["state"],
        "references_note": row["references_note"],
        "is_default": bool(row["is_default"]),
        "formatted_address": _format_address_text(
            row["street"], row["number"], row["district"], row["city"], row["state"], row["postal_code"]
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _validate_address_payload(data: dict, fallback_name: str = "") -> tuple[dict | None, str | None]:
    label = re.sub(r"\s+", " ", str(data.get("label") or "Casa").strip())[:40] or "Casa"
    recipient_name = re.sub(r"\s+", " ", str(data.get("recipient_name") or fallback_name).strip())[:80]
    phone = str(data.get("phone") or "").strip()[:20]
    postal_code = re.sub(r"\D", "", str(data.get("postal_code") or ""))[:5]
    district = str(data.get("district") or "").strip()[:80]
    street = str(data.get("street") or "").strip()[:100]
    number = str(data.get("number") or "").strip()[:20]
    city = str(data.get("city") or "").strip()[:80]
    state = str(data.get("state") or "").strip().upper()[:4]
    references_note = str(data.get("references_note") or "").strip()[:200]
    is_default = _parse_bool(data.get("is_default", False))

    if len(recipient_name) < 2:
        return None, "Indica el nombre de quien recibe el envío."
    if len(re.sub(r"\D", "", phone)) < 7:
        return None, "Indica un teléfono o WhatsApp válido."
    if len(postal_code) != 5:
        return None, "El código postal debe tener exactamente 5 dígitos."
    if len(district) < 2:
        return None, "Indica la colonia."
    if len(street) < 2:
        return None, "Indica la calle."
    if not number:
        return None, "Indica el número exterior o interior."
    if len(city) < 2:
        return None, "Indica la ciudad o municipio."
    if len(state) < 2:
        return None, "Indica la clave del estado (ej. VE, CX, NL)."

    return (
        {
            "label": label,
            "recipient_name": recipient_name,
            "phone": phone,
            "postal_code": postal_code,
            "district": district,
            "street": street,
            "number": number,
            "city": city,
            "state": state,
            "references_note": references_note,
            "is_default": is_default,
        },
        None,
    )


def _list_user_addresses(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM user_addresses WHERE user_id = ? ORDER BY is_default DESC, id DESC",
        (user_id,),
    ).fetchall()
    return [_serialize_address(r) for r in rows]


@checkout_bp.route("/api/shipping/zipcode/<postal_code>")
def shipping_zipcode_lookup(postal_code: str):
    limited = _enforce_rate_limit("shipping_zip", limit=40, window_seconds=300)
    if limited:
        return limited
    try:
        info = envia_service.lookup_mx_postal_code(postal_code)
        return jsonify(info)
    except EnviaError as exc:
        return jsonify({"error": str(exc)}), 400


@checkout_bp.route("/api/shipping/quote", methods=["POST"])
def shipping_quote():
    limited = _enforce_rate_limit("shipping_quote", limit=40, window_seconds=300)
    if limited:
        return limited
    if not envia_service.is_envia_configured():
        return jsonify({"error": "El cotizador en tiempo real no está configurado en el servidor."}), 503

    data = request.get_json(silent=True) or {}
    artwork_ids = data.get("artwork_ids") or []
    postal_code = re.sub(r"\D", "", str(data.get("postal_code") or ""))
    insured = _parse_bool(data.get("insured", True))

    if not isinstance(artwork_ids, list) or not artwork_ids:
        return jsonify({"error": "Agrega al menos una obra al carrito para cotizar."}), 400
    if len(postal_code) != 5:
        return jsonify({"error": "Ingresa un código postal válido de 5 dígitos."}), 400

    try:
        unique_ids = list(dict.fromkeys(int(x) for x in artwork_ids))
    except (TypeError, ValueError):
        return jsonify({"error": "Lista de obras inválida."}), 400
    if len(unique_ids) > 25:
        return jsonify({"error": "No es posible cotizar o procesar más de 25 obras en un solo pedido."}), 400

    conn = get_conn()
    try:
        placeholders = ",".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id, title, dimensions, price_mxn, status FROM artworks WHERE id IN ({placeholders}) AND deleted_at = ''",
            unique_ids,
        ).fetchall()
        if not rows:
            return jsonify({"error": "No se encontraron las obras seleccionadas."}), 404

        settings = get_settings(conn)
        origin = order_wf._origin_from_settings(settings)
        artworks = [dict(r) for r in rows]

        try:
            dest_info, quotes = order_wf._get_cached_or_live_quotes(origin, postal_code, artworks, insured=insured)
        except EnviaError as exc:
            return jsonify({"error": str(exc)}), 400

        return jsonify(
            {
                "destination": dest_info,
                "insured": insured,
                "quotes": _apply_shipping_fee_to_quotes(quotes, settings),
                "packages": [envia_service.estimate_package_from_artwork(a) for a in artworks],
            }
        )
    finally:
        conn.close()


@checkout_bp.route("/api/orders", methods=["POST"])
@require_auth
def create_order():
    limited = _enforce_rate_limit("checkout_orders", limit=10, window_seconds=600)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {
            "artwork_ids",
            "address_id",
            "customer_name",
            "customer_email",
            "customer_phone",
            "shipping_address",
            "dest_postal_code",
            "dest_street",
            "dest_number",
            "dest_district",
            "dest_city",
            "dest_state",
            "shipping_carrier",
            "shipping_service",
            "shipping_insured",
            "payment_method",
            "accept_no_returns",
            "notes",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400
    if not _parse_bool(data.get("accept_no_returns", False)):
        return jsonify(
            {
                "error": "Debes confirmar que aceptas la política de venta final (sin devoluciones una vez entregada la obra)."
            }
        ), 400
    artwork_ids = data.get("artwork_ids") or []
    if not isinstance(artwork_ids, list) or not artwork_ids:
        return jsonify({"error": "Tu carrito está vacío."}), 400

    try:
        unique_ids = list(dict.fromkeys(int(x) for x in artwork_ids))
    except (TypeError, ValueError):
        return jsonify({"error": "Lista de obras inválida."}), 400
    if len(unique_ids) > 25:
        return jsonify({"error": "No es posible cotizar o procesar más de 25 obras en un solo pedido."}), 400

    customer_name = str(data.get("customer_name", "")).strip()
    customer_phone = str(data.get("customer_phone", "")).strip()
    shipping_address = str(data.get("shipping_address", "")).strip()
    payment_method = str(data.get("payment_method", MP_PAYMENT_METHOD)).strip()
    notes = str(data.get("notes", "")).strip()[:500]

    raw_address_id = data.get("address_id")
    address_id = None
    if raw_address_id is not None and str(raw_address_id).strip() != "":
        try:
            address_id = int(raw_address_id)
        except (TypeError, ValueError):
            return jsonify({"error": "ID de dirección inválido."}), 400

    dest_postal_code = re.sub(r"\D", "", str(data.get("dest_postal_code") or ""))[:5]
    dest_street = str(data.get("dest_street") or "").strip()[:100]
    dest_number = str(data.get("dest_number") or "").strip()[:20]
    dest_district = str(data.get("dest_district") or "").strip()[:80]
    dest_city = str(data.get("dest_city") or "").strip()[:80]
    dest_state = str(data.get("dest_state") or "").strip().upper()[:4]
    shipping_carrier = str(data.get("shipping_carrier") or "").strip().lower()[:40]
    shipping_service = str(data.get("shipping_service") or "").strip()[:60]
    shipping_insured = _parse_bool(data.get("shipping_insured", True))

    if address_id is None:
        if not shipping_address and dest_street and dest_postal_code:
            shipping_address = _format_address_text(
                dest_street, dest_number, dest_district, dest_city, dest_state, dest_postal_code
            )
        if len(customer_name) < 2:
            return jsonify({"error": "Indica el nombre completo para el pedido."}), 400
        if len(customer_phone) < 7:
            return jsonify({"error": "Indica un teléfono o WhatsApp válido."}), 400
        if len(shipping_address) < 8:
            return jsonify({"error": "Indica una dirección de envío completa."}), 400

    if payment_method and payment_method not in VALID_PAYMENT_METHODS:
        return jsonify({"error": "El único método de pago disponible es Mercado Pago."}), 400
    payment_method = MP_PAYMENT_METHOD

    use_mp = True
    if not mp_service.is_mp_configured():
        return jsonify(
            {
                "error": "Mercado Pago no está configurado en el servidor."
            }
        ), 503

    conn = get_conn()
    try:
        user = _current_user(conn)

        if address_id is not None:
            addr_row = conn.execute(
                "SELECT * FROM user_addresses WHERE id = ? AND user_id = ?",
                (address_id, user["id"]),
            ).fetchone()
            if addr_row is None:
                return jsonify({"error": "La dirección seleccionada no existe."}), 404
            customer_name = addr_row["recipient_name"]
            customer_phone = addr_row["phone"]
            dest_postal_code = addr_row["postal_code"]
            dest_district = addr_row["district"]
            dest_street = addr_row["street"]
            dest_number = addr_row["number"]
            dest_city = addr_row["city"]
            dest_state = addr_row["state"]
            shipping_address = _format_address_text(
                dest_street, dest_number, dest_district, dest_city, dest_state, dest_postal_code
            )
            if addr_row["references_note"]:
                shipping_address = f"{shipping_address} (Ref: {addr_row['references_note']})"

        customer_email = str(data.get("customer_email") or user["email"]).strip().lower()
        if not _clean_email(customer_email):
            customer_email = user["email"]

        placeholders = ",".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id, title, dimensions, price_mxn, status FROM artworks WHERE id IN ({placeholders}) AND deleted_at = ''",
            unique_ids,
        ).fetchall()

        if len(rows) != len(unique_ids):
            return jsonify({"error": "Alguna obra del carrito ya no existe."}), 404

        unavailable = [r["title"] for r in rows if r["status"] != "disponible"]
        if unavailable:
            return jsonify(
                {
                    "error": "Las siguientes obras ya no están disponibles: " + ", ".join(unavailable),
                }
            ), 409

        settings = get_settings(conn)
        if settings.get("shipping_insured_default", "true") == "true":
            shipping_insured = True
        charged_prices = {
            r["id"]: _gross_up_artwork_price(float(r["price_mxn"]), settings)
            for r in rows
        }
        subtotal = round(sum(charged_prices[r["id"]] for r in rows), 2)
        shipping_service_name = ""

        # Seguridad: siempre recalcular/verificar la tarifa de envío real en el servidor.
        if not envia_service.is_envia_configured():
            return jsonify(
                {
                    "error": "El servicio de cotización de envíos (Envia.com) no está configurado en el servidor."
                }
            ), 503

        has_quoted_selection = bool(shipping_carrier and shipping_service and len(dest_postal_code) == 5)
        if not has_quoted_selection:
            return jsonify(
                {
                    "error": "Ingresa tu código postal de 5 dígitos y selecciona una opción de envío cotizada antes de pagar con Mercado Pago."
                }
            ), 400

        try:
            dest_info, quotes = order_wf._get_cached_or_live_quotes(
                order_wf._origin_from_settings(settings),
                dest_postal_code,
                [dict(r) for r in rows],
                insured=shipping_insured,
            )
        except EnviaError as exc:
            return jsonify({"error": str(exc)}), 400

        quotes_with_fee = _apply_shipping_fee_to_quotes(quotes, settings)
        matched = next(
            (q for q in quotes_with_fee if q["carrier"] == shipping_carrier and q["service"] == shipping_service),
            None,
        )
        if matched is None:
            return jsonify(
                {"error": "La opción de envío seleccionada ya no está disponible. Vuelve a cotizar."}
            ), 409

        shipping = round(float(matched["total_price"]), 2)
        shipping_service_name = f"{matched['carrier_name']} — {matched['service_name']}"
        if not dest_city:
            dest_city = dest_info["city"]
        if not dest_state:
            dest_state = dest_info["state_code"]

        total = round(subtotal + shipping, 2)
        now = utc_now()
        provider = "mercadopago" if use_mp else "manual"

        # Reserva atómica para impedir sobreventa / race conditions y colisiones de order_code
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        order_code = _generate_order_code(conn)

        cur = conn.execute(
            """
            INSERT INTO orders (
                order_code, user_id, customer_name, customer_email, customer_phone,
                shipping_address, payment_method, notes, subtotal_mxn, shipping_mxn,
                total_mxn, status, payment_provider, payment_status,
                dest_postal_code, dest_city, dest_state, dest_district, dest_street, dest_number,
                shipping_carrier, shipping_service, shipping_service_name, shipping_insured,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pendiente', ?, 'pendiente', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_code,
                user["id"],
                customer_name,
                customer_email,
                customer_phone,
                shipping_address,
                payment_method,
                notes,
                subtotal,
                shipping,
                total,
                provider,
                dest_postal_code,
                dest_city,
                dest_state,
                dest_district,
                dest_street,
                dest_number,
                shipping_carrier,
                shipping_service,
                shipping_service_name,
                1 if shipping_insured else 0,
                now,
            ),
        )
        order_id = cur.lastrowid

        mp_items = []
        for r in rows:
            upd = conn.execute(
                "UPDATE artworks SET status = 'reservada', updated_at = ? WHERE id = ? AND status = 'disponible' AND deleted_at = ''",
                (now, r["id"]),
            )
            if upd.rowcount != 1:
                conn.rollback()
                _log_security_event("oversell_prevented", artwork_id=r["id"], user_id=user["id"])
                return jsonify(
                    {"error": f"La obra “{r['title']}” acaba de ser reservada por otro coleccionista."}
                ), 409
            conn.execute(
                """
                INSERT INTO order_items (
                    order_id, artwork_id, title_snapshot, dimensions_snapshot, price_mxn
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (order_id, r["id"], r["title"], r["dimensions"], charged_prices[r["id"]]),
            )
            mp_items.append(
                {
                    "artwork_id": r["id"],
                    "title": r["title"],
                    "price_mxn": charged_prices[r["id"]],
                }
            )

        checkout_url = ""
        if use_mp:
            order_ctx = {
                "order_code": order_code,
                "customer_name": customer_name,
                "customer_email": customer_email,
                "shipping_mxn": shipping,
                "total_mxn": total,
            }
            try:
                mp_res = mp_service.create_checkout_order(order_ctx, mp_items, _resolve_app_base_url())
            except MercadoPagoError as exc:
                conn.rollback()
                return jsonify({"error": str(exc)}), 502

            checkout_url = mp_res["checkout_url"]
            conn.execute(
                "UPDATE orders SET mp_preference_id = ?, mp_checkout_url = ? WHERE id = ?",
                (mp_res["mp_order_id"], checkout_url, order_id),
            )

        conn.commit()
        order_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        serialized = _serialize_order(conn, order_row)
        order_wf._notify_owner_order(conn, serialized, event="created")
        payload = {"order": serialized}
        if checkout_url:
            payload["checkout_url"] = checkout_url
        return jsonify(payload), 201
    finally:
        conn.close()


@checkout_bp.route("/api/orders/<int:order_id>/mercadopago/checkout", methods=["POST"])
@require_auth
def retry_mp_checkout(order_id: int):
    limited = _enforce_rate_limit("mp_checkout", limit=10, window_seconds=600)
    if limited:
        return limited
    conn = get_conn()
    try:
        user = _current_user(conn)
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        if order["user_id"] != user["id"] and user["role"] not in ("admin", "owner"):
            return jsonify({"error": "No tienes permisos sobre este pedido."}), 403
        if order["status"] != "pendiente":
            return jsonify({"error": "Solo se pueden pagar pedidos pendientes."}), 409

        if order["mp_checkout_url"]:
            return jsonify({"checkout_url": order["mp_checkout_url"], "order": _serialize_order(conn, order)})

        if not mp_service.is_mp_configured():
            return jsonify({"error": "Mercado Pago no está configurado en el servidor."}), 503

        items = conn.execute(
            "SELECT artwork_id, title_snapshot, price_mxn FROM order_items WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        order_ctx = {
            "order_code": order["order_code"],
            "customer_name": order["customer_name"],
            "customer_email": order["customer_email"],
            "shipping_mxn": float(order["shipping_mxn"]),
            "total_mxn": float(order["total_mxn"]),
        }
        try:
            mp_res = mp_service.create_checkout_order(
                order_ctx,
                [dict(it) for it in items],
                _resolve_app_base_url(),
            )
        except MercadoPagoError as exc:
            return jsonify({"error": str(exc)}), 502

        conn.execute(
            """
            UPDATE orders
               SET payment_provider = 'mercadopago',
                   mp_preference_id = ?,
                   mp_checkout_url = ?
             WHERE id = ?
            """,
            (mp_res["mp_order_id"], mp_res["checkout_url"], order_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return jsonify({"checkout_url": mp_res["checkout_url"], "order": _serialize_order(conn, updated)})
    finally:
        conn.close()


@checkout_bp.route("/api/payments/mercadopago/sync", methods=["POST"])
@require_auth
def sync_mp_payment():
    limited = _enforce_rate_limit("mp_sync", limit=20, window_seconds=300)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    payment_id = str(data.get("payment_id") or "").strip()
    mp_order_id = str(data.get("mp_order_id") or data.get("order_id") or "").strip()
    order_code = str(data.get("order_code") or "").strip()

    conn = get_conn()
    try:
        user = _current_user(conn)
        target = None
        if order_code:
            target = conn.execute("SELECT * FROM orders WHERE order_code = ?", (order_code,)).fetchone()
            if target is None:
                return jsonify({"error": "Pedido no encontrado."}), 404
            if target["user_id"] != user["id"] and user["role"] not in ("admin", "owner"):
                return jsonify({"error": "No tienes permisos sobre este pedido."}), 403
            if not mp_order_id and not payment_id and target["mp_preference_id"]:
                mp_order_id = target["mp_preference_id"]

        if not mp_order_id and not payment_id:
            return jsonify({"error": "Falta el ID de orden o pago de Mercado Pago."}), 400

        # Orders API cuando viene mp_order_id o un ID alfanumérico (ORD...)
        use_orders_api = bool(mp_order_id) or (payment_id and not payment_id.isdigit())
        lookup_id = mp_order_id or payment_id

        try:
            if use_orders_api:
                mp_data = mp_service.fetch_order(lookup_id)
                ext_ref = str(mp_data.get("external_reference") or "").strip()
                mp_status = str(mp_data.get("status") or "")
            else:
                mp_data = mp_service.fetch_payment(lookup_id)
                ext_ref = str(mp_data.get("external_reference") or "").strip()
                mp_status = str(mp_data.get("status") or "")
        except MercadoPagoError as exc:
            return jsonify({"error": str(exc)}), 502

        if order_code and ext_ref != order_code:
            return jsonify({"error": "El registro de Mercado Pago no corresponde a este pedido."}), 400

        order_row = conn.execute("SELECT * FROM orders WHERE order_code = ?", (ext_ref,)).fetchone()
        if order_row is None:
            return jsonify({"error": "Pedido asociado no encontrado."}), 404
        if order_row["user_id"] != user["id"] and user["role"] not in ("admin", "owner"):
            return jsonify({"error": "No tienes permisos sobre este pedido."}), 403

        if use_orders_api:
            updated_order, reason = order_wf._apply_mp_order_to_order(conn, mp_data)
        else:
            updated_order, reason = order_wf._apply_mp_payment_to_order(conn, mp_data)

        if updated_order is None:
            return jsonify({"error": reason}), 409

        return jsonify(
            {
                "order": updated_order,
                "mp_status": mp_status,
            }
        )
    finally:
        conn.close()


@checkout_bp.route("/api/addresses")
@require_auth
def list_addresses():
    conn = get_conn()
    try:
        user = _current_user(conn)
        return jsonify({"addresses": _list_user_addresses(conn, user["id"])})
    finally:
        conn.close()


@checkout_bp.route("/api/addresses", methods=["POST"])
@require_auth
def create_address():
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {"label", "recipient_name", "phone", "postal_code", "district", "street", "number", "city", "state", "references_note", "is_default"},
    )
    if field_err:
        return jsonify({"error": field_err}), 400
    conn = get_conn()
    try:
        user = _current_user(conn)
        parsed, err = _validate_address_payload(data, fallback_name=user["full_name"])
        if err:
            return jsonify({"error": err}), 400

        existing_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM user_addresses WHERE user_id = ?", (user["id"],)
        ).fetchone()["cnt"]
        make_default = 1 if (parsed["is_default"] or existing_count == 0) else 0
        if make_default:
            conn.execute("UPDATE user_addresses SET is_default = 0 WHERE user_id = ?", (user["id"],))

        now = utc_now()
        cur = conn.execute(
            """
            INSERT INTO user_addresses (
                user_id, label, recipient_name, phone, postal_code, district,
                street, number, city, state, references_note, is_default,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                parsed["label"],
                parsed["recipient_name"],
                parsed["phone"],
                parsed["postal_code"],
                parsed["district"],
                parsed["street"],
                parsed["number"],
                parsed["city"],
                parsed["state"],
                parsed["references_note"],
                make_default,
                now,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM user_addresses WHERE id = ?", (cur.lastrowid,)).fetchone()
        return jsonify(
            {"address": _serialize_address(row), "addresses": _list_user_addresses(conn, user["id"])}
        ), 201
    finally:
        conn.close()


@checkout_bp.route("/api/addresses/<int:addr_id>", methods=["PUT"])
@require_auth
def update_address(addr_id: int):
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {"label", "recipient_name", "phone", "postal_code", "district", "street", "number", "city", "state", "references_note", "is_default"},
    )
    if field_err:
        return jsonify({"error": field_err}), 400
    conn = get_conn()
    try:
        user = _current_user(conn)
        existing = conn.execute(
            "SELECT * FROM user_addresses WHERE id = ? AND user_id = ?",
            (addr_id, user["id"]),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "Dirección no encontrada."}), 404

        parsed, err = _validate_address_payload(data, fallback_name=existing["recipient_name"])
        if err:
            return jsonify({"error": err}), 400

        make_default = 1 if parsed["is_default"] else int(existing["is_default"])
        if make_default:
            conn.execute(
                "UPDATE user_addresses SET is_default = 0 WHERE user_id = ? AND id != ?",
                (user["id"], addr_id),
            )

        conn.execute(
            """
            UPDATE user_addresses
               SET label = ?, recipient_name = ?, phone = ?, postal_code = ?,
                   district = ?, street = ?, number = ?, city = ?, state = ?,
                   references_note = ?, is_default = ?, updated_at = ?
             WHERE id = ? AND user_id = ?
            """,
            (
                parsed["label"],
                parsed["recipient_name"],
                parsed["phone"],
                parsed["postal_code"],
                parsed["district"],
                parsed["street"],
                parsed["number"],
                parsed["city"],
                parsed["state"],
                parsed["references_note"],
                make_default,
                utc_now(),
                addr_id,
                user["id"],
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM user_addresses WHERE id = ?", (addr_id,)).fetchone()
        return jsonify(
            {"address": _serialize_address(row), "addresses": _list_user_addresses(conn, user["id"])}
        )
    finally:
        conn.close()


@checkout_bp.route("/api/addresses/<int:addr_id>/default", methods=["POST"])
@require_auth
def set_default_address(addr_id: int):
    conn = get_conn()
    try:
        user = _current_user(conn)
        existing = conn.execute(
            "SELECT id FROM user_addresses WHERE id = ? AND user_id = ?",
            (addr_id, user["id"]),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "Dirección no encontrada."}), 404

        conn.execute("UPDATE user_addresses SET is_default = 0 WHERE user_id = ?", (user["id"],))
        conn.execute(
            "UPDATE user_addresses SET is_default = 1, updated_at = ? WHERE id = ? AND user_id = ?",
            (utc_now(), addr_id, user["id"]),
        )
        conn.commit()
        return jsonify({"addresses": _list_user_addresses(conn, user["id"])})
    finally:
        conn.close()


@checkout_bp.route("/api/addresses/<int:addr_id>", methods=["DELETE"])
@require_auth
def delete_address(addr_id: int):
    conn = get_conn()
    try:
        user = _current_user(conn)
        existing = conn.execute(
            "SELECT id, is_default FROM user_addresses WHERE id = ? AND user_id = ?",
            (addr_id, user["id"]),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "Dirección no encontrada."}), 404

        conn.execute("DELETE FROM user_addresses WHERE id = ? AND user_id = ?", (addr_id, user["id"]))
        if existing["is_default"]:
            newest = conn.execute(
                "SELECT id FROM user_addresses WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user["id"],),
            ).fetchone()
            if newest is not None:
                conn.execute("UPDATE user_addresses SET is_default = 1 WHERE id = ?", (newest["id"],))
        conn.commit()
        return jsonify({"ok": True, "addresses": _list_user_addresses(conn, user["id"])})
    finally:
        conn.close()


@checkout_bp.route("/api/orders/mine")
@require_auth
def my_orders():
    conn = get_conn()
    try:
        user = _current_user(conn)
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC, id DESC",
            (user["id"],),
        ).fetchall()
        try:
            changed, _ = order_wf._sync_tracking_for_orders(conn, rows, force=False)
            if changed:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC, id DESC",
                    (user["id"],),
                ).fetchall()
        except EnviaError as exc:
            print(f"[AVISO SYNC RASTREO MINE] {exc}")
        return jsonify({"orders": [_serialize_order(conn, r) for r in rows]})
    finally:
        conn.close()


@checkout_bp.route("/api/orders/<int:order_id>/claim", methods=["POST"])
@require_auth
def create_damage_claim(order_id: int):
    limited = _enforce_rate_limit("damage_claim", limit=6, window_seconds=900)
    if limited:
        return limited

    description = str(request.form.get("description") or "").strip()
    if len(description) < 15 or len(description) > 1500:
        return jsonify(
            {"error": "Describe el daño con al menos 15 caracteres (máx. 1500)."}
        ), 400

    photos = [f for f in request.files.getlist("photos") if f and f.filename]
    if not photos:
        return jsonify({"error": "Adjunta al menos 1 foto de evidencia del daño."}), 400
    if len(photos) > CLAIM_MAX_PHOTOS:
        return jsonify({"error": f"Puedes subir máximo {CLAIM_MAX_PHOTOS} fotos."}), 400

    conn = get_conn()
    saved_files: list[str] = []
    try:
        user = _current_user(conn)
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        if int(order["user_id"]) != int(user["id"]):
            return jsonify({"error": "No tienes permiso para reportar este pedido."}), 403
        if order["status"] not in ("enviado", "entregado"):
            return jsonify(
                {"error": "Solo puedes reportar daños en pedidos enviados o entregados."}
            ), 400

        existing = conn.execute(
            "SELECT id FROM damage_claims WHERE order_id = ?", (order_id,)
        ).fetchone()
        if existing is not None:
            return jsonify({"error": "Ya existe un reporte registrado para este pedido."}), 409

        keys = order.keys()
        delivered_at = order["delivered_at"] if "delivered_at" in keys else ""
        if order["status"] == "entregado" and delivered_at:
            try:
                deliv_dt = _parse_utc(delivered_at)
                if (datetime.now(timezone.utc) - deliv_dt).total_seconds() > CLAIM_WINDOW_HOURS * 3600:
                    return jsonify(
                        {
                            "error": f"El plazo de {CLAIM_WINDOW_HOURS} horas para reportar daños tras la entrega ha finalizado."
                        }
                    ), 400
            except ValueError:
                pass

        try:
            for photo in photos:
                saved_files.append(_save_compressed_claim_photo(photo))
        except ValueError as exc:
            for fn in saved_files:
                p = os.path.join(core.CLAIMS_DIR, fn)
                if os.path.isfile(p):
                    os.remove(p)
            return jsonify({"error": str(exc)}), 400

        now = utc_now()
        conn.execute(
            """
            INSERT INTO damage_claims (
                order_id, user_id, description, photos_json, status, admin_notes, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'en_revision', '', ?, ?)
            """,
            (order_id, user["id"], description, json.dumps(saved_files), now, now),
        )
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
        conn.commit()

        order_dict = dict(order)
        serialized = _serialize_order(conn, order)
        recipients = order_wf._get_owner_notification_emails(conn)
        _log_security_event("damage_claim_created", order_id=order_id, user_id=user["id"], photos=len(saved_files))
        order_wf._notify_owner_damage_claim_bg(
            recipients=recipients,
            order=order_dict,
            claim={"description": description, "photo_count": len(saved_files)},
            gallery_name=gallery_name,
            base_url=_resolve_app_base_url(),
        )
        return jsonify({"ok": True, "order": serialized}), 201
    except Exception:
        for fn in saved_files:
            p = os.path.join(core.CLAIMS_DIR, fn)
            if os.path.isfile(p):
                os.remove(p)
        raise
    finally:
        conn.close()


@checkout_bp.route("/api/orders/<int:order_id>/claim/photo/<filename>")
@require_auth
def get_damage_claim_photo(order_id: int, filename: str):
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        return jsonify({"error": "Archivo inválido."}), 400

    conn = get_conn()
    try:
        user = _current_user(conn)
        order = conn.execute("SELECT id, user_id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        is_manager = user["role"] in ("admin", "owner")
        if not is_manager and int(order["user_id"]) != int(user["id"]):
            return jsonify({"error": "No tienes permiso para ver esta evidencia."}), 403

        claim = conn.execute(
            "SELECT photos_json FROM damage_claims WHERE order_id = ?", (order_id,)
        ).fetchone()
        if claim is None:
            return jsonify({"error": "Reporte no encontrado."}), 404
        try:
            allowed_files = json.loads(claim["photos_json"] or "[]")
        except ValueError:
            allowed_files = []
        if filename not in allowed_files:
            return jsonify({"error": "Foto no encontrada en este reporte."}), 404
    finally:
        conn.close()

    base_real = os.path.realpath(core.CLAIMS_DIR)
    candidate = os.path.realpath(os.path.join(base_real, filename))
    if not candidate.startswith(base_real + os.sep) or not os.path.isfile(candidate):
        return jsonify({"error": "Archivo no encontrado."}), 404

    download = _parse_bool(request.args.get("download", "0"))
    resp = send_file(
        candidate,
        mimetype="image/jpeg",
        as_attachment=download,
        download_name=f"evidencia-pedido-{order_id}-{filename}" if download else None,
    )
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
