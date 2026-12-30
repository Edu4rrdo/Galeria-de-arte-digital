"""Rutas de consulta del catálogo, favoritos y entrega optimizada de imágenes."""

import os

from flask import Blueprint, jsonify, request, send_file

from backend.core import (
    VALID_ARTWORK_STATUSES,
    _current_user,
    _enforce_rate_limit,
    _resolve_media_path,
    _send_optimized_variant,
    _serialize_artwork,
    require_auth,
    require_gallery_access,
    require_roles,
)
from backend.data.catalog_seed import CATEGORIES
from backend.data.db import BASE_DIR, get_categories, get_conn, get_setting, get_settings
from scripts.build_thumbs import ensure_variants

catalog_bp = Blueprint("catalog", __name__)


@catalog_bp.route("/api/artworks")
@require_gallery_access
def list_artworks():
    limited = _enforce_rate_limit("artworks_list", limit=120, window_seconds=60)
    if limited:
        return limited
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    search = request.args.get("search", "").strip()
    featured = request.args.get("featured", "").strip()
    sort = request.args.get("sort", "curated").strip()

    clauses = ["deleted_at = ''"]
    params = []
    if category and category != "Todas":
        clauses.append("category = ?")
        params.append(category)
    if status in VALID_ARTWORK_STATUSES:
        clauses.append("status = ?")
        params.append(status)
    if featured in ("1", "true"):
        clauses.append("featured = 1")
    if search:
        like = f"%{search}%"
        clauses.append("(title LIKE ? OR dimensions LIKE ? OR technique LIKE ? OR category LIKE ? OR description LIKE ?)")
        params.extend([like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_map = {
        "curated": "featured DESC, display_order ASC, id ASC",
        "price_asc": "price_mxn ASC, id ASC",
        "price_desc": "price_mxn DESC, id ASC",
        "title_asc": "title COLLATE NOCASE ASC",
        "newest": "created_at DESC, id DESC",
    }
    order_sql = order_map.get(sort, order_map["curated"])

    conn = get_conn()
    try:
        user = _current_user(conn)
        favorite_ids = set()
        if user is not None:
            fav_rows = conn.execute(
                "SELECT artwork_id FROM favorites WHERE user_id = ?", (user["id"],)
            ).fetchall()
            favorite_ids = {r["artwork_id"] for r in fav_rows}

        can_manage = bool(user is not None and user["role"] in ("admin", "owner"))
        settings = get_settings(conn)
        rows = conn.execute(
            f"SELECT * FROM artworks {where_sql} ORDER BY {order_sql}",
            params,
        ).fetchall()
        artworks = [
            _serialize_artwork(r, favorite_ids, include_folio=can_manage, settings=settings)
            for r in rows
        ]
        return jsonify(
            {
                "artworks": artworks,
                "total": len(artworks),
                "categories": get_categories(conn) or CATEGORIES,
            }
        )
    finally:
        conn.close()


@catalog_bp.route("/api/artworks/<int:artwork_id>")
@require_gallery_access
def get_artwork(artwork_id: int):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM artworks WHERE id = ? AND deleted_at = ''", (artwork_id,)).fetchone()
        if row is None:
            return jsonify({"error": "Obra no encontrada."}), 404
        user = _current_user(conn)
        favorite_ids = set()
        if user is not None:
            fav = conn.execute(
                "SELECT 1 FROM favorites WHERE user_id = ? AND artwork_id = ?",
                (user["id"], artwork_id),
            ).fetchone()
            if fav:
                favorite_ids.add(artwork_id)
        can_manage = bool(user is not None and user["role"] in ("admin", "owner"))
        settings = get_settings(conn)
        return jsonify(
            {
                "artwork": _serialize_artwork(
                    row, favorite_ids, include_folio=can_manage, settings=settings
                )
            }
        )
    finally:
        conn.close()


@catalog_bp.route("/api/favorites/<int:artwork_id>", methods=["POST"])
@require_auth
def toggle_favorite(artwork_id: int):
    conn = get_conn()
    try:
        user = _current_user(conn)
        art = conn.execute("SELECT id FROM artworks WHERE id = ? AND deleted_at = ''", (artwork_id,)).fetchone()
        if art is None:
            return jsonify({"error": "Obra no encontrada."}), 404

        existing = conn.execute(
            "SELECT 1 FROM favorites WHERE user_id = ? AND artwork_id = ?",
            (user["id"], artwork_id),
        ).fetchone()
        if existing:
            conn.execute(
                "DELETE FROM favorites WHERE user_id = ? AND artwork_id = ?",
                (user["id"], artwork_id),
            )
            is_favorite = False
        else:
            conn.execute(
                "INSERT INTO favorites (user_id, artwork_id) VALUES (?, ?)",
                (user["id"], artwork_id),
            )
            is_favorite = True
        conn.commit()
        return jsonify({"artwork_id": artwork_id, "is_favorite": is_favorite})
    finally:
        conn.close()


@catalog_bp.route("/media/obra/<slug>/<variant>")
@require_gallery_access
def serve_artwork_variant(slug: str, variant: str):
    if variant not in ("thumb", "detail", "original"):
        return jsonify({"error": "Variante de imagen inválida."}), 404
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT image_source, image_filename, deleted_at FROM artworks WHERE slug = ?",
            (slug,),
        ).fetchone()
        is_manager = False
        if row is not None and (row["deleted_at"] or ""):
            u = _current_user(conn)
            is_manager = bool(u is not None and u["role"] in ("admin", "owner"))
    finally:
        conn.close()
    if row is None or ((row["deleted_at"] or "") and not is_manager):
        return jsonify({"error": "Obra no encontrada."}), 404
    if variant == "original":
        path = _resolve_media_path(row["image_source"], row["image_filename"])
        if path is None:
            return jsonify({"error": "Imagen no encontrada."}), 404
        return send_file(path, conditional=True, max_age=604800)
    return _send_optimized_variant(row["image_source"], row["image_filename"], variant)


@catalog_bp.route("/media/og-cover")
def serve_og_cover():
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT image_source, image_filename FROM artworks "
            "WHERE deleted_at = '' "
            "ORDER BY featured DESC, display_order ASC, id ASC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return send_file(os.path.join(BASE_DIR, "static", "apple-touch-icon.png"), mimetype="image/png")
    path = _resolve_media_path(row["image_source"], row["image_filename"])
    if path is None:
        return jsonify({"error": "Imagen no encontrada."}), 404
    _, jpg_path = ensure_variants(row["image_source"], row["image_filename"], path, "detail")
    return send_file(jpg_path, mimetype="image/jpeg", conditional=True, max_age=86400)


@catalog_bp.route("/media/og-obra/<slug>")
@require_gallery_access
def serve_artwork_og_image(slug: str):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT image_source, image_filename FROM artworks WHERE slug = ? AND deleted_at = ''",
            (slug,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return jsonify({"error": "Obra no encontrada."}), 404
    path = _resolve_media_path(row["image_source"], row["image_filename"])
    if path is None:
        return jsonify({"error": "Imagen no encontrada."}), 404
    _, jpg_path = ensure_variants(row["image_source"], row["image_filename"], path, "detail")
    return send_file(jpg_path, mimetype="image/jpeg", conditional=True, max_age=86400)


@catalog_bp.route("/media/artist")
def serve_artist_photo():
    conn = get_conn()
    try:
        photo_filename = get_setting(conn, "artist_photo", "").strip()
    finally:
        conn.close()
    if not photo_filename:
        return jsonify({"error": "Sin foto de artista."}), 404
    path = _resolve_media_path("uploads", photo_filename)
    if path is None:
        return jsonify({"error": "Foto de artista no encontrada."}), 404
    return send_file(path, conditional=True, max_age=3600)


@catalog_bp.route("/media/<source>/<path:filename>")
@require_roles("admin", "owner")
def serve_media(source: str, filename: str):
    path = _resolve_media_path(source, filename)
    if path is None:
        return jsonify({"error": "Archivo no encontrado."}), 404
    return send_file(path, conditional=True, max_age=3600)


@catalog_bp.route("/media/thumb/<source>/<path:filename>")
@require_gallery_access
def serve_thumb(source: str, filename: str):
    if source not in ("img", "uploads"):
        return jsonify({"error": "Archivo no encontrado."}), 404
    fname = os.path.basename(filename)
    if not fname or fname != filename or "/" in filename or "\\" in filename or "\x00" in filename:
        return jsonify({"error": "Archivo no encontrado."}), 404
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT deleted_at FROM artworks WHERE image_source = ? AND image_filename = ?",
            (source, fname),
        ).fetchall()
        if rows and all((r["deleted_at"] or "") for r in rows):
            u = _current_user(conn)
            if u is None or u["role"] not in ("admin", "owner"):
                return jsonify({"error": "Archivo no encontrado."}), 404
    finally:
        conn.close()
    return _send_optimized_variant(source, fname, "thumb")
