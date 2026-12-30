"""Rutas de gestión de obras, categorías, pedidos, envíos, promociones y usuarios admin."""

import csv
import io
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, jsonify, request, session
from PIL import Image, ImageOps
from werkzeug.security import generate_password_hash

import backend.core as core
from backend.core import (
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_IMAGE_FORMATS,
    ALLOWED_MIME_PREFIXES,
    VALID_ARTWORK_STATUSES,
    VALID_CLAIM_STATUSES,
    VALID_ORDER_STATUSES,
    VALID_ROLES,
    _check_allowed_fields,
    _clean_creation_year,
    _clean_email,
    _clean_meta_pixel_id,
    _clean_social_url,
    _clean_tiktok_pixel_id,
    _clean_username,
    _client_ip,
    _current_user,
    _enforce_rate_limit,
    _fmt_utc,
    _gross_up_artwork_price,
    _invalidate_pixel_cache,
    _log_security_event,
    _mask_email,
    _parse_bool,
    _parse_utc,
    _resolve_app_base_url,
    _resolve_media_path,
    _safe_remove_upload,
    _save_uploaded_image,
    _serialize_artist,
    _serialize_artwork,
    _serialize_order,
    _serialize_public_settings,
    _serialize_user,
    _verify_image_magic_bytes,
    require_roles,
)
from backend.data.catalog_seed import ARTIST_DEFAULT, CATEGORIES
from backend.data.db import (
    TRASH_RETENTION_DAYS,
    ensure_category,
    generate_certificate_folio,
    get_categories,
    get_categories_with_counts,
    get_conn,
    get_setting,
    get_settings,
    purge_expired_artworks,
    unique_slug,
    utc_now,
)
from backend.services.artwork_crop import detect_artwork_quad, parse_crop_corners
from backend.services.certificate_pdf import build_artwork_certificate_pdf
from backend.services.mailer import MailerError, is_email_configured, send_promo_artwork_email
from backend.services.marketing_pdf import (
    build_artwork_qr_sheet_pdf,
    build_business_card_pdf,
    build_display_stand_pdf,
    build_qr_png,
)
import backend.services.order_workflow as order_wf
from backend.services.shipping_envia import EnviaError, is_envia_configured

admin_bp = Blueprint("admin", __name__)


