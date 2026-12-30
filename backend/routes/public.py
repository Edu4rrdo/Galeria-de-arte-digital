"""Rutas públicas, SEO, autenticación, registro verificado y gestión de cuenta del cliente."""

import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape as xml_escape

from flask import Blueprint, jsonify, render_template, request, Response, send_file, session
from werkzeug.security import check_password_hash, generate_password_hash

from backend.core import (
    OTP_EXPIRES_MINUTES,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_COOLDOWN_SECONDS,
    _check_allowed_fields,
    _clean_email,
    _clean_username,
    _client_ip,
    _current_user,
    _enforce_rate_limit,
    _fmt_utc,
    _get_csrf_token,
    _get_pixel_ids,
    _gross_up_artwork_price,
    _hash_otp,
    _issue_recovery_codes,
    _log_security_event,
    _mask_email,
    _parse_bool,
    _parse_utc,
    _resolve_app_base_url,
    _serialize_artist,
    _serialize_mp_fee,
    _serialize_public_settings,
    _serialize_social,
    _serialize_user,
    _start_user_session,
    _verify_totp_or_recovery,
    require_auth,
)
from backend.data.catalog_seed import ARTIST_DEFAULT, CATEGORIES
from backend.data.db import BASE_DIR, get_categories, get_conn, get_setting, get_settings, upsert_vip_subscriber, utc_now
from backend.services.mailer import (
    MailerError,
    is_email_configured,
    send_email_change_code,
    send_password_reset_email,
    send_verification_email,
)
from backend.services.payments_mp import is_mp_configured, is_mp_sandbox
from backend.services.shipping_envia import is_envia_configured
from backend.services.totp_auth import (
    build_otpauth_uri,
    build_qr_data_uri,
    format_secret_groups,
    generate_secret as generate_totp_secret,
    verify_totp,
)

public_bp = Blueprint("public", __name__)


def _build_home_seo(conn, settings: dict, base_url: str) -> dict:
    gallery_name = settings.get("gallery_name", "Galería Galán")
    artist_name = settings.get("artist_name", ARTIST_DEFAULT)
    same_as = [
        u for u in (
            (settings.get("social_facebook") or "").strip(),
            (settings.get("social_tiktok") or "").strip(),
            (settings.get("social_youtube") or "").strip(),
        )
        if u and u.lower().startswith(("http://", "https://"))
    ]
    meta_desc = (
        f"{gallery_name} (Galán Arte) — Compra cuadros originales pintados a mano por {artist_name} en Veracruz. "
        f"Óleo, acrílico y técnica mixta con certificado y envío asegurado a todo México."
    )
    keywords = (
        f"{gallery_name}, Galán Arte, Galan Arte, Galeria Galan, {artist_name}, "
        f"cuadros originales México, pinturas al óleo en venta, galería de arte virtual, "
        f"comprar cuadros originales Veracruz, arte original certificado"
    )
    rows = conn.execute(
        "SELECT slug, title, price_mxn, status FROM artworks "
        "WHERE slug != '' AND deleted_at = '' AND status IN ('disponible', 'exhibicion') "
        "ORDER BY featured DESC, display_order ASC, id ASC LIMIT 24"
    ).fetchall()
    founder_node = {
        "@type": "Person",
        "name": artist_name,
    }
    gallery_node = {
        "@type": "ArtGallery",
        "name": gallery_name,
        "alternateName": ["Galán Arte", "Galan Arte"],
        "url": f"{base_url}/",
        "image": f"{base_url}/media/og-cover",
        "logo": {
            "@type": "ImageObject",
            "url": f"{base_url}/static/favicon-512.png",
            "width": 512,
            "height": 512,
        },
        "description": meta_desc,
        "priceRange": "$$",
        "founder": founder_node,
        "address": {
            "@type": "PostalAddress",
            "addressLocality": settings.get("origin_city", "Boca del Río"),
            "addressRegion": "Veracruz",
            "postalCode": settings.get("origin_postal_code", "94290"),
            "addressCountry": "MX",
        },
    }
    if same_as:
        founder_node["sameAs"] = same_as
        gallery_node["sameAs"] = same_as
    jsonld = {
        "@context": "https://schema.org",
        "@graph": [
            gallery_node,
            {
                "@type": "WebSite",
                "name": gallery_name,
                "alternateName": ["Galán Arte", "Galan Arte", "Galería Galán Arte"],
                "url": f"{base_url}/",
                "inLanguage": "es-MX",
            },
            {
                "@type": "ItemList",
                "name": f"Colección de {artist_name}",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": idx,
                        "url": f"{base_url}/obra/{r['slug']}",
                        "name": r["title"],
                    }
                    for idx, r in enumerate(rows, start=1)
                ],
            },
        ],
    }
    meta_id, tt_id = _get_pixel_ids(settings)
    return {
        "seo_title": f"{gallery_name} · Galán Arte | Cuadros Originales al Óleo",
        "seo_description": meta_desc,
        "seo_keywords": keywords,
        "seo_author": artist_name,
        "seo_site_name": gallery_name,
        "seo_og_type": "website",
        "seo_canonical": f"{base_url}/",
        "seo_og_image": f"{base_url}/media/og-cover",
        "seo_jsonld": jsonld,
        "initial_artwork_slug": "",
        "meta_pixel_id": meta_id,
        "tiktok_pixel_id": tt_id,
        "csrf_token": _get_csrf_token(),
    }


@public_bp.route("/terminos")
def terms_page():
    conn = get_conn()
    try:
        settings = get_settings(conn)
        gallery_name = settings.get("gallery_name", "Galería Galán")
        contact_email = settings.get("contact_email", "contacto@galeria.local")
        artist_name = settings.get("artist_name", ARTIST_DEFAULT)
    finally:
        conn.close()
    safe_g = xml_escape(gallery_name)
    safe_a = xml_escape(artist_name)
    safe_e = xml_escape(contact_email)
    html_doc = f"""<!doctype html>
<html lang="es"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Términos y Condiciones — {safe_g}</title>
<style>
  body{{margin:0;padding:32px 18px;background:#0d0c0a;color:#f4efe6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;line-height:1.65}}
  .wrap{{max-width:780px;margin:0 auto;padding:32px 28px;background:#161411;border:1px solid #352e22;border-radius:14px}}
  h1{{font-family:Georgia,serif;color:#e5c890;margin:0 0 8px;font-size:30px}}
  h2{{font-size:17px;color:#c9a66b;margin:24px 0 8px}}
  p,li{{color:#d8d1c5;font-size:14px}}
  a{{color:#e5c890}}
  .back{{display:inline-block;margin-bottom:18px;padding:8px 16px;border:1px solid #4a402f;border-radius:999px;text-decoration:none;font-size:13px}}
</style></head><body><div class="wrap">
<a class="back" href="/">← Volver a {safe_g}</a>
<h1>Términos y Condiciones y Aviso de Privacidad</h1>
<p>Última actualización: diciembre 2026 · Responsable: <strong>{safe_g}</strong> (dirección de {safe_a}, Veracruz, México).</p>
<h2>1. Uso del sitio y cuentas</h2>
<p>Al crear una cuenta aceptas proporcionar información veraz y resguardar tus credenciales. El acceso a ciertas funciones (compras, favoritos, direcciones guardadas y panel de gestión) requiere iniciar sesión.</p>
<h2>2. Obras originales y disponibilidad</h2>
<p>Cada obra publicada es una pieza física única (1/1), salvo que se indique lo contrario. Las obras marcadas como «Solo exhibición» no están a la venta. Los colores reales pueden presentar ligeras variaciones respecto a la pantalla.</p>
<h2>3. Precios, pagos y reservas</h2>
<p>Los precios se expresan en pesos mexicanos (MXN) e incluyen el certificado correspondiente. Los pagos en línea se procesan de forma segura a través de Mercado Pago (tarjeta, SPEI, MSI u OXXO). Al confirmar un pedido, la obra queda reservada temporalmente.</p>
<h2>4. Envíos asegurados, cancelaciones y devoluciones</h2>
<p>Los envíos nacionales se cotizan por código postal y se realizan con paqueterías mediante Envia.com en empaque reforzado. Dado el carácter único de las obras originales (1/1), <strong>todas las ventas son finales y no se aceptan cambios ni devoluciones por arrepentimiento o cambio de opinión una vez entregada la obra</strong>. Cualquier cancelación solo es posible antes de su entrega a la paquetería (una vez entregado el paquete, el costo de envío no es reembolsable). En caso de daño comprobable durante el traslado, deberás reportarlo dentro de las <strong>48 horas</strong> posteriores a la entrega con fotos o video del empaque y la obra para hacer válido el seguro de envío.</p>
<h2>5. Certificados y propiedad intelectual</h2>
<p>Las obras de {safe_a} se entregan con Certificado de Autenticidad; las obras de otros autores se entregan con Certificado de Procedencia y registro en catálogo. Todos los derechos de autor y reproducción permanecen reservados a favor de su respectivo titular.</p>
<h2>6. Aviso de Privacidad y comunicaciones</h2>
<p>Tus datos personales (nombre, correo, teléfono y dirección de entrega) se utilizan únicamente para gestionar tu cuenta, pedidos, envíos y certificados. Solo recibirás correos de promociones y avisos de nuevas obras si lo autorizas expresamente al registrarte o desde <em>Mi Cuenta</em>. Puedes activarlo o desactivarlo en cualquier momento desde <em>Mi Cuenta</em> o desde el enlace de baja incluido en cada correo. Contacto: <a href="mailto:{safe_e}">{safe_e}</a>.</p>
</div></body></html>"""
    return Response(html_doc, mimetype="text/html; charset=utf-8")


@public_bp.route("/favicon.ico")
def favicon_ico():
    return send_file(
        os.path.join(BASE_DIR, "static", "favicon.ico"),
        mimetype="image/x-icon",
        max_age=604800,
    )


@public_bp.route("/")
@public_bp.route("/galeria")
@public_bp.route("/catalogo")
@public_bp.route("/carrito")
@public_bp.route("/cuenta")
@public_bp.route("/pedidos")
@public_bp.route("/direcciones")
@public_bp.route("/admin")
def index():
    conn = get_conn()
    try:
        settings = get_settings(conn)
        base_url = _resolve_app_base_url()
        ctx = _build_home_seo(conn, settings, base_url)
    finally:
        conn.close()
    return render_template("index.html", **ctx)


@public_bp.route("/obra/<artwork_id>")
def artwork_page(artwork_id: str):
    conn = get_conn()
    try:
        settings = get_settings(conn)
        require_login = settings.get("require_login", "false") == "true"
        art = None
        if not require_login or _current_user(conn) is not None:
            if str(artwork_id).isdigit():
                art = conn.execute(
                    "SELECT slug, title, artist, dimensions, technique, creation_year, category, "
                    "description, price_mxn, status FROM artworks WHERE id = ? AND deleted_at = ''",
                    (int(artwork_id),),
                ).fetchone()
            else:
                art = conn.execute(
                    "SELECT slug, title, artist, dimensions, technique, creation_year, category, "
                    "description, price_mxn, status FROM artworks WHERE slug = ? AND deleted_at = ''",
                    (artwork_id,),
                ).fetchone()
        base_url = _resolve_app_base_url()
        if art is None:
            ctx = _build_home_seo(conn, settings, base_url)
            return render_template("index.html", **ctx)
    finally:
        conn.close()

    gallery_name = settings.get("gallery_name", "Galería Galán")
    artist_name = art["artist"] or settings.get("artist_name", ARTIST_DEFAULT)
    art_year = (art["creation_year"] or "").strip()
    year_suffix = f", {art_year}" if art_year else ""
    art_desc = (
        f"Cuadro original '{art['title']}' ({art['dimensions']}, {art['technique']}{year_suffix}) "
        f"por {artist_name}. {art['description']} Envío asegurado en México."
    )[:240]
    art_url = f"{base_url}/obra/{art['slug']}"
    art_img = f"{base_url}/media/og-obra/{art['slug']}"
    keywords = (
        f"{art['title']}, {artist_name}, {art['category']}, {art['technique']}, "
        f"cuadro original, {gallery_name}, Galán Arte, Galan Arte"
    )

    jsonld = {
        "@context": "https://schema.org",
        "@type": ["VisualArtwork", "Product"],
        "name": art["title"],
        "description": art["description"] or art_desc,
        "image": art_img,
        "url": art_url,
        "artMedium": art["technique"],
        "genre": art["category"],
        "size": art["dimensions"],
        "creator": {
            "@type": "Person",
            "name": artist_name,
        },
        "brand": {
            "@type": "Brand",
            "name": gallery_name,
        },
    }
    if art_year:
        jsonld["dateCreated"] = art_year
    if art["status"] != "exhibicion":
        jsonld["offers"] = {
            "@type": "Offer",
            "url": art_url,
            "priceCurrency": "MXN",
            "price": f"{_gross_up_artwork_price(float(art['price_mxn']), settings):.2f}",
            "availability": (
                "https://schema.org/InStock"
                if art["status"] == "disponible"
                else "https://schema.org/SoldOut"
            ),
        }

    meta_id, tt_id = _get_pixel_ids(settings)
    return render_template(
        "index.html",
        seo_title=f"{art['title']} — {gallery_name} · Galán Arte",
        seo_description=art_desc,
        seo_keywords=keywords,
        seo_author=artist_name,
        seo_site_name=gallery_name,
        seo_og_type="product",
        seo_canonical=art_url,
        meta_pixel_id=meta_id,
        tiktok_pixel_id=tt_id,
        seo_og_image=art_img,
        seo_jsonld=jsonld,
        initial_artwork_slug=art["slug"],
        csrf_token=_get_csrf_token(),
    )


@public_bp.route("/robots.txt")
def robots_txt():
    base_url = _resolve_app_base_url()
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /obra/\n"
        "Disallow: /api/\n"
        "Disallow: /media/img/\n"
        "Disallow: /media/uploads/\n\n"
        f"Sitemap: {base_url}/sitemap.xml\n"
    )
    return Response(body, mimetype="text/plain; charset=utf-8")


@public_bp.route("/sitemap.xml")
def sitemap_xml():
    base_url = _resolve_app_base_url()
    conn = get_conn()
    try:
        require_login = get_setting(conn, "require_login", "false") == "true"
        rows = []
        if not require_login:
            rows = conn.execute(
                "SELECT slug, title, updated_at FROM artworks WHERE slug != '' AND deleted_at = '' "
                "ORDER BY featured DESC, display_order ASC, id ASC"
            ).fetchall()
    finally:
        conn.close()

    urls = [
        "  <url>\n"
        f"    <loc>{xml_escape(base_url + '/')}</loc>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>"
    ]
    for r in rows:
        lastmod = str(r["updated_at"] or "")[:10]
        loc = xml_escape(f"{base_url}/obra/{r['slug']}")
        img_loc = xml_escape(f"{base_url}/media/og-obra/{r['slug']}")
        img_title = xml_escape(r["title"] or "")
        lastmod_tag = f"    <lastmod>{xml_escape(lastmod)}</lastmod>\n" if lastmod else ""
        urls.append(
            "  <url>\n"
            f"    <loc>{loc}</loc>\n"
            f"{lastmod_tag}"
            "    <changefreq>weekly</changefreq>\n"
            "    <priority>0.8</priority>\n"
            "    <image:image>\n"
            f"      <image:loc>{img_loc}</image:loc>\n"
            f"      <image:title>{img_title}</image:title>\n"
            "    </image:image>\n"
            "  </url>"
        )

    xml_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )
    return Response(xml_doc, mimetype="application/xml; charset=utf-8")


@public_bp.route("/api/health")
def health():
    return jsonify({"status": "ok"})


@public_bp.route("/api/public-config")
def public_config():
    conn = get_conn()
    try:
        settings = get_settings(conn)
        user = _current_user(conn)
        meta_id, tt_id = _get_pixel_ids(settings)
        return jsonify(
            {
                "gallery_name": settings["gallery_name"],
                "gallery_tagline": settings["gallery_tagline"],
                "require_login": settings["require_login"] == "true",
                "require_email_verification": settings.get("require_email_verification", "false") == "true",
                "shipping_flat_mxn": float(settings["shipping_flat_mxn"] or 0),
                "shipping_insured_default": settings.get("shipping_insured_default", "true") == "true",
                "auto_generate_label": settings.get("auto_generate_label", "true") == "true",
                "mp_fee": _serialize_mp_fee(settings),
                "categories": get_categories(conn) or CATEGORIES,
                "mercadopago_enabled": is_mp_configured(),
                "mercadopago_sandbox": is_mp_sandbox(),
                "email_verification_enabled": is_email_configured(),
                "envia_enabled": is_envia_configured(),
                "artist": _serialize_artist(settings),
                "social": _serialize_social(settings),
                "meta_pixel_id": meta_id,
                "tiktok_pixel_id": tt_id,
                "csrf_token": _get_csrf_token(),
            }
        )
    finally:
        conn.close()


@public_bp.route("/api/promotions/unsubscribe/<token>")
@public_bp.route("/api/vip/unsubscribe/<token>")
def promo_unsubscribe(token: str):
    clean = str(token or "").strip()
    if not clean or len(clean) < 12:
        return Response("Enlace de baja inválido.", status=400, mimetype="text/plain; charset=utf-8")
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email FROM vip_subscribers WHERE unsubscribe_token = ?",
            (clean,),
        ).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE vip_subscribers SET is_active = 0, updated_at = ? WHERE id = ?",
                (utc_now(), row["id"]),
            )
            conn.execute(
                "UPDATE users SET marketing_opt_in = 0 WHERE LOWER(email) = LOWER(?)",
                (row["email"],),
            )
            conn.commit()
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
    finally:
        conn.close()
    safe_g = xml_escape(gallery_name)
    html_doc = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Baja confirmada — {safe_g}</title>
<style>body{{margin:0;padding:40px 18px;background:#0d0c0a;color:#f4efe6;font-family:Arial,sans-serif;text-align:center}}
.box{{max-width:440px;margin:0 auto;padding:28px;background:#161411;border:1px solid #352e22;border-radius:14px}}
a{{color:#e5c890}}</style></head><body><div class="box">
<h2 style="color:#e5c890;margin:0 0 10px">Suscripción cancelada</h2>
<p style="color:#d6cec0;font-size:14px">Ya no recibirás correos de promociones ni avisos de nuevas obras de {safe_g}.</p>
<p><a href="/">Volver a la galería</a></p></div></body></html>"""
    return Response(html_doc, mimetype="text/html; charset=utf-8")


@public_bp.route("/api/auth/me")
def auth_me():
    conn = get_conn()
    try:
        user = _current_user(conn)
    finally:
        conn.close()
    if user is None:
        return jsonify(
            {
                "authenticated": False,
                "user": None,
                "csrf_token": _get_csrf_token(),
            }
        )
    return jsonify(
        {
            "authenticated": True,
            "user": _serialize_user(user),
            "csrf_token": _get_csrf_token(),
        }
    )


@public_bp.route("/api/auth/login", methods=["POST"])
def auth_login():
    limited = _enforce_rate_limit("login_ip", limit=10, window_seconds=300)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"identifier", "password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    identifier = str(data.get("identifier", "")).strip().lower()
    password = str(data.get("password", ""))

    if not identifier or not password:
        return jsonify({"error": "Ingresa tu usuario o correo y tu contraseña."}), 400

    limited_id = _enforce_rate_limit("login_id", limit=8, window_seconds=900, key=f"{_client_ip()}:{identifier[:64]}")
    if limited_id:
        return limited_id

    conn = get_conn()
    try:
        row = conn.execute(
            """
            SELECT id, username, email, full_name, role, password_hash, is_active,
                   email_verified, session_version, totp_secret, totp_enabled, totp_last_step, created_at
              FROM users
             WHERE LOWER(username) = ? OR LOWER(email) = ?
            """,
            (identifier, identifier),
        ).fetchone()
        if row is None or not check_password_hash(row["password_hash"], password):
            _log_security_event("login_failed", identifier=identifier)
            return jsonify({"error": "Credenciales incorrectas."}), 401
        if not row["is_active"]:
            _log_security_event("login_inactive", user_id=row["id"])
            return jsonify({"error": "Tu cuenta se encuentra desactivada."}), 403

        is_2fa_enabled = bool(row["totp_enabled"] and row["totp_secret"])
        is_2fa_required = row["role"] in ("admin", "owner")

        if is_2fa_enabled or is_2fa_required:
            session.clear()
            session.permanent = True
            csrf_token = secrets.token_hex(32)
            session["csrf_token"] = csrf_token
            session["pending_2fa_uid"] = int(row["id"])
            session["pending_2fa_sv"] = int(row["session_version"] or 1)
            session["pending_2fa_exp"] = int(time.time()) + 600
            session["pending_2fa_attempts"] = 0
            if is_2fa_enabled:
                return jsonify({
                    "authenticated": False,
                    "totp_required": True,
                    "account_label": _mask_email(row["email"]),
                    "csrf_token": csrf_token,
                }), 200

            pending_secret = generate_totp_secret()
            session["pending_2fa_secret"] = pending_secret
            gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
            uri = build_otpauth_uri(pending_secret, row["email"], issuer=gallery_name)
            qr_data_uri = build_qr_data_uri(uri)
            return jsonify({
                "authenticated": False,
                "totp_setup_required": True,
                "qr_data_uri": qr_data_uri,
                "manual_secret": format_secret_groups(pending_secret),
                "account_label": _mask_email(row["email"]),
                "csrf_token": csrf_token,
            }), 200

        csrf_token = _start_user_session(row["id"], row["session_version"])
        _log_security_event("login_success", user_id=row["id"], role=row["role"])
        return jsonify({"authenticated": True, "user": _serialize_user(row), "csrf_token": csrf_token})
    finally:
        conn.close()


@public_bp.route("/api/auth/2fa/verify", methods=["POST"])
def auth_2fa_verify():
    limited = _enforce_rate_limit("totp_verify", limit=10, window_seconds=600)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"code"})
    if field_err:
        return jsonify({"error": field_err}), 400
    raw_code = str(data.get("code") or "").strip()
    if not raw_code:
        return jsonify({"error": "Ingresa tu código de 6 dígitos o un código de recuperación."}), 400

    uid = session.get("pending_2fa_uid")
    exp = int(session.get("pending_2fa_exp") or 0)
    sv = int(session.get("pending_2fa_sv") or 0)
    if not uid or int(time.time()) > exp:
        session.pop("pending_2fa_uid", None)
        session.pop("pending_2fa_exp", None)
        session.pop("pending_2fa_sv", None)
        session.pop("pending_2fa_secret", None)
        session.pop("pending_2fa_attempts", None)
        return jsonify({"error": "Tu sesión de verificación expiró. Inicia sesión nuevamente."}), 401

    limited_uid = _enforce_rate_limit("totp_uid", limit=8, window_seconds=600, key=f"uid:{uid}")
    if limited_uid:
        return limited_uid

    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_secret, totp_enabled, totp_last_step, created_at "
            "FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
        if row is None or not row["is_active"] or int(row["session_version"] or 1) != sv or not row["totp_enabled"]:
            session.clear()
            return jsonify({"error": "Sesión inválida. Inicia sesión nuevamente."}), 401

        ok, used_recovery = _verify_totp_or_recovery(conn, row, raw_code)
        if not ok:
            attempts = int(session.get("pending_2fa_attempts") or 0) + 1
            _log_security_event("totp_failed", user_id=row["id"], attempts=attempts)
            if attempts >= 5:
                session.pop("pending_2fa_uid", None)
                session.pop("pending_2fa_exp", None)
                session.pop("pending_2fa_sv", None)
                session.pop("pending_2fa_secret", None)
                session.pop("pending_2fa_attempts", None)
                _log_security_event("totp_lockout", user_id=row["id"])
                return jsonify(
                    {
                        "error": "Demasiados intentos fallidos de verificación 2FA. Inicia sesión nuevamente.",
                        "csrf_token": _get_csrf_token(),
                    }
                ), 429
            session["pending_2fa_attempts"] = attempts
            return jsonify({"error": "Código inválido o ya utilizado."}), 401

        csrf_token = _start_user_session(row["id"], row["session_version"])
        _log_security_event("totp_login_success", user_id=row["id"], role=row["role"], recovery=used_recovery)
        return jsonify({
            "authenticated": True,
            "user": _serialize_user(row),
            "used_recovery_code": used_recovery,
            "csrf_token": csrf_token,
        }), 200
    finally:
        conn.close()


@public_bp.route("/api/auth/2fa/setup-confirm", methods=["POST"])
def auth_2fa_setup_confirm():
    limited = _enforce_rate_limit("totp_setup", limit=10, window_seconds=600)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"code"})
    if field_err:
        return jsonify({"error": field_err}), 400
    code = re.sub(r"\s+", "", str(data.get("code") or ""))
    if not re.match(r"^\d{6}$", code):
        return jsonify({"error": "Ingresa el código numérico de 6 dígitos de tu app Authenticator."}), 400

    uid = session.get("pending_2fa_uid")
    exp = int(session.get("pending_2fa_exp") or 0)
    sv = int(session.get("pending_2fa_sv") or 0)
    pending_secret = str(session.get("pending_2fa_secret") or "")
    if not uid or not pending_secret or int(time.time()) > exp:
        session.clear()
        return jsonify({"error": "La configuración 2FA expiró. Inicia sesión nuevamente.", "csrf_token": _get_csrf_token()}), 401

    limited_uid = _enforce_rate_limit("totp_uid", limit=8, window_seconds=600, key=f"uid:{uid}")
    if limited_uid:
        return limited_uid

    matched_step = verify_totp(pending_secret, code, last_step=0)
    if matched_step is None:
        attempts = int(session.get("pending_2fa_attempts") or 0) + 1
        if attempts >= 5:
            session.pop("pending_2fa_uid", None)
            session.pop("pending_2fa_exp", None)
            session.pop("pending_2fa_sv", None)
            session.pop("pending_2fa_secret", None)
            session.pop("pending_2fa_attempts", None)
            _log_security_event("totp_lockout", user_id=uid)
            return jsonify(
                {
                    "error": "Demasiados intentos fallidos de verificación 2FA. Inicia sesión nuevamente.",
                    "csrf_token": _get_csrf_token(),
                }
            ), 429
        session["pending_2fa_attempts"] = attempts
        return jsonify({"error": "El código no coincide. Verifica la hora de tu celular e inténtalo de nuevo."}), 400

    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, session_version, totp_enabled "
            "FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
        if row is None or not row["is_active"] or int(row["session_version"] or 1) != sv:
            session.clear()
            return jsonify({"error": "Sesión inválida. Inicia sesión nuevamente."}), 401

        conn.execute(
            "UPDATE users SET totp_secret = ?, totp_enabled = 1, totp_last_step = ? WHERE id = ?",
            (pending_secret, matched_step, row["id"]),
        )
        recovery_codes = _issue_recovery_codes(conn, row["id"])
        conn.commit()

        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, created_at FROM users WHERE id = ?",
            (row["id"],),
        ).fetchone()
        csrf_token = _start_user_session(updated["id"], updated["session_version"])
        _log_security_event("totp_enabled", user_id=updated["id"], role=updated["role"])
        return jsonify({
            "authenticated": True,
            "user": _serialize_user(updated),
            "recovery_codes": recovery_codes,
            "csrf_token": csrf_token,
        }), 200
    finally:
        conn.close()


@public_bp.route("/api/auth/register", methods=["POST"])
def auth_register():
    limited = _enforce_rate_limit("register_ip", limit=12, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(
        data, {"full_name", "username", "email", "password", "accept_terms", "marketing_opt_in"}
    )
    if field_err:
        return jsonify({"error": field_err}), 400
    full_name = str(data.get("full_name", "")).strip()
    username = str(data.get("username", "")).strip().lower()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    accept_terms = _parse_bool(data.get("accept_terms", False))
    marketing_opt_in = 1 if _parse_bool(data.get("marketing_opt_in", False)) else 0

    if not accept_terms:
        return jsonify({"error": "Debes aceptar los Términos y Condiciones para crear tu cuenta."}), 400

    if len(full_name) < 2:
        return jsonify({"error": "Ingresa tu nombre completo."}), 400
    if not _clean_username(username):
        return jsonify(
            {"error": "El usuario debe tener entre 3 y 32 caracteres (letras, números, punto, guión)."}
        ), 400
    if not _clean_email(email):
        return jsonify({"error": "Ingresa un correo electrónico válido."}), 400
    if len(password) < 8:
        return jsonify({"error": "La contraseña debe tener al menos 8 caracteres."}), 400

    conn = get_conn()
    try:
        exists = conn.execute(
            "SELECT id FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
            (username, email),
        ).fetchone()
        if exists is not None:
            return jsonify({"error": "Ese usuario o correo ya está registrado."}), 409

        require_otp = get_setting(conn, "require_email_verification", "false") == "true"

        # Registro directo cuando la verificación por correo está desactivada
        if not require_otp:
            now_str = _fmt_utc(datetime.now(timezone.utc))
            pw_hash = generate_password_hash(password, method="scrypt")
            cur = conn.execute(
                """
                INSERT INTO users (
                    username, email, full_name, role, password_hash, is_active, email_verified,
                    terms_accepted_at, marketing_opt_in, created_at
                )
                VALUES (?, ?, ?, 'cliente', ?, 1, 0, ?, ?, ?)
                """,
                (username, email, full_name, pw_hash, now_str, marketing_opt_in, now_str),
            )
            if marketing_opt_in:
                upsert_vip_subscriber(conn, email, full_name=full_name, source="registro", is_active=1)
            conn.commit()
            user_row = conn.execute(
                "SELECT id, username, email, full_name, role, is_active, email_verified, "
                "session_version, totp_enabled, marketing_opt_in, terms_accepted_at, created_at "
                "FROM users WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
            csrf_token = _start_user_session(user_row["id"], user_row["session_version"])
            return jsonify({
                "authenticated": True,
                "verification_required": False,
                "user": _serialize_user(user_row),
                "csrf_token": csrf_token,
            }), 201

        if not is_email_configured():
            return jsonify(
                {
                    "error": "El envío de códigos por correo aún no está configurado en el servidor "
                             "(falta configurar SMTP o RESEND_API_KEY en .env)."
                }
            ), 503

        now_dt = datetime.now(timezone.utc)
        recent = conn.execute(
            "SELECT created_at FROM email_verifications WHERE email = ? ORDER BY id DESC LIMIT 1",
            (email,),
        ).fetchone()
        if recent is not None:
            elapsed = (now_dt - _parse_utc(recent["created_at"])).total_seconds()
            if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                wait = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed) + 1
                return jsonify(
                    {
                        "error": f"Espera {wait} segundos antes de solicitar otro código.",
                        "retry_after": wait,
                    }
                ), 429

        code = f"{secrets.randbelow(1000000):06d}"
        code_hash = _hash_otp(email, code)
        pw_hash = generate_password_hash(password, method="scrypt")
        now_str = _fmt_utc(now_dt)
        expires_str = _fmt_utc(now_dt + timedelta(minutes=OTP_EXPIRES_MINUTES))
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")

        conn.execute("DELETE FROM email_verifications WHERE email = ?", (email,))
        cur = conn.execute(
            """
            INSERT INTO email_verifications (
                email, username, full_name, password_hash, code_hash, attempts,
                terms_accepted, marketing_opt_in, expires_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?, ?)
            """,
            (email, username, full_name, pw_hash, code_hash, marketing_opt_in, expires_str, now_str),
        )
        verif_id = cur.lastrowid
        conn.commit()

        try:
            send_verification_email(
                to_email=email,
                full_name=full_name,
                code=code,
                gallery_name=gallery_name,
                expires_minutes=OTP_EXPIRES_MINUTES,
            )
        except MailerError as exc:
            conn.execute("DELETE FROM email_verifications WHERE id = ?", (verif_id,))
            conn.commit()
            return jsonify({"error": str(exc)}), 502

        return jsonify(
            {
                "verification_required": True,
                "email": email,
                "expires_minutes": OTP_EXPIRES_MINUTES,
                "cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
            }
        ), 200
    finally:
        conn.close()


@public_bp.route("/api/auth/register/verify", methods=["POST"])
def auth_register_verify():
    limited = _enforce_rate_limit("register_verify", limit=12, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"email", "code"})
    if field_err:
        return jsonify({"error": field_err}), 400
    email = str(data.get("email", "")).strip().lower()
    code = str(data.get("code", "")).strip()

    if not _clean_email(email):
        return jsonify({"error": "Correo electrónico inválido."}), 400
    if not re.match(r"^\d{6}$", code):
        return jsonify({"error": "Ingresa el código numérico de 6 dígitos."}), 400

    conn = get_conn()
    try:
        pending = conn.execute(
            "SELECT * FROM email_verifications WHERE email = ? ORDER BY id DESC LIMIT 1",
            (email,),
        ).fetchone()
        if pending is None:
            return jsonify({"error": "No hay un código pendiente para este correo. Regístrate nuevamente."}), 404

        now_dt = datetime.now(timezone.utc)
        if now_dt > _parse_utc(pending["expires_at"]):
            conn.execute("DELETE FROM email_verifications WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "El código expiró. Solicita uno nuevo."}), 410

        if int(pending["attempts"]) >= OTP_MAX_ATTEMPTS:
            conn.execute("DELETE FROM email_verifications WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429

        expected_hash = pending["code_hash"]
        provided_hash = _hash_otp(email, code)
        if not hmac.compare_digest(expected_hash, provided_hash):
            new_attempts = int(pending["attempts"]) + 1
            if new_attempts >= OTP_MAX_ATTEMPTS:
                conn.execute("DELETE FROM email_verifications WHERE id = ?", (pending["id"],))
                conn.commit()
                return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429
            conn.execute(
                "UPDATE email_verifications SET attempts = ? WHERE id = ?",
                (new_attempts, pending["id"]),
            )
            conn.commit()
            remaining = OTP_MAX_ATTEMPTS - new_attempts
            return jsonify(
                {"error": f"Código incorrecto. Te quedan {remaining} intento(s)."}
            ), 400

        exists = conn.execute(
            "SELECT id FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
            (pending["username"].lower(), email),
        ).fetchone()
        if exists is not None:
            conn.execute("DELETE FROM email_verifications WHERE email = ?", (email,))
            conn.commit()
            return jsonify({"error": "Ese usuario o correo ya fue registrado."}), 409

        p_keys = pending.keys()
        p_mkt = int(pending["marketing_opt_in"] or 0) if "marketing_opt_in" in p_keys else 0
        now_str = _fmt_utc(now_dt)
        cur = conn.execute(
            """
            INSERT INTO users (
                username, email, full_name, role, password_hash, is_active, email_verified,
                terms_accepted_at, marketing_opt_in, created_at
            )
            VALUES (?, ?, ?, 'cliente', ?, 1, 1, ?, ?, ?)
            """,
            (
                pending["username"],
                email,
                pending["full_name"],
                pending["password_hash"],
                now_str,
                p_mkt,
                now_str,
            ),
        )
        if p_mkt:
            upsert_vip_subscriber(
                conn, email, full_name=pending["full_name"], source="registro", is_active=1
            )
        conn.execute("DELETE FROM email_verifications WHERE email = ?", (email,))
        conn.commit()

        user_row = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, marketing_opt_in, terms_accepted_at, created_at "
            "FROM users WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
        csrf_token = _start_user_session(user_row["id"], user_row["session_version"])
        return jsonify({
            "authenticated": True,
            "user": _serialize_user(user_row),
            "csrf_token": csrf_token,
        }), 201
    finally:
        conn.close()


@public_bp.route("/api/auth/register/resend", methods=["POST"])
def auth_register_resend():
    limited = _enforce_rate_limit("register_resend", limit=10, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    if not _clean_email(email):
        return jsonify({"error": "Correo electrónico inválido."}), 400
    if not is_email_configured():
        return jsonify({"error": "El envío de correos no está configurado en el servidor."}), 503

    conn = get_conn()
    try:
        pending = conn.execute(
            "SELECT * FROM email_verifications WHERE email = ? ORDER BY id DESC LIMIT 1",
            (email,),
        ).fetchone()
        if pending is None:
            return jsonify({"error": "No hay un registro pendiente para ese correo."}), 404

        now_dt = datetime.now(timezone.utc)
        elapsed = (now_dt - _parse_utc(pending["created_at"])).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
            wait = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed) + 1
            return jsonify(
                {
                    "error": f"Espera {wait} segundos para reenviar el código.",
                    "retry_after": wait,
                }
            ), 429

        code = f"{secrets.randbelow(1000000):06d}"
        code_hash = _hash_otp(email, code)
        now_str = _fmt_utc(now_dt)
        expires_str = _fmt_utc(now_dt + timedelta(minutes=OTP_EXPIRES_MINUTES))
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")

        try:
            send_verification_email(
                to_email=email,
                full_name=pending["full_name"],
                code=code,
                gallery_name=gallery_name,
                expires_minutes=OTP_EXPIRES_MINUTES,
            )
        except MailerError as exc:
            return jsonify({"error": str(exc)}), 502

        conn.execute(
            """
            UPDATE email_verifications
               SET code_hash = ?, attempts = 0, expires_at = ?, created_at = ?
             WHERE id = ?
            """,
            (code_hash, expires_str, now_str, pending["id"]),
        )
        conn.commit()
        return jsonify({"ok": True, "cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS}), 200
    finally:
        conn.close()


@public_bp.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.clear()
    return jsonify({"ok": True, "csrf_token": _get_csrf_token()})


@public_bp.route("/api/auth/password-reset/request", methods=["POST"])
def password_reset_request():
    limited = _enforce_rate_limit("pwreset_req", limit=10, window_seconds=900)
    if limited:
        return limited
    if not is_email_configured():
        return jsonify(
            {
                "error": "El envío de códigos por correo aún no está configurado en el servidor "
                         "(falta configurar SMTP o RESEND_API_KEY en .env)."
            }
        ), 503

    data = request.get_json(silent=True) or {}
    identifier = str(data.get("identifier", "")).strip().lower()
    if not identifier:
        return jsonify({"error": "Ingresa tu usuario o correo electrónico registrado."}), 400

    generic_resp = {
        "ok": True,
        "message": "Si existe una cuenta asociada, te enviamos un código de 6 dígitos a tu correo registrado.",
        "cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
    }

    conn = get_conn()
    try:
        user = conn.execute(
            """
            SELECT id, username, email, full_name, is_active
              FROM users
             WHERE (LOWER(email) = ? OR LOWER(username) = ?) AND is_active = 1
            """,
            (identifier, identifier),
        ).fetchone()
        if user is None or not _clean_email(user["email"]) or user["email"].lower().endswith(".local"):
            return jsonify(generic_resp), 200

        now_dt = datetime.now(timezone.utc)
        recent = conn.execute(
            "SELECT created_at FROM password_resets WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if recent is not None:
            elapsed = (now_dt - _parse_utc(recent["created_at"])).total_seconds()
            if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                wait = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed) + 1
                return jsonify(
                    {
                        "error": f"Espera {wait} segundos antes de solicitar otro código.",
                        "retry_after": wait,
                    }
                ), 429

        code = f"{secrets.randbelow(1000000):06d}"
        code_hash = _hash_otp(f"reset:{user['id']}", code)
        now_str = _fmt_utc(now_dt)
        expires_str = _fmt_utc(now_dt + timedelta(minutes=OTP_EXPIRES_MINUTES))
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")

        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user["id"],))
        cur = conn.execute(
            """
            INSERT INTO password_resets (user_id, email, code_hash, attempts, expires_at, created_at)
            VALUES (?, ?, ?, 0, ?, ?)
            """,
            (user["id"], user["email"], code_hash, expires_str, now_str),
        )
        reset_id = cur.lastrowid
        conn.commit()

        try:
            send_password_reset_email(
                to_email=user["email"],
                full_name=user["full_name"],
                code=code,
                gallery_name=gallery_name,
                expires_minutes=OTP_EXPIRES_MINUTES,
            )
        except MailerError as exc:
            conn.execute("DELETE FROM password_resets WHERE id = ?", (reset_id,))
            conn.commit()
            return jsonify({"error": str(exc)}), 502

        return jsonify(generic_resp), 200
    finally:
        conn.close()


@public_bp.route("/api/auth/password-reset/confirm", methods=["POST"])
def password_reset_confirm():
    limited = _enforce_rate_limit("pwreset_confirm", limit=12, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"identifier", "code", "new_password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    identifier = str(data.get("identifier", "")).strip().lower()
    code = str(data.get("code", "")).strip()
    new_password = str(data.get("new_password", ""))

    if not identifier:
        return jsonify({"error": "Falta tu usuario o correo electrónico."}), 400
    if not re.match(r"^\d{6}$", code):
        return jsonify({"error": "Ingresa el código numérico de 6 dígitos."}), 400
    if len(new_password) < 8:
        return jsonify({"error": "La nueva contraseña debe tener al menos 8 caracteres."}), 400

    conn = get_conn()
    try:
        user = conn.execute(
            """
            SELECT id, username, email, full_name, role, is_active, email_verified, created_at
              FROM users
             WHERE (LOWER(email) = ? OR LOWER(username) = ?) AND is_active = 1
            """,
            (identifier, identifier),
        ).fetchone()
        if user is None:
            return jsonify({"error": "Código inválido o expirado."}), 400

        pending = conn.execute(
            "SELECT * FROM password_resets WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if pending is None:
            return jsonify({"error": "No hay una solicitud activa. Solicita un nuevo código."}), 404

        now_dt = datetime.now(timezone.utc)
        if now_dt > _parse_utc(pending["expires_at"]):
            conn.execute("DELETE FROM password_resets WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "El código expiró. Solicita uno nuevo."}), 410

        if int(pending["attempts"]) >= OTP_MAX_ATTEMPTS:
            conn.execute("DELETE FROM password_resets WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429

        provided_hash = _hash_otp(f"reset:{user['id']}", code)
        if not hmac.compare_digest(pending["code_hash"], provided_hash):
            new_attempts = int(pending["attempts"]) + 1
            if new_attempts >= OTP_MAX_ATTEMPTS:
                conn.execute("DELETE FROM password_resets WHERE id = ?", (pending["id"],))
                conn.commit()
                return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429
            conn.execute(
                "UPDATE password_resets SET attempts = ? WHERE id = ?",
                (new_attempts, pending["id"]),
            )
            conn.commit()
            remaining = OTP_MAX_ATTEMPTS - new_attempts
            return jsonify({"error": f"Código incorrecto. Te quedan {remaining} intento(s)."}), 400

        new_hash = generate_password_hash(new_password, method="scrypt")
        conn.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
            (new_hash, user["id"]),
        )
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user["id"],))
        conn.commit()
        refreshed = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_secret, totp_enabled, marketing_opt_in, terms_accepted_at, created_at "
            "FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
        is_2fa_enabled = bool(refreshed["totp_enabled"] and refreshed["totp_secret"])
        is_2fa_required = refreshed["role"] in ("admin", "owner")
        if is_2fa_enabled or is_2fa_required:
            session.clear()
            session.permanent = True
            csrf_token = secrets.token_hex(32)
            session["csrf_token"] = csrf_token
            session["pending_2fa_uid"] = int(refreshed["id"])
            session["pending_2fa_sv"] = int(refreshed["session_version"] or 1)
            session["pending_2fa_exp"] = int(time.time()) + 600
            session["pending_2fa_attempts"] = 0
            _log_security_event("password_reset_2fa_pending", user_id=refreshed["id"])
            if is_2fa_enabled:
                return jsonify(
                    {
                        "authenticated": False,
                        "totp_required": True,
                        "account_label": _mask_email(refreshed["email"]),
                        "csrf_token": csrf_token,
                    }
                ), 200
            pending_secret = generate_totp_secret()
            session["pending_2fa_secret"] = pending_secret
            gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
            uri = build_otpauth_uri(pending_secret, refreshed["email"], issuer=gallery_name)
            qr_data_uri = build_qr_data_uri(uri)
            return jsonify(
                {
                    "authenticated": False,
                    "totp_setup_required": True,
                    "qr_data_uri": qr_data_uri,
                    "manual_secret": format_secret_groups(pending_secret),
                    "account_label": _mask_email(refreshed["email"]),
                    "csrf_token": csrf_token,
                }
            ), 200

        csrf_token = _start_user_session(refreshed["id"], refreshed["session_version"])
        _log_security_event("password_reset", user_id=refreshed["id"])
        return jsonify({"authenticated": True, "user": _serialize_user(refreshed), "csrf_token": csrf_token}), 200
    finally:
        conn.close()


@public_bp.route("/api/account/profile", methods=["PATCH"])
@require_auth
def account_update_profile():
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"full_name", "marketing_opt_in"})
    if field_err:
        return jsonify({"error": field_err}), 400
    has_name = "full_name" in data
    has_opt_in = "marketing_opt_in" in data
    if not has_name and not has_opt_in:
        return jsonify({"error": "No se enviaron cambios para actualizar."}), 400

    full_name = ""
    if has_name:
        full_name = re.sub(r"\s+", " ", str(data.get("full_name") or "").strip())
        if len(full_name) < 2 or len(full_name) > 80:
            return jsonify({"error": "El nombre real debe tener entre 2 y 80 caracteres."}), 400

    conn = get_conn()
    try:
        user = _current_user(conn)
        target_name = full_name if has_name else user["full_name"]
        if has_opt_in:
            opt_in = 1 if _parse_bool(data.get("marketing_opt_in")) else 0
            conn.execute(
                "UPDATE users SET full_name = ?, marketing_opt_in = ? WHERE id = ?",
                (target_name, opt_in, user["id"]),
            )
            if opt_in:
                upsert_vip_subscriber(
                    conn, user["email"], full_name=target_name, source="cuenta", is_active=1
                )
            else:
                conn.execute(
                    "UPDATE vip_subscribers SET is_active = 0, updated_at = ? WHERE LOWER(email) = LOWER(?)",
                    (utc_now(), user["email"]),
                )
        else:
            conn.execute("UPDATE users SET full_name = ? WHERE id = ?", (target_name, user["id"]))
        conn.commit()
        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, marketing_opt_in, terms_accepted_at, created_at "
            "FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
        return jsonify({"user": _serialize_user(updated)})
    finally:
        conn.close()


@public_bp.route("/api/account/email/request", methods=["POST"])
@require_auth
def account_email_request():
    limited = _enforce_rate_limit("emailchg_req", limit=10, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"new_email", "current_password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    new_email = str(data.get("new_email") or "").strip().lower()
    current_password = str(data.get("current_password") or "")

    if not _clean_email(new_email):
        return jsonify({"error": "Ingresa un correo electrónico válido."}), 400
    if not current_password:
        return jsonify({"error": "Ingresa tu contraseña actual para confirmar el cambio."}), 400

    conn = get_conn()
    try:
        session_user = _current_user(conn)
        user_row = conn.execute(
            "SELECT id, username, email, full_name, role, password_hash, is_active, email_verified, created_at "
            "FROM users WHERE id = ?",
            (session_user["id"],),
        ).fetchone()
        if not check_password_hash(user_row["password_hash"], current_password):
            return jsonify({"error": "La contraseña actual es incorrecta."}), 401
        if new_email == user_row["email"].strip().lower():
            return jsonify({"error": "El nuevo correo debe ser diferente al actual."}), 400

        taken = conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = ? AND id != ?",
            (new_email, user_row["id"]),
        ).fetchone()
        if taken is not None:
            return jsonify({"error": "Ese correo electrónico ya está registrado en otra cuenta."}), 409

        if not is_email_configured():
            conn.execute(
                "UPDATE users SET email = ?, email_verified = 0 WHERE id = ?",
                (new_email, user_row["id"]),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT id, username, email, full_name, role, is_active, email_verified, created_at "
                "FROM users WHERE id = ?",
                (user_row["id"],),
            ).fetchone()
            return jsonify({"verification_required": False, "user": _serialize_user(updated)}), 200

        now_dt = datetime.now(timezone.utc)
        recent = conn.execute(
            "SELECT created_at FROM email_change_requests WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_row["id"],),
        ).fetchone()
        if recent is not None:
            elapsed = (now_dt - _parse_utc(recent["created_at"])).total_seconds()
            if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                wait = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed) + 1
                return jsonify(
                    {
                        "error": f"Espera {wait} segundos antes de solicitar otro código.",
                        "retry_after": wait,
                    }
                ), 429

        code = f"{secrets.randbelow(1000000):06d}"
        code_hash = _hash_otp(f"emailchg:{user_row['id']}:{new_email}", code)
        now_str = _fmt_utc(now_dt)
        expires_str = _fmt_utc(now_dt + timedelta(minutes=OTP_EXPIRES_MINUTES))
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")

        conn.execute("DELETE FROM email_change_requests WHERE user_id = ?", (user_row["id"],))
        cur = conn.execute(
            """
            INSERT INTO email_change_requests (user_id, new_email, code_hash, attempts, expires_at, created_at)
            VALUES (?, ?, ?, 0, ?, ?)
            """,
            (user_row["id"], new_email, code_hash, expires_str, now_str),
        )
        req_id = cur.lastrowid
        conn.commit()

        try:
            send_email_change_code(
                to_email=new_email,
                full_name=user_row["full_name"],
                code=code,
                gallery_name=gallery_name,
                expires_minutes=OTP_EXPIRES_MINUTES,
            )
        except MailerError as exc:
            conn.execute("DELETE FROM email_change_requests WHERE id = ?", (req_id,))
            conn.commit()
            return jsonify({"error": str(exc)}), 502

        return jsonify(
            {
                "verification_required": True,
                "new_email": new_email,
                "cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
            }
        ), 200
    finally:
        conn.close()


@public_bp.route("/api/account/email/confirm", methods=["POST"])
@require_auth
def account_email_confirm():
    limited = _enforce_rate_limit("emailchg_confirm", limit=10, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"code"})
    if field_err:
        return jsonify({"error": field_err}), 400
    code = str(data.get("code") or "").strip()
    if not re.match(r"^\d{6}$", code):
        return jsonify({"error": "Ingresa el código numérico de 6 dígitos."}), 400

    conn = get_conn()
    try:
        user = _current_user(conn)
        pending = conn.execute(
            "SELECT * FROM email_change_requests WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if pending is None:
            return jsonify({"error": "No hay un cambio de correo pendiente."}), 404

        now_dt = datetime.now(timezone.utc)
        if now_dt > _parse_utc(pending["expires_at"]):
            conn.execute("DELETE FROM email_change_requests WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "El código expiró. Solicita el cambio nuevamente."}), 410

        if int(pending["attempts"]) >= OTP_MAX_ATTEMPTS:
            conn.execute("DELETE FROM email_change_requests WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429

        provided_hash = _hash_otp(f"emailchg:{user['id']}:{pending['new_email']}", code)
        if not hmac.compare_digest(pending["code_hash"], provided_hash):
            new_attempts = int(pending["attempts"]) + 1
            if new_attempts >= OTP_MAX_ATTEMPTS:
                conn.execute("DELETE FROM email_change_requests WHERE id = ?", (pending["id"],))
                conn.commit()
                return jsonify({"error": "Demasiados intentos fallidos. Solicita un nuevo código."}), 429
            conn.execute(
                "UPDATE email_change_requests SET attempts = ? WHERE id = ?",
                (new_attempts, pending["id"]),
            )
            conn.commit()
            remaining = OTP_MAX_ATTEMPTS - new_attempts
            return jsonify({"error": f"Código incorrecto. Te quedan {remaining} intento(s)."}), 400

        taken = conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = ? AND id != ?",
            (pending["new_email"].lower(), user["id"]),
        ).fetchone()
        if taken is not None:
            conn.execute("DELETE FROM email_change_requests WHERE id = ?", (pending["id"],))
            conn.commit()
            return jsonify({"error": "Ese correo ya fue registrado por otra cuenta."}), 409

        conn.execute(
            "UPDATE users SET email = ?, email_verified = 1 WHERE id = ?",
            (pending["new_email"], user["id"]),
        )
        conn.execute("DELETE FROM email_change_requests WHERE user_id = ?", (user["id"],))
        conn.commit()

        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, created_at "
            "FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
        return jsonify({"user": _serialize_user(updated)}), 200
    finally:
        conn.close()


@public_bp.route("/api/account/password", methods=["POST"])
@require_auth
def account_change_password():
    limited = _enforce_rate_limit("pwchg", limit=10, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"current_password", "new_password", "confirm_password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    current_password = str(data.get("current_password") or "")
    new_password = str(data.get("new_password") or "")
    confirm_password = str(data.get("confirm_password") or "")

    if not current_password:
        return jsonify({"error": "Ingresa tu contraseña actual."}), 400
    if len(new_password) < 8:
        return jsonify({"error": "La nueva contraseña debe tener al menos 8 caracteres."}), 400
    if new_password != confirm_password:
        return jsonify({"error": "La confirmación de la nueva contraseña no coincide."}), 400
    if new_password == current_password:
        return jsonify({"error": "La nueva contraseña debe ser diferente a la actual."}), 400

    conn = get_conn()
    try:
        session_user = _current_user(conn)
        user_row = conn.execute(
            "SELECT id, password_hash FROM users WHERE id = ?",
            (session_user["id"],),
        ).fetchone()
        if not check_password_hash(user_row["password_hash"], current_password):
            return jsonify({"error": "La contraseña actual es incorrecta."}), 401

        new_hash = generate_password_hash(new_password, method="scrypt")
        conn.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
            (new_hash, user_row["id"]),
        )
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_row["id"],))
        conn.commit()
        new_sv = conn.execute("SELECT session_version FROM users WHERE id = ?", (user_row["id"],)).fetchone()["session_version"]
        session["sv"] = int(new_sv)
        session["csrf_token"] = secrets.token_hex(32)
        _log_security_event("password_changed", user_id=user_row["id"])
        return jsonify({"ok": True, "csrf_token": session["csrf_token"]}), 200
    finally:
        conn.close()


@public_bp.route("/api/account/2fa")
@require_auth
def account_2fa_status():
    conn = get_conn()
    try:
        user = _current_user(conn)
        remaining = conn.execute(
            "SELECT COUNT(*) AS cnt FROM totp_recovery_codes WHERE user_id = ? AND used_at = ''",
            (user["id"],),
        ).fetchone()["cnt"]
        return jsonify({
            "totp_enabled": bool(user["totp_enabled"]),
            "totp_required": user["role"] in ("admin", "owner"),
            "recovery_codes_remaining": int(remaining or 0),
        })
    finally:
        conn.close()


@public_bp.route("/api/account/2fa/setup", methods=["POST"])
@require_auth
def account_2fa_setup():
    limited = _enforce_rate_limit("acct_2fa_setup", limit=10, window_seconds=900)
    if limited:
        return limited
    conn = get_conn()
    try:
        user = _current_user(conn)
        if user["totp_enabled"]:
            return jsonify({"error": "La verificación en 2 pasos ya está activa en tu cuenta."}), 409
        secret = generate_totp_secret()
        session["account_2fa_secret"] = secret
        gallery_name = get_setting(conn, "gallery_name", "Galería Galán")
        uri = build_otpauth_uri(secret, user["email"], issuer=gallery_name)
        return jsonify({
            "qr_data_uri": build_qr_data_uri(uri),
            "manual_secret": format_secret_groups(secret),
            "account_label": user["email"],
        })
    finally:
        conn.close()


@public_bp.route("/api/account/2fa/enable", methods=["POST"])
@require_auth
def account_2fa_enable():
    limited = _enforce_rate_limit("acct_2fa_enable", limit=10, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"code", "current_password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    code = re.sub(r"\s+", "", str(data.get("code") or ""))
    current_password = str(data.get("current_password") or "")
    secret = str(session.get("account_2fa_secret") or "")
    if not secret:
        return jsonify({"error": "Primero genera tu código QR para activar 2FA."}), 400
    if not current_password:
        return jsonify({"error": "Ingresa tu contraseña actual."}), 400
    if not re.match(r"^\d{6}$", code):
        return jsonify({"error": "Ingresa el código numérico de 6 dígitos."}), 400

    conn = get_conn()
    try:
        session_user = _current_user(conn)
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE id = ?", (session_user["id"],)
        ).fetchone()
        if not check_password_hash(row["password_hash"], current_password):
            return jsonify({"error": "La contraseña actual es incorrecta."}), 401

        matched_step = verify_totp(secret, code, last_step=0)
        if matched_step is None:
            return jsonify({"error": "Código inválido. Revisa la hora de tu celular e inténtalo de nuevo."}), 400

        conn.execute(
            "UPDATE users SET totp_secret = ?, totp_enabled = 1, totp_last_step = ? WHERE id = ?",
            (secret, matched_step, session_user["id"]),
        )
        codes = _issue_recovery_codes(conn, session_user["id"])
        conn.commit()
        session.pop("account_2fa_secret", None)

        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, created_at FROM users WHERE id = ?",
            (session_user["id"],),
        ).fetchone()
        _log_security_event("totp_enabled", user_id=updated["id"], role=updated["role"])
        return jsonify({"user": _serialize_user(updated), "recovery_codes": codes}), 200
    finally:
        conn.close()


@public_bp.route("/api/account/2fa/recovery", methods=["POST"])
@require_auth
def account_2fa_regenerate_recovery():
    limited = _enforce_rate_limit("acct_2fa_recovery", limit=6, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"current_password"})
    if field_err:
        return jsonify({"error": field_err}), 400
    current_password = str(data.get("current_password") or "")
    if not current_password:
        return jsonify({"error": "Ingresa tu contraseña actual."}), 400

    conn = get_conn()
    try:
        session_user = _current_user(conn)
        row = conn.execute(
            "SELECT id, password_hash, totp_enabled FROM users WHERE id = ?", (session_user["id"],)
        ).fetchone()
        if not row["totp_enabled"]:
            return jsonify({"error": "Primero activa la verificación en 2 pasos."}), 400
        if not check_password_hash(row["password_hash"], current_password):
            return jsonify({"error": "La contraseña actual es incorrecta."}), 401

        codes = _issue_recovery_codes(conn, session_user["id"])
        conn.commit()
        _log_security_event("totp_recovery_regenerated", user_id=session_user["id"])
        return jsonify({"recovery_codes": codes}), 200
    finally:
        conn.close()


@public_bp.route("/api/account/2fa/disable", methods=["POST"])
@require_auth
def account_2fa_disable():
    limited = _enforce_rate_limit("acct_2fa_disable", limit=8, window_seconds=900)
    if limited:
        return limited
    data = request.get_json(silent=True) or {}
    field_err = _check_allowed_fields(data, {"current_password", "code"})
    if field_err:
        return jsonify({"error": field_err}), 400
    current_password = str(data.get("current_password") or "")
    raw_code = str(data.get("code") or "").strip()

    conn = get_conn()
    try:
        session_user = _current_user(conn)
        if session_user["role"] in ("admin", "owner"):
            return jsonify(
                {"error": "La verificación en 2 pasos es obligatoria para cuentas de administración y dueño."}
            ), 403
        row = conn.execute(
            "SELECT id, password_hash, totp_secret, totp_enabled, totp_last_step FROM users WHERE id = ?",
            (session_user["id"],),
        ).fetchone()
        if not row["totp_enabled"]:
            return jsonify({"error": "La verificación en 2 pasos no está activa."}), 400
        if not check_password_hash(row["password_hash"], current_password):
            return jsonify({"error": "La contraseña actual es incorrecta."}), 401
        ok, _ = _verify_totp_or_recovery(conn, row, raw_code)
        if not ok:
            return jsonify({"error": "Código 2FA inválido."}), 401

        conn.execute(
            "UPDATE users SET totp_secret = '', totp_enabled = 0, totp_last_step = 0 WHERE id = ?",
            (session_user["id"],),
        )
        conn.execute("DELETE FROM totp_recovery_codes WHERE user_id = ?", (session_user["id"],))
        conn.commit()
        updated = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, created_at FROM users WHERE id = ?",
            (session_user["id"],),
        ).fetchone()
        _log_security_event("totp_disabled", user_id=session_user["id"])
        return jsonify({"user": _serialize_user(updated)}), 200
    finally:
        conn.close()