def _csv_safe_cell(value: str) -> str:
    text = str(value if value is not None else "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def _send_promo_artwork_bg(subs: list[dict], artwork: dict, gallery_name: str, base_url: str) -> None:
    def _runner():
        sent = 0
        for s in subs:
            try:
                send_promo_artwork_email(
                    to_email=s["email"],
                    full_name=s.get("full_name") or "",
                    artwork=artwork,
                    gallery_name=gallery_name,
                    base_url=base_url,
                    unsubscribe_token=s.get("unsubscribe_token") or "",
                )
                sent += 1
            except MailerError as exc:
                print(f"[AVISO PROMO] {_mask_email(s['email'])}: {exc}")
        _log_security_event("promo_artwork_notified", artwork_id=artwork.get("id"), sent=sent)

    threading.Thread(target=_runner, daemon=True).start()


@admin_bp.route("/api/manage/dashboard")
@require_roles("admin", "owner")
def manage_dashboard():
    conn = get_conn()
    try:
        purge_expired_artworks(conn, core.UPLOADS_DIR)
        stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total_artworks,
                SUM(CASE WHEN status = 'disponible' THEN 1 ELSE 0 END) AS available_count,
                SUM(CASE WHEN status = 'reservada' THEN 1 ELSE 0 END) AS reserved_count,
                SUM(CASE WHEN status = 'vendida' THEN 1 ELSE 0 END) AS sold_count,
                SUM(CASE WHEN status = 'exhibicion' THEN 1 ELSE 0 END) AS exhibition_count,
                COALESCE(SUM(CASE WHEN status = 'disponible' THEN price_mxn ELSE 0 END), 0) AS available_value,
                COALESCE(SUM(CASE WHEN status != 'exhibicion' THEN price_mxn ELSE 0 END), 0) AS catalog_value
            FROM artworks
            WHERE deleted_at = ''
            """
        ).fetchone()
        trashed_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM artworks WHERE deleted_at != ''"
        ).fetchone()["cnt"]
        order_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total_orders,
                SUM(CASE WHEN status = 'pendiente' THEN 1 ELSE 0 END) AS pending_orders,
                COALESCE(SUM(CASE WHEN status IN ('confirmado', 'enviado', 'entregado') THEN total_mxn ELSE 0 END), 0) AS confirmed_revenue
            FROM orders
            """
        ).fetchone()
        settings = get_settings(conn)
        return jsonify(
            {
                "metrics": {
                    "total_artworks": int(stats["total_artworks"] or 0),
                    "available_count": int(stats["available_count"] or 0),
                    "reserved_count": int(stats["reserved_count"] or 0),
                    "sold_count": int(stats["sold_count"] or 0),
                    "exhibition_count": int(stats["exhibition_count"] or 0),
                    "trashed_count": int(trashed_count or 0),
                    "available_value": float(stats["available_value"] or 0),
                    "catalog_value": float(stats["catalog_value"] or 0),
                    "total_orders": int(order_stats["total_orders"] or 0),
                    "pending_orders": int(order_stats["pending_orders"] or 0),
                    "confirmed_revenue": float(order_stats["confirmed_revenue"] or 0),
                },
                "settings": _serialize_public_settings(settings, include_origin=True),
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/detect-crop", methods=["POST"])
@require_roles("admin", "owner")
def detect_artwork_crop():
    limited = _enforce_rate_limit(
        "manage_detect_crop",
        limit=15,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    image_file = request.files.get("image")
    if image_file is None or not image_file.filename:
        return jsonify({"error": "Debes adjuntar una imagen de la obra."}), 400

    ext = os.path.splitext(image_file.filename or "")[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return jsonify({"error": "Formato de imagen no válido. Usa JPG, PNG o WebP."}), 400

    declared_mime = (image_file.mimetype or "").strip().lower()
    if declared_mime and declared_mime not in ALLOWED_MIME_PREFIXES:
        return jsonify({"error": "El tipo MIME del archivo no corresponde a una imagen válida."}), 400

    try:
        _verify_image_magic_bytes(image_file.stream, ext)
        image_file.stream.seek(0)
        with Image.open(image_file.stream) as probe:
            if (probe.format or "").upper() not in ALLOWED_IMAGE_FORMATS:
                raise ValueError("Formato de imagen real no permitido.")
            probe.verify()
        image_file.stream.seek(0)
        with Image.open(image_file.stream) as im:
            im = ImageOps.exif_transpose(im)
            result = detect_artwork_quad(im)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        return jsonify({"error": "No fue posible analizar la imagen."}), 400

    return jsonify(result)


@admin_bp.route("/api/manage/artworks", methods=["POST"])
@require_roles("admin", "owner")
def create_artwork():
    limited = _enforce_rate_limit(
        "manage_art_create",
        limit=20,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited
    is_multipart = request.content_type and "multipart/form-data" in request.content_type
    data = request.form if is_multipart else (request.get_json(silent=True) or {})
    field_err = _check_allowed_fields(
        dict(data),
        {
            "title",
            "artist",
            "dimensions",
            "category",
            "technique",
            "creation_year",
            "description",
            "price_mxn",
            "status",
            "featured",
            "auto_crop",
            "crop_corners",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400

    title = str(data.get("title", "")).strip()
    artist = str(data.get("artist", ARTIST_DEFAULT)).strip() or ARTIST_DEFAULT
    dimensions = str(data.get("dimensions", "")).strip()
    category = str(data.get("category", CATEGORIES[0])).strip()
    technique = str(data.get("technique", "")).strip()
    description = str(data.get("description", "")).strip()
    status = str(data.get("status", "disponible")).strip()
    featured = 1 if _parse_bool(data.get("featured", False)) else 0

    if len(title) > 160 or len(artist) > 120 or len(dimensions) > 120 or len(category) > 60 or len(technique) > 120 or len(description) > 3000:
        return jsonify({"error": "Uno o más campos exceden la longitud máxima permitida."}), 400

    try:
        creation_year = _clean_creation_year(data.get("creation_year", ""))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not title or not dimensions or not technique:
        return jsonify({"error": "Título, dimensiones y técnica son obligatorios."}), 400
    if status not in VALID_ARTWORK_STATUSES:
        return jsonify({"error": "Estado de obra inválido."}), 400
    try:
        raw_price = data.get("price_mxn", 0)
        if status == "exhibicion" and (raw_price is None or str(raw_price).strip() == ""):
            price_mxn = 0.0
        else:
            price_mxn = round(float(raw_price), 2)
        if price_mxn < 0:
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({"error": "Precio inválido."}), 400

    image_file = request.files.get("image")
    if image_file is None or not image_file.filename:
        return jsonify({"error": "Debes adjuntar una imagen de la obra."}), 400

    auto_crop = _parse_bool(data.get("auto_crop", "true"))
    raw_corners = data.get("crop_corners", "")
    crop_corners = None
    if raw_corners not in (None, ""):
        crop_corners = parse_crop_corners(raw_corners)
        if crop_corners is None:
            return jsonify({"error": "Las esquinas de recorte no son válidas."}), 400

    try:
        saved_filename = _save_uploaded_image(
            image_file, auto_crop=auto_crop, crop_corners=crop_corners
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    vip_until = ""

    conn = get_conn()
    try:
        cat_name = ensure_category(conn, category or CATEGORIES[0])
        max_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) AS m FROM artworks").fetchone()["m"]
        slug = unique_slug(conn, title)
        now = utc_now()
        cur = conn.execute(
            """
            INSERT INTO artworks (
                slug, title, artist, dimensions, category, technique, creation_year, description,
                price_mxn, status, featured, image_source, image_filename,
                display_order, vip_until, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'uploads', ?, ?, ?, ?, ?)
            """,
            (
                slug,
                title,
                artist,
                dimensions,
                cat_name,
                technique,
                creation_year,
                description,
                price_mxn,
                status,
                featured,
                saved_filename,
                int(max_order) + 1,
                vip_until,
                now,
                now,
            ),
        )
        folio = generate_certificate_folio(conn, cur.lastrowid)
        conn.execute(
            "UPDATE artworks SET certificate_folio = ? WHERE id = ?",
            (folio, cur.lastrowid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM artworks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return jsonify(
            {
                "artwork": _serialize_artwork(row, include_folio=True, settings=get_settings(conn)),
                "categories": get_categories(conn),
            }
        ), 201
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/<int:artwork_id>", methods=["PUT"])
@require_roles("admin", "owner")
def update_artwork(artwork_id: int):
    limited = _enforce_rate_limit(
        "manage_art_update",
        limit=30,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited
    is_multipart = request.content_type and "multipart/form-data" in request.content_type
    data = request.form if is_multipart else (request.get_json(silent=True) or {})
    field_err = _check_allowed_fields(
        dict(data),
        {
            "title",
            "artist",
            "dimensions",
            "category",
            "technique",
            "creation_year",
            "description",
            "price_mxn",
            "status",
            "featured",
            "auto_crop",
            "crop_corners",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400

    conn = get_conn()
    try:
        existing = conn.execute("SELECT * FROM artworks WHERE id = ? AND deleted_at = ''", (artwork_id,)).fetchone()
        if existing is None:
            return jsonify({"error": "Obra no encontrada."}), 404

        title = str(data.get("title", existing["title"])).strip()
        artist = str(data.get("artist", existing["artist"])).strip() or ARTIST_DEFAULT
        dimensions = str(data.get("dimensions", existing["dimensions"])).strip()
        category = str(data.get("category", existing["category"])).strip()
        technique = str(data.get("technique", existing["technique"])).strip()
        description = str(data.get("description", existing["description"])).strip()
        status = str(data.get("status", existing["status"])).strip()
        if len(title) > 160 or len(artist) > 120 or len(dimensions) > 120 or len(category) > 60 or len(technique) > 120 or len(description) > 3000:
            return jsonify({"error": "Uno o más campos exceden la longitud máxima permitida."}), 400
        featured = (
            (1 if _parse_bool(data["featured"]) else 0)
            if "featured" in data
            else existing["featured"]
        )
        try:
            if "creation_year" in data:
                creation_year = _clean_creation_year(data.get("creation_year", ""))
            else:
                creation_year = existing["creation_year"] or ""
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        if not title or not dimensions or not technique:
            return jsonify({"error": "Título, dimensiones y técnica son obligatorios."}), 400
        if status not in VALID_ARTWORK_STATUSES:
            return jsonify({"error": "Estado de obra inválido."}), 400
        try:
            raw_price = data.get("price_mxn", existing["price_mxn"])
            if status == "exhibicion" and (raw_price is None or str(raw_price).strip() == ""):
                price_mxn = 0.0
            else:
                price_mxn = round(float(raw_price), 2)
            if price_mxn < 0:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify({"error": "Precio inválido."}), 400

        image_source = existing["image_source"]
        image_filename = existing["image_filename"]
        old_upload_name = None

        image_file = request.files.get("image") if is_multipart else None
        if image_file and image_file.filename:
            auto_crop = _parse_bool(data.get("auto_crop", "true"))
            raw_corners = data.get("crop_corners", "")
            crop_corners = None
            if raw_corners not in (None, ""):
                crop_corners = parse_crop_corners(raw_corners)
                if crop_corners is None:
                    return jsonify({"error": "Las esquinas de recorte no son válidas."}), 400
            try:
                saved = _save_uploaded_image(
                    image_file, auto_crop=auto_crop, crop_corners=crop_corners
                )
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            if image_source == "uploads":
                old_upload_name = image_filename
            image_source = "uploads"
            image_filename = saved

        cat_name = ensure_category(conn, category or existing["category"])
        conn.execute(
            """
            UPDATE artworks
               SET title = ?, artist = ?, dimensions = ?, category = ?, technique = ?,
                   creation_year = ?, description = ?, price_mxn = ?, status = ?, featured = ?,
                   image_source = ?, image_filename = ?, vip_until = '', updated_at = ?
             WHERE id = ?
            """,
            (
                title,
                artist,
                dimensions,
                cat_name,
                technique,
                creation_year,
                description,
                price_mxn,
                status,
                featured,
                image_source,
                image_filename,
                utc_now(),
                artwork_id,
            ),
        )
        conn.commit()

        if old_upload_name:
            _safe_remove_upload(old_upload_name)

        row = conn.execute("SELECT * FROM artworks WHERE id = ?", (artwork_id,)).fetchone()
        return jsonify(
            {
                "artwork": _serialize_artwork(row, include_folio=True, settings=get_settings(conn)),
                "categories": get_categories(conn),
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/<int:artwork_id>/certificate.pdf")
@require_roles("admin", "owner")
def download_artwork_certificate_pdf(artwork_id: int):
    limited = _enforce_rate_limit(
        "manage_cert_pdf",
        limit=30,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    raw_order_id = request.args.get("order_id", "").strip()
    inline_mode = request.args.get("inline", "").strip() in ("1", "true")

    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM artworks WHERE id = ? AND deleted_at = ''", (artwork_id,)).fetchone()
        if row is None:
            return jsonify({"error": "Obra no encontrada."}), 404

        folio = (row["certificate_folio"] or "").strip()
        if not folio:
            folio = generate_certificate_folio(conn, artwork_id)
            conn.execute(
                "UPDATE artworks SET certificate_folio = ? WHERE id = ?",
                (folio, artwork_id),
            )
            conn.commit()

        order_context = None
        if raw_order_id:
            if not raw_order_id.isdigit():
                return jsonify({"error": "Identificador de pedido inválido."}), 400
            order_id = int(raw_order_id)
            ord_row = conn.execute(
                """
                SELECT o.id, o.order_code, o.customer_name, o.created_at
                  FROM orders o
                  JOIN order_items oi ON oi.order_id = o.id
                 WHERE o.id = ? AND oi.artwork_id = ?
                 LIMIT 1
                """,
                (order_id, artwork_id),
            ).fetchone()
            if ord_row is None:
                return jsonify({"error": "La obra no pertenece al pedido indicado."}), 400
            order_context = {
                "order_code": ord_row["order_code"],
                "customer_name": ord_row["customer_name"],
                "created_at": ord_row["created_at"],
            }

        settings = get_settings(conn)
        image_path = _resolve_media_path(row["image_source"], row["image_filename"])
        slug = (row["slug"] or f"obra-{artwork_id}").strip()
        base_url = _resolve_app_base_url()
        public_url = f"{base_url}/obra/{slug}" if row["slug"] else f"{base_url}/"

        artwork_dict = dict(row)
        artwork_dict["certificate_folio"] = folio

        pdf_bytes = build_artwork_certificate_pdf(
            artwork=artwork_dict,
            settings=settings,
            image_path=image_path,
            public_url=public_url,
            order_context=order_context,
        )

        safe_folio = re.sub(r"[^A-Za-z0-9-]+", "", folio) or f"obra-{artwork_id}"
        safe_slug = re.sub(r"[^a-zA-Z0-9-]+", "-", slug).strip("-")[:50] or f"obra-{artwork_id}"
        filename = f"Certificado-{safe_folio}-{safe_slug}.pdf"
        disposition = "inline" if inline_mode else "attachment"

        _log_security_event(
            "certificate_pdf_generated",
            user_id=session.get("user_id"),
            artwork_id=artwork_id,
            folio=folio,
            order_id=raw_order_id or "-",
        )

        resp = Response(pdf_bytes, mimetype="application/pdf")
        resp.headers["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        resp.headers["Cache-Control"] = "no-store"
        return resp
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/trash")
@require_roles("admin", "owner")
def list_trashed_artworks():
    conn = get_conn()
    try:
        purge_expired_artworks(conn, core.UPLOADS_DIR)
        rows = conn.execute(
            "SELECT * FROM artworks WHERE deleted_at != '' ORDER BY deleted_at DESC, id DESC"
        ).fetchall()
        now_dt = datetime.now(timezone.utc)
        settings = get_settings(conn)
        items = []
        for r in rows:
            item = _serialize_artwork(r, include_folio=True, settings=settings)
            deleted_dt = _parse_utc(r["deleted_at"])
            expires_dt = deleted_dt + timedelta(days=TRASH_RETENTION_DAYS)
            rem_secs = max(0.0, (expires_dt - now_dt).total_seconds())
            days_remaining = max(1, min(TRASH_RETENTION_DAYS, int((rem_secs + 86399) // 86400)))
            item["deleted_at"] = r["deleted_at"]
            item["expires_at"] = _fmt_utc(expires_dt)
            item["days_remaining"] = days_remaining
            items.append(item)
        return jsonify({"artworks": items, "retention_days": TRASH_RETENTION_DAYS})
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/<int:artwork_id>", methods=["DELETE"])
@require_roles("admin", "owner")
def delete_artwork(artwork_id: int):
    conn = get_conn()
    try:
        purge_expired_artworks(conn, core.UPLOADS_DIR)
        existing = conn.execute(
            "SELECT id, title FROM artworks WHERE id = ? AND deleted_at = ''",
            (artwork_id,),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "Obra no encontrada."}), 404
        now = utc_now()
        conn.execute(
            "UPDATE artworks SET deleted_at = ?, updated_at = ? WHERE id = ?",
            (now, now, artwork_id),
        )
        conn.commit()
        _log_security_event(
            "artwork_trashed",
            user_id=session.get("user_id"),
            artwork_id=artwork_id,
        )
        return jsonify(
            {
                "ok": True,
                "retention_days": TRASH_RETENTION_DAYS,
                "deleted_at": now,
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/<int:artwork_id>/restore", methods=["POST"])
@require_roles("admin", "owner")
def restore_artwork(artwork_id: int):
    conn = get_conn()
    try:
        purge_expired_artworks(conn, core.UPLOADS_DIR)
        existing = conn.execute(
            "SELECT * FROM artworks WHERE id = ? AND deleted_at != ''",
            (artwork_id,),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "La obra no está en la papelera o ya expiró."}), 404
        ensure_category(conn, existing["category"])
        conn.execute(
            "UPDATE artworks SET deleted_at = '', updated_at = ? WHERE id = ?",
            (utc_now(), artwork_id),
        )
        conn.commit()
        _log_security_event(
            "artwork_restored",
            user_id=session.get("user_id"),
            artwork_id=artwork_id,
        )
        restored = conn.execute("SELECT * FROM artworks WHERE id = ?", (artwork_id,)).fetchone()
        return jsonify(
            {
                "ok": True,
                "artwork": _serialize_artwork(restored, include_folio=True, settings=get_settings(conn)),
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/artworks/<int:artwork_id>/permanent", methods=["DELETE"])
@require_roles("admin", "owner")
def delete_artwork_permanent(artwork_id: int):
    conn = get_conn()
    try:
        existing = conn.execute(
            "SELECT id, image_source, image_filename FROM artworks WHERE id = ? AND deleted_at != ''",
            (artwork_id,),
        ).fetchone()
        if existing is None:
            return jsonify({"error": "La obra no está en la papelera."}), 404
        conn.execute("DELETE FROM artworks WHERE id = ?", (artwork_id,))
        conn.commit()

        if existing["image_source"] == "uploads" and existing["image_filename"]:
            _safe_remove_upload(existing["image_filename"])
        _log_security_event(
            "artwork_deleted_permanent",
            user_id=session.get("user_id"),
            artwork_id=artwork_id,
        )
        return jsonify({"ok": True})
    finally:
        conn.close()


@admin_bp.route("/api/manage/categories")
@require_roles("admin", "owner")
def manage_list_categories():
    conn = get_conn()
    try:
        return jsonify({"categories": get_categories_with_counts(conn)})
    finally:
        conn.close()


@admin_bp.route("/api/manage/categories", methods=["POST"])
@require_roles("admin", "owner")
def manage_create_category():
    data = request.get_json(silent=True) or {}
    name = re.sub(r"\s+", " ", str(data.get("name") or "").strip())
    if len(name) < 2 or len(name) > 60:
        return jsonify({"error": "El nombre de la categoría debe tener entre 2 y 60 caracteres."}), 400

    conn = get_conn()
    try:
        exists = conn.execute(
            "SELECT id FROM categories WHERE LOWER(name) = LOWER(?)", (name,)
        ).fetchone()
        if exists is not None:
            return jsonify({"error": "Esa categoría ya existe."}), 409

        max_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) AS m FROM categories").fetchone()["m"]
        cur = conn.execute(
            "INSERT INTO categories (name, display_order, created_at) VALUES (?, ?, ?)",
            (name, int(max_order) + 1, utc_now()),
        )
        conn.commit()
        cats = get_categories_with_counts(conn)
        created = next((c for c in cats if c["id"] == cur.lastrowid), None)
        return jsonify({"category": created, "categories": cats}), 201
    finally:
        conn.close()


@admin_bp.route("/api/manage/categories/<int:cat_id>", methods=["DELETE"])
@require_roles("admin", "owner")
def manage_delete_category(cat_id: int):
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, name FROM categories WHERE id = ?", (cat_id,)).fetchone()
        if row is None:
            return jsonify({"error": "Categoría no encontrada."}), 404

        in_use = conn.execute(
            "SELECT COUNT(*) AS cnt FROM artworks WHERE LOWER(category) = LOWER(?) AND deleted_at = ''",
            (row["name"],),
        ).fetchone()["cnt"]
        if in_use > 0:
            return jsonify(
                {"error": f"No puedes eliminar “{row['name']}” porque tiene {in_use} obra(s) asignada(s)."}
            ), 409

        total = conn.execute("SELECT COUNT(*) AS cnt FROM categories").fetchone()["cnt"]
        if total <= 1:
            return jsonify({"error": "Debe permanecer al menos una categoría en la galería."}), 400

        conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
        conn.commit()
        return jsonify({"ok": True, "categories": get_categories_with_counts(conn)})
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders")
@require_roles("admin", "owner")
def manage_orders():
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC, id DESC").fetchall()
        try:
            changed, _ = order_wf._sync_tracking_for_orders(conn, rows, force=False)
            if changed:
                rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC, id DESC").fetchall()
        except EnviaError as exc:
            print(f"[AVISO SYNC RASTREO MANAGE] {exc}")
        return jsonify({"orders": [_serialize_order(conn, r) for r in rows]})
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders/<int:order_id>", methods=["PATCH"])
@require_roles("admin", "owner")
def update_order_status(order_id: int):
    data = request.get_json(silent=True) or {}
    new_status = str(data.get("status", "")).strip()
    if new_status not in VALID_ORDER_STATUSES:
        return jsonify({"error": "Estado de pedido inválido."}), 400

    conn = get_conn()
    try:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404

        now = utc_now()
        if new_status == "entregado":
            keys = order.keys()
            existing_deliv = order["delivered_at"] if "delivered_at" in keys else ""
            if not existing_deliv:
                conn.execute(
                    "UPDATE orders SET status = ?, delivered_at = ? WHERE id = ?",
                    (new_status, now, order_id),
                )
            else:
                conn.execute("UPDATE orders SET status = ? WHERE id = ?", (new_status, order_id))
        else:
            conn.execute("UPDATE orders SET status = ? WHERE id = ?", (new_status, order_id))

        items = conn.execute(
            "SELECT artwork_id FROM order_items WHERE order_id = ? AND artwork_id IS NOT NULL",
            (order_id,),
        ).fetchall()
        artwork_ids = [r["artwork_id"] for r in items]

        if artwork_ids:
            placeholders = ",".join("?" for _ in artwork_ids)
            if new_status in ("confirmado", "enviado", "entregado"):
                conn.execute(
                    f"UPDATE artworks SET status = 'vendida', updated_at = ? WHERE id IN ({placeholders})",
                    [now, *artwork_ids],
                )
            elif new_status == "cancelado":
                conn.execute(
                    f"UPDATE artworks SET status = 'disponible', updated_at = ? WHERE id IN ({placeholders})",
                    [now, *artwork_ids],
                )
            elif new_status == "pendiente":
                conn.execute(
                    f"UPDATE artworks SET status = 'reservada', updated_at = ? WHERE id IN ({placeholders})",
                    [now, *artwork_ids],
                )

        conn.commit()
        label_cancelled = False
        label_cancel_warning = ""
        if new_status == "cancelado" and is_envia_configured():
            keys = order.keys()
            cur_label_status = order["label_status"] if "label_status" in keys else ""
            if order["label_url"] and order["tracking_number"] and cur_label_status != "cancelada":
                try:
                    order_wf._cancel_label_for_order(conn, order_id)
                    label_cancelled = True
                except EnviaError as exc:
                    label_cancel_warning = str(exc)
                    conn.execute(
                        "UPDATE orders SET label_error = ? WHERE id = ?",
                        (f"No se pudo anular guía automáticamente: {exc}"[:240], order_id),
                    )
                    conn.commit()

        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        payload = {"order": _serialize_order(conn, updated)}
        if label_cancelled:
            payload["label_cancelled"] = True
        if label_cancel_warning:
            payload["label_cancel_warning"] = label_cancel_warning
        return jsonify(payload)
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders/<int:order_id>/claim", methods=["PATCH"])
@require_roles("admin", "owner")
def manage_update_damage_claim(order_id: int):
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"status", "admin_notes"})
    if field_err:
        return jsonify({"error": field_err}), 400
    status = str(data.get("status") or "").strip()
    if status not in VALID_CLAIM_STATUSES:
        return jsonify({"error": "Estado de reporte inválido."}), 400
    admin_notes = str(data.get("admin_notes") or "").strip()[:1000]

    conn = get_conn()
    try:
        claim = conn.execute(
            "SELECT id FROM damage_claims WHERE order_id = ?", (order_id,)
        ).fetchone()
        if claim is None:
            return jsonify({"error": "Este pedido no tiene un reporte de daño."}), 404
        conn.execute(
            "UPDATE damage_claims SET status = ?, admin_notes = ?, updated_at = ? WHERE order_id = ?",
            (status, admin_notes, utc_now(), order_id),
        )
        conn.commit()
        updated_order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        _log_security_event(
            "damage_claim_updated",
            order_id=order_id,
            status=status,
            admin_id=session.get("user_id"),
        )
        return jsonify({"ok": True, "order": _serialize_order(conn, updated_order)})
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders/<int:order_id>/generate-label", methods=["POST"])
@require_roles("admin", "owner")
def manage_generate_label(order_id: int):
    conn = get_conn()
    try:
        try:
            order_data, label_info, already = order_wf._generate_label_for_order(conn, order_id, mark_shipped=True)
        except LookupError as exc:
            return jsonify({"error": str(exc)}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except EnviaError as exc:
            conn.execute(
                "UPDATE orders SET label_status = 'error', label_error = ? WHERE id = ?",
                (str(exc)[:240], order_id),
            )
            conn.commit()
            return jsonify({"error": str(exc)}), 502

        if already:
            return jsonify({"order": order_data, "already_generated": True})
        return jsonify({"order": order_data, "label": label_info})
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders/<int:order_id>/cancel-label", methods=["POST"])
@require_roles("admin", "owner")
def manage_cancel_label(order_id: int):
    conn = get_conn()
    try:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        try:
            res = order_wf._cancel_label_for_order(conn, order_id)
        except EnviaError as exc:
            conn.execute(
                "UPDATE orders SET label_error = ? WHERE id = ?",
                (f"No se pudo anular guía: {exc}"[:240], order_id),
            )
            conn.commit()
            return jsonify({"error": str(exc)}), 502
        if res.get("skipped"):
            return jsonify({"error": "Este pedido no tiene una guía activa para cancelar."}), 400
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return jsonify({"order": _serialize_order(conn, updated), "cancel_result": res})
    finally:
        conn.close()


@admin_bp.route("/api/manage/orders/<int:order_id>/sync-tracking", methods=["POST"])
@require_roles("admin", "owner")
def manage_sync_order_tracking(order_id: int):
    if not is_envia_configured():
        return jsonify({"error": "Envia.com no está configurado en el servidor."}), 503
    conn = get_conn()
    try:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        keys = order.keys()
        tn = str(order["tracking_number"] or "").strip() if "tracking_number" in keys else ""
        lst = str(order["label_status"] or "").strip() if "label_status" in keys else ""
        if not tn or lst == "cancelada":
            return jsonify({"error": "Este pedido no tiene una guía activa para rastrear."}), 400
        try:
            _, info_map = order_wf._sync_tracking_for_orders(conn, [order], force=True)
        except EnviaError as exc:
            return jsonify({"error": str(exc)}), 502
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return jsonify(
            {
                "ok": True,
                "order": _serialize_order(conn, updated),
                "tracking": info_map.get(order_id) or {},
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/settings", methods=["PUT"])
@require_roles("admin", "owner")
def update_settings():
    data = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        updates = {}
        if "gallery_name" in data:
            name = str(data["gallery_name"]).strip()
            if not name:
                return jsonify({"error": "El nombre de la galería no puede estar vacío."}), 400
            updates["gallery_name"] = name[:80]
        if "gallery_tagline" in data:
            updates["gallery_tagline"] = str(data["gallery_tagline"]).strip()[:120]
        if "require_login" in data:
            updates["require_login"] = "true" if _parse_bool(data["require_login"]) else "false"
        if "require_email_verification" in data:
            updates["require_email_verification"] = (
                "true" if _parse_bool(data["require_email_verification"]) else "false"
            )
        if "artist_name" in data:
            updates["artist_name"] = str(data["artist_name"]).strip()[:80] or ARTIST_DEFAULT
        if "artist_subtitle" in data:
            updates["artist_subtitle"] = str(data["artist_subtitle"]).strip()[:140]
        if "artist_location" in data:
            updates["artist_location"] = str(data["artist_location"]).strip()[:100]
        if "artist_quote" in data:
            updates["artist_quote"] = str(data["artist_quote"]).strip()[:240]
        if "artist_bio" in data:
            updates["artist_bio"] = str(data["artist_bio"]).strip()[:1500]
        for social_key in ("social_facebook", "social_tiktok", "social_youtube"):
            if social_key in data:
                try:
                    updates[social_key] = _clean_social_url(data[social_key])
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400
        if "meta_pixel_id" in data:
            try:
                updates["meta_pixel_id"] = _clean_meta_pixel_id(data["meta_pixel_id"])
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        if "tiktok_pixel_id" in data:
            try:
                updates["tiktok_pixel_id"] = _clean_tiktok_pixel_id(data["tiktok_pixel_id"])
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        if "shipping_insured_default" in data:
            updates["shipping_insured_default"] = (
                "true" if _parse_bool(data["shipping_insured_default"]) else "false"
            )
        if "auto_generate_label" in data:
            updates["auto_generate_label"] = (
                "true" if _parse_bool(data["auto_generate_label"]) else "false"
            )
        if "mp_fee_pass_through" in data:
            updates["mp_fee_pass_through"] = (
                "true" if _parse_bool(data["mp_fee_pass_through"]) else "false"
            )
        for fee_key, lo, hi, label in (
            ("mp_fee_percent", 0.0, 30.0, "El porcentaje de comisión de Mercado Pago"),
            ("mp_fee_fixed_mxn", 0.0, 500.0, "La cuota fija de Mercado Pago"),
            ("mp_fee_iva_percent", 0.0, 30.0, "El IVA de la comisión"),
        ):
            if fee_key in data:
                try:
                    val = round(float(data[fee_key]), 2)
                    if not (lo <= val <= hi):
                        raise ValueError()
                    updates[fee_key] = f"{val:.2f}"
                except (TypeError, ValueError):
                    return jsonify({"error": f"{label} debe estar entre {lo:g} y {hi:g}."}), 400
        if any(k.startswith("mp_fee_") for k in updates):
            order_wf._QUOTE_CACHE.clear()
        origin_keys = {
            "origin_name": 80,
            "origin_phone": 20,
            "origin_street": 100,
            "origin_number": 20,
            "origin_district": 80,
            "origin_postal_code": 10,
            "origin_city": 80,
            "origin_state": 4,
        }
        for key, max_len in origin_keys.items():
            if key in data:
                val = str(data[key]).strip()[:max_len]
                if key == "origin_postal_code":
                    val = re.sub(r"\D", "", val)[:5]
                elif key == "origin_state":
                    val = val.upper()[:4]
                updates[key] = val
        if "shipping_flat_mxn" in data:
            try:
                ship = round(float(data["shipping_flat_mxn"]), 2)
                if ship < 0:
                    raise ValueError()
                updates["shipping_flat_mxn"] = str(ship)
            except (TypeError, ValueError):
                return jsonify({"error": "Costo de envío inválido."}), 400
        if "contact_email" in data:
            email = str(data["contact_email"]).strip().lower()
            if email and not _clean_email(email):
                return jsonify({"error": "Correo de contacto inválido."}), 400
            updates["contact_email"] = email

        for key, value in updates.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        conn.commit()
        _invalidate_pixel_cache()
        settings = get_settings(conn)
        return jsonify({"settings": _serialize_public_settings(settings, include_origin=True)})
    finally:
        conn.close()


@admin_bp.route("/api/manage/promotions")
@admin_bp.route("/api/manage/vip")
@require_roles("admin", "owner")
def manage_list_promotions():
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, email, full_name, source, is_active, created_at, updated_at "
            "FROM vip_subscribers ORDER BY is_active DESC, created_at DESC, id DESC"
        ).fetchall()
        subs = [
            {
                "id": int(r["id"]),
                "email": r["email"],
                "full_name": r["full_name"] or "",
                "source": r["source"] or "cuenta",
                "is_active": bool(r["is_active"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
        active_count = sum(1 for s in subs if s["is_active"])
        return jsonify(
            {
                "subscribers": subs,
                "active_count": active_count,
                "total_count": len(subs),
            }
        )
    finally:
        conn.close()


@admin_bp.route("/api/manage/promotions/export.csv")
@admin_bp.route("/api/manage/vip/export.csv")
@require_roles("admin", "owner")
def manage_export_promotions_csv():
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT email, full_name, source, is_active, created_at "
            "FROM vip_subscribers ORDER BY created_at DESC, id DESC"
        ).fetchall()
    finally:
        conn.close()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["correo", "nombre", "origen", "activo", "fecha"])
    for r in rows:
        writer.writerow(
            [
                _csv_safe_cell(r["email"]),
                _csv_safe_cell(r["full_name"]),
                _csv_safe_cell(r["source"]),
                "si" if r["is_active"] else "no",
                _csv_safe_cell(r["created_at"]),
            ]
        )
    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    resp = Response(csv_bytes, mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = 'attachment; filename="promociones-galeria-galan.csv"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@admin_bp.route("/api/manage/promotions/notify-artwork/<int:artwork_id>", methods=["POST"])
@admin_bp.route("/api/manage/vip/notify-artwork/<int:artwork_id>", methods=["POST"])
@require_roles("admin", "owner")
def manage_notify_promo_artwork(artwork_id: int):
    if not is_email_configured():
        return jsonify(
            {"error": "El envío de correo SMTP no está configurado en el servidor."}
        ), 503
    conn = get_conn()
    try:
        art = conn.execute(
            "SELECT * FROM artworks WHERE id = ? AND deleted_at = ''", (artwork_id,)
        ).fetchone()
        if art is None:
            return jsonify({"error": "Obra no encontrada."}), 404
        subs = conn.execute(
            "SELECT email, full_name, unsubscribe_token FROM vip_subscribers WHERE is_active = 1"
        ).fetchall()
        if not subs:
            return jsonify({"error": "Aún no hay suscriptores activos de promociones."}), 400
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
        settings = get_settings(conn)
        sub_list = [dict(s) for s in subs]
        art_dict = dict(art)
        if art_dict.get("status") != "exhibicion":
            art_dict["price_mxn"] = _gross_up_artwork_price(float(art_dict["price_mxn"]), settings)
    finally:
        conn.close()

    _send_promo_artwork_bg(sub_list, art_dict, gallery_name, _resolve_app_base_url())
    return jsonify({"ok": True, "queued": len(sub_list)})


@admin_bp.route("/api/manage/promotions/<int:sub_id>", methods=["DELETE"])
@admin_bp.route("/api/manage/vip/<int:sub_id>", methods=["DELETE"])
@require_roles("admin", "owner")
def manage_delete_promotion(sub_id: int):
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, email FROM vip_subscribers WHERE id = ?", (sub_id,)).fetchone()
        if row is None:
            return jsonify({"error": "Suscriptor no encontrado."}), 404
        conn.execute("DELETE FROM vip_subscribers WHERE id = ?", (sub_id,))
        conn.execute(
            "UPDATE users SET marketing_opt_in = 0 WHERE LOWER(email) = LOWER(?)",
            (row["email"],),
        )
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@admin_bp.route("/api/manage/artist-photo", methods=["POST"])
@require_roles("admin", "owner")
def upload_artist_photo():
    limited = _enforce_rate_limit(
        "manage_artist_photo",
        limit=10,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited
    image_file = request.files.get("photo") or request.files.get("image")
    if image_file is None or not image_file.filename:
        return jsonify({"error": "Selecciona una imagen para el retrato del artista."}), 400

    try:
        saved_filename = _save_uploaded_image(image_file, auto_crop=False)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    conn = get_conn()
    try:
        old_filename = get_setting(conn, "artist_photo", "").strip()
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('artist_photo', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (saved_filename,),
        )
        conn.commit()
        if old_filename and old_filename != saved_filename:
            _safe_remove_upload(old_filename)
        settings = get_settings(conn)
        return jsonify({"artist": _serialize_artist(settings)})
    finally:
        conn.close()


@admin_bp.route("/api/admin/users")
@require_roles("admin")
def list_users():
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, created_at "
            "FROM users ORDER BY CASE role WHEN 'admin' THEN 1 WHEN 'owner' THEN 2 ELSE 3 END, id ASC"
        ).fetchall()
        return jsonify({"users": [_serialize_user(r) for r in rows]})
    finally:
        conn.close()


@admin_bp.route("/api/admin/users", methods=["POST"])
@require_roles("admin")
def create_user():
    limited = _enforce_rate_limit(
        "admin_user_create",
        limit=15,
        window_seconds=300,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"username", "email", "full_name", "role", "password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    username = str(data.get("username", "")).strip().lower()
    email = str(data.get("email", "")).strip().lower()
    full_name = str(data.get("full_name", "")).strip()
    role = str(data.get("role", "cliente")).strip()
    password = str(data.get("password", ""))

    if not _clean_username(username):
        return jsonify({"error": "Usuario inválido (3-32 caracteres)."}), 400
    if not _clean_email(email):
        return jsonify({"error": "Correo inválido."}), 400
    if len(full_name) < 2 or len(full_name) > 80:
        return jsonify({"error": "Ingresa un nombre completo válido (2-80 caracteres)."}), 400
    if role not in VALID_ROLES:
        return jsonify({"error": "Rol inválido."}), 400
    if len(password) < 8:
        return jsonify({"error": "La contraseña debe tener al menos 8 caracteres."}), 400

    conn = get_conn()
    try:
        exists = conn.execute(
            "SELECT id FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
            (username, email),
        ).fetchone()
        if exists:
            return jsonify({"error": "Ese usuario o correo ya existe."}), 409

        pw_hash = generate_password_hash(password, method="scrypt")
        cur = conn.execute(
            """
            INSERT INTO users (username, email, full_name, role, password_hash, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (username, email, full_name, role, pw_hash, utc_now()),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, created_at FROM users WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
        return jsonify({"user": _serialize_user(row)}), 201
    finally:
        conn.close()


@admin_bp.route("/api/admin/users/<int:user_id>", methods=["PATCH"])
@require_roles("admin")
def update_user(user_id: int):
    limited = _enforce_rate_limit(
        "admin_user_update",
        limit=20,
        window_seconds=300,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"full_name", "role", "is_active", "password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    conn = get_conn()
    try:
        me = _current_user(conn)
        target = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if target is None:
            return jsonify({"error": "Usuario no encontrado."}), 404

        new_role = str(data.get("role", target["role"])).strip()
        if new_role not in VALID_ROLES:
            return jsonify({"error": "Rol inválido."}), 400

        new_active = (
            (1 if _parse_bool(data["is_active"]) else 0)
            if "is_active" in data
            else target["is_active"]
        )
        new_name = str(data.get("full_name", target["full_name"])).strip() or target["full_name"]
        if len(new_name) > 80:
            return jsonify({"error": "El nombre completo no puede exceder 80 caracteres."}), 400

        if target["id"] == me["id"]:
            if not new_active:
                return jsonify({"error": "No puedes desactivar tu propia cuenta de administrador."}), 400
            if new_role != "admin":
                return jsonify({"error": "No puedes quitar tu propio rol de administrador."}), 400

        pw_changed = False
        if "password" in data and str(data["password"]).strip():
            new_pw = str(data["password"])
            if len(new_pw) < 8:
                return jsonify({"error": "La nueva contraseña debe tener al menos 8 caracteres."}), 400
            pw_changed = True
            conn.execute(
                "UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
                (generate_password_hash(new_pw, method="scrypt"), user_id),
            )

        bump_sv = (new_role != target["role"]) or (new_active != target["is_active"])
        if bump_sv:
            conn.execute(
                "UPDATE users SET full_name = ?, role = ?, is_active = ?, session_version = session_version + 1 WHERE id = ?",
                (new_name, new_role, new_active, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET full_name = ?, role = ?, is_active = ? WHERE id = ?",
                (new_name, new_role, new_active, user_id),
            )
        if pw_changed or bump_sv:
            conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM email_change_requests WHERE user_id = ?", (user_id,))
        conn.commit()
        if target["id"] == me["id"]:
            my_sv = conn.execute("SELECT session_version FROM users WHERE id = ?", (me["id"],)).fetchone()["session_version"]
            session["sv"] = int(my_sv)
        _log_security_event("admin_user_updated", actor_id=me["id"], target_id=user_id, role=new_role, active=new_active)
        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return jsonify({"user": _serialize_user(updated)})
    finally:
        conn.close()


def _resolve_marketing_qr_url(conn, target: str, artwork_id_raw, base_url: str) -> tuple[str, dict | None, str | None]:
    clean_target = str(target or "home").strip().lower()
    if clean_target == "catalog":
        return f"{base_url}/catalogo", None, None
    if clean_target == "artwork":
        try:
            aid = int(artwork_id_raw)
        except (TypeError, ValueError):
            return "", None, "Selecciona una obra válida para el código QR."
        row = conn.execute(
            "SELECT * FROM artworks WHERE id = ? AND deleted_at = ''",
            (aid,),
        ).fetchone()
        if row is None:
            return "", None, "La obra seleccionada no existe o está en la papelera."
        slug = (row["slug"] or "").strip()
        url = f"{base_url}/obra/{slug}" if slug else f"{base_url}/obra/{aid}"
        return url, dict(row), None
    return f"{base_url}/", None, None


def _short_domain_label(base_url: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    for prefix in ("https://", "http://"):
        if clean.lower().startswith(prefix):
            clean = clean[len(prefix):]
    return clean.replace("www.", "").split("/")[0][:64] or "galeriagalan.com.mx"


@admin_bp.route("/api/manage/marketing/qr.png")
@require_roles("admin", "owner")
def marketing_qr_png():
    limited = _enforce_rate_limit(
        "manage_marketing_qr",
        limit=90,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    target = request.args.get("target", "home").strip().lower()
    artwork_id_raw = request.args.get("artwork_id", "").strip()
    theme = request.args.get("theme", "ivory").strip().lower()
    if theme not in ("ivory", "dark"):
        theme = "ivory"
    try:
        size_px = max(300, min(1600, int(request.args.get("size", "900"))))
    except ValueError:
        size_px = 900
    download = request.args.get("download", "0").strip() in ("1", "true")

    base_url = _resolve_app_base_url()
    conn = get_conn()
    try:
        qr_url, art_row, err = _resolve_marketing_qr_url(conn, target, artwork_id_raw, base_url)
    finally:
        conn.close()
    if err:
        return jsonify({"error": err}), 404 if "no existe" in err else 400

    png_bytes = build_qr_png(qr_url, theme=theme, size_px=size_px)
    if target == "artwork" and art_row:
        safe_slug = re.sub(r"[^a-zA-Z0-9-]+", "-", str(art_row.get("slug") or f"obra-{art_row['id']}")).strip("-")[:50]
        filename = f"QR-{safe_slug}.png"
    elif target == "catalog":
        filename = "QR-Catalogo-Galeria-Galan.png"
    else:
        filename = "QR-Galeria-Galan.png"

    resp = Response(png_bytes, mimetype="image/png")
    resp.headers["Content-Disposition"] = f'{"attachment" if download else "inline"}; filename="{filename}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@admin_bp.route("/api/manage/marketing/business-card.pdf", methods=["POST"])
@require_roles("admin", "owner")
def marketing_business_card_pdf():
    limited = _enforce_rate_limit(
        "manage_marketing_pdf",
        limit=30,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {
            "width_cm",
            "height_cm",
            "theme",
            "layout",
            "gallery_name",
            "person_name",
            "role_line",
            "tagline",
            "phone",
            "email",
            "location",
            "include_facebook",
            "include_tiktok",
            "include_youtube",
            "qr_target",
            "artwork_id",
            "qr_caption",
            "inline",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400

    try:
        width_cm = round(float(data.get("width_cm", 9.0)), 2)
        height_cm = round(float(data.get("height_cm", 5.0)), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "Las medidas deben ser valores numéricos válidos."}), 400
    if not (6.0 <= width_cm <= 12.0) or not (4.0 <= height_cm <= 9.0):
        return jsonify({"error": "Medidas de tarjeta fuera de rango (ancho 6–12 cm, alto 4–9 cm)."}), 400

    theme = str(data.get("theme", "dark")).strip().lower()
    if theme not in ("dark", "ivory"):
        theme = "dark"
    layout = str(data.get("layout", "sheet")).strip().lower()
    if layout not in ("sheet", "single"):
        layout = "sheet"
    qr_target = str(data.get("qr_target", "home")).strip().lower()
    inline_mode = _parse_bool(data.get("inline", False))

    base_url = _resolve_app_base_url()
    conn = get_conn()
    try:
        settings = get_settings(conn)
        qr_url, _, err = _resolve_marketing_qr_url(conn, qr_target, data.get("artwork_id"), base_url)
    finally:
        conn.close()
    if err:
        return jsonify({"error": err}), 404 if "no existe" in err else 400

    social_handles: list[tuple[str, str]] = []
    if _parse_bool(data.get("include_tiktok", True)):
        tt = str(settings.get("social_tiktok") or "").strip()
        if tt:
            handle = "@" + tt.rstrip("/").split("@")[-1].split("?")[0] if "@" in tt else "galan.arte"
            social_handles.append(("TikTok", handle))
    if _parse_bool(data.get("include_facebook", True)):
        if str(settings.get("social_facebook") or "").strip():
            social_handles.append(("FB", settings.get("gallery_name", "Galería Galán")))
    if _parse_bool(data.get("include_youtube", True)):
        yt = str(settings.get("social_youtube") or "").strip()
        if yt:
            handle = "@" + yt.rstrip("/").split("@")[-1].split("?")[0] if "@" in yt else "galanarte"
            social_handles.append(("YT", handle))

    gallery_name = str(data.get("gallery_name") or settings.get("gallery_name") or "Galería Galán").strip()[:60]
    person_name = str(data.get("person_name") or settings.get("artist_name") or ARTIST_DEFAULT).strip()[:80]
    role_line = str(data.get("role_line") or settings.get("artist_subtitle") or "Director · Pintor Original").strip()[:90]
    tagline = str(data.get("tagline") or settings.get("gallery_tagline") or "").strip()[:120]
    phone = str(data.get("phone") if data.get("phone") is not None else settings.get("origin_phone", "")).strip()[:32]
    email = str(data.get("email") if data.get("email") is not None else settings.get("contact_email", "")).strip()[:100]
    location = str(data.get("location") if data.get("location") is not None else settings.get("artist_location", "")).strip()[:80]
    qr_caption = str(data.get("qr_caption") or "Escanea la colección").strip()[:48]

    pdf_bytes = build_business_card_pdf(
        width_cm=width_cm,
        height_cm=height_cm,
        theme=theme,
        layout=layout,
        gallery_name=gallery_name,
        person_name=person_name,
        role_line=role_line,
        tagline=tagline,
        phone=phone,
        email=email,
        location=location,
        website_label=_short_domain_label(base_url),
        social_handles=social_handles,
        qr_url=qr_url,
        qr_caption=qr_caption,
    )
    dim_tag = f"{width_cm:g}x{height_cm:g}cm".replace(".", "_")
    filename = f"Tarjetas-Galeria-Galan-{dim_tag}.pdf"
    resp = Response(pdf_bytes, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'{"inline" if inline_mode else "attachment"}; filename="{filename}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@admin_bp.route("/api/manage/marketing/display-stand.pdf", methods=["POST"])
@require_roles("admin", "owner")
def marketing_display_stand_pdf():
    limited = _enforce_rate_limit(
        "manage_marketing_pdf",
        limit=30,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {
            "width_cm",
            "height_cm",
            "orientation",
            "mode",
            "theme",
            "paper_mode",
            "eyebrow",
            "headline",
            "message",
            "qr_caption",
            "qr_target",
            "artwork_id",
            "show_price",
            "show_contact",
            "inline",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400

    try:
        width_cm = round(float(data.get("width_cm", 10.0)), 2)
        height_cm = round(float(data.get("height_cm", 15.0)), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "Las medidas deben ser valores numéricos válidos."}), 400
    if not (7.0 <= width_cm <= 28.0) or not (7.0 <= height_cm <= 36.0):
        return jsonify({"error": "Medidas fuera de rango (ancho 7–28 cm, alto 7–36 cm)."}), 400

    orientation = str(data.get("orientation", "portrait")).strip().lower()
    if orientation not in ("portrait", "landscape"):
        orientation = "portrait"
    mode = str(data.get("mode", "gallery")).strip().lower()
    if mode not in ("gallery", "artwork"):
        mode = "gallery"
    theme = str(data.get("theme", "dark")).strip().lower()
    if theme not in ("dark", "ivory"):
        theme = "dark"
    paper_mode = str(data.get("paper_mode", "letter_crop")).strip().lower()
    if paper_mode not in ("exact", "letter_crop"):
        paper_mode = "letter_crop"
    show_price = _parse_bool(data.get("show_price", True))
    show_contact = _parse_bool(data.get("show_contact", True))
    inline_mode = _parse_bool(data.get("inline", False))
    qr_target = "artwork" if mode == "artwork" else str(data.get("qr_target", "home")).strip().lower()

    base_url = _resolve_app_base_url()
    conn = get_conn()
    try:
        settings = get_settings(conn)
        qr_url, art_row, err = _resolve_marketing_qr_url(conn, qr_target, data.get("artwork_id"), base_url)
    finally:
        conn.close()
    if err:
        return jsonify({"error": err}), 404 if "no existe" in err else 400

    artwork_ctx = None
    if mode == "artwork" and art_row is not None:
        price_text = ""
        if show_price and art_row.get("status") != "exhibicion":
            final_p = _gross_up_artwork_price(float(art_row["price_mxn"]), settings)
            price_text = f"${final_p:,.2f} MXN"
        elif art_row.get("status") == "exhibicion":
            price_text = "Solo exhibición"
        artwork_ctx = {
            "title": art_row["title"],
            "artist": art_row["artist"],
            "dimensions": art_row["dimensions"],
            "technique": art_row["technique"],
            "creation_year": art_row.get("creation_year") or "",
            "price_text": price_text,
            "image_path": _resolve_media_path(art_row["image_source"], art_row["image_filename"]),
        }

    gallery_name = settings.get("gallery_name", "Galería Galán")
    contact_line = ""
    social_line = ""
    if show_contact:
        c_parts = [p for p in (settings.get("origin_phone", "").strip(), settings.get("contact_email", "").strip()) if p]
        contact_line = " · ".join(c_parts)
        s_parts = []
        tt = str(settings.get("social_tiktok") or "").strip()
        if tt:
            s_parts.append(f"TikTok @{tt.rstrip('/').split('@')[-1].split('?')[0]}" if "@" in tt else "TikTok @galan.arte")
        yt = str(settings.get("social_youtube") or "").strip()
        if yt:
            s_parts.append(f"YouTube @{yt.rstrip('/').split('@')[-1].split('?')[0]}" if "@" in yt else "YouTube @galanarte")
        if str(settings.get("social_facebook") or "").strip():
            s_parts.append("Facebook: Galería Galán")
        social_line = " · ".join(s_parts)

    pdf_bytes = build_display_stand_pdf(
        width_cm=width_cm,
        height_cm=height_cm,
        orientation=orientation,
        mode=mode,
        theme=theme,
        paper_mode=paper_mode,
        gallery_name=gallery_name,
        eyebrow=str(data.get("eyebrow") or "EXPOSICIÓN Y TIENDA EN LÍNEA").strip()[:80],
        headline=str(data.get("headline") or "Explora la colección completa").strip()[:100],
        message=str(
            data.get("message")
            or "Escanea el código QR para ver obras disponibles, tamaños a escala en tu sala, precios y envíos asegurados a todo México."
        ).strip()[:280],
        qr_url=qr_url,
        qr_caption=str(data.get("qr_caption") or "Escanea con tu cámara").strip()[:60],
        website_label=_short_domain_label(base_url),
        contact_line=contact_line,
        social_line=social_line,
        artwork=artwork_ctx,
    )
    dim_tag = f"{width_cm:g}x{height_cm:g}cm".replace(".", "_")
    filename = f"Exhibidor-Galeria-Galan-{dim_tag}.pdf"
    resp = Response(pdf_bytes, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'{"inline" if inline_mode else "attachment"}; filename="{filename}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@admin_bp.route("/api/manage/marketing/artwork-qr-sheet.pdf", methods=["POST"])
@require_roles("admin", "owner")
def marketing_artwork_qr_sheet_pdf():
    limited = _enforce_rate_limit(
        "manage_marketing_pdf",
        limit=30,
        window_seconds=60,
        key=str(session.get("user_id") or _client_ip()),
    )
    if limited:
        return limited

    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data,
        {
            "artwork_ids",
            "include_catalog_card",
            "width_cm",
            "height_cm",
            "theme",
            "show_price",
            "show_thumb",
            "show_cta",
            "inline",
        },
    )
    if field_err:
        return jsonify({"error": field_err}), 400

    try:
        width_cm = round(float(data.get("width_cm", 10.0)), 2)
        height_cm = round(float(data.get("height_cm", 7.0)), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "Las medidas de cédula deben ser numéricas."}), 400
    if not (5.0 <= width_cm <= 20.0) or not (5.0 <= height_cm <= 20.0):
        return jsonify({"error": "Medidas de cédula fuera de rango (5–20 cm)."}), 400

    raw_ids = data.get("artwork_ids") or []
    if not isinstance(raw_ids, list):
        return jsonify({"error": "Lista de obras inválida."}), 400
    try:
        unique_ids = list(dict.fromkeys(int(x) for x in raw_ids))
    except (TypeError, ValueError):
        return jsonify({"error": "Lista de obras inválida."}), 400
    if len(unique_ids) > 50:
        return jsonify({"error": "Selecciona máximo 50 obras por planilla."}), 400

    include_catalog_card = _parse_bool(data.get("include_catalog_card", False))
    if not unique_ids and not include_catalog_card:
        return jsonify({"error": "Selecciona al menos una obra o el catálogo general."}), 400

    theme = str(data.get("theme", "ivory")).strip().lower()
    if theme not in ("ivory", "dark"):
        theme = "ivory"
    show_price = _parse_bool(data.get("show_price", True))
    show_thumb = _parse_bool(data.get("show_thumb", True))
    show_cta = _parse_bool(data.get("show_cta", True))
    inline_mode = _parse_bool(data.get("inline", False))

    base_url = _resolve_app_base_url()
    conn = get_conn()
    try:
        settings = get_settings(conn)
        gallery_name = settings.get("gallery_name", "Galería Galán")
        items: list[dict] = []
        if include_catalog_card:
            items.append(
                {
                    "title": f"{gallery_name} — Catálogo",
                    "artist": settings.get("artist_name", ARTIST_DEFAULT),
                    "dimensions": "Colección en línea",
                    "technique": "Obras originales y certificados",
                    "creation_year": "",
                    "price_text": "",
                    "public_url": f"{base_url}/catalogo",
                    "image_path": None,
                }
            )
        if unique_ids:
            placeholders = ",".join("?" for _ in unique_ids)
            rows = conn.execute(
                f"SELECT * FROM artworks WHERE id IN ({placeholders}) AND deleted_at = ''",
                unique_ids,
            ).fetchall()
            row_map = {int(r["id"]): r for r in rows}
            for aid in unique_ids:
                r = row_map.get(aid)
                if r is None:
                    continue
                price_text = ""
                if r["status"] == "exhibicion":
                    price_text = "Solo exhibición"
                elif show_price:
                    final_p = _gross_up_artwork_price(float(r["price_mxn"]), settings)
                    price_text = f"${final_p:,.2f} MXN"
                slug = (r["slug"] or "").strip()
                items.append(
                    {
                        "title": r["title"],
                        "artist": r["artist"],
                        "dimensions": r["dimensions"],
                        "technique": r["technique"],
                        "creation_year": (r["creation_year"] or "").strip(),
                        "price_text": price_text,
                        "public_url": f"{base_url}/obra/{slug}" if slug else f"{base_url}/obra/{r['id']}",
                        "image_path": _resolve_media_path(r["image_source"], r["image_filename"]) if show_thumb else None,
                    }
                )
    finally:
        conn.close()

    if not items:
        return jsonify({"error": "No se encontraron obras activas para generar las cédulas."}), 404

    pdf_bytes = build_artwork_qr_sheet_pdf(
        items=items,
        width_cm=width_cm,
        height_cm=height_cm,
        theme=theme,
        show_price=show_price,
        show_thumb=show_thumb,
        show_cta=show_cta,
        gallery_name=gallery_name,
    )
    dim_tag = f"{width_cm:g}x{height_cm:g}cm".replace(".", "_")
    filename = f"Cedulas-QR-Exposicion-{dim_tag}.pdf"
    resp = Response(pdf_bytes, mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'{"inline" if inline_mode else "attachment"}; filename="{filename}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp
