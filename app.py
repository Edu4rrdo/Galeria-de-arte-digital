"""Punto de entrada Flask de Galería Galán: configuración, seguridad, errores y blueprints."""

import hmac
import os
import secrets
import sys
from datetime import timedelta
from urllib.parse import urlparse

from dotenv import load_dotenv
from flask import Flask, jsonify, request, session
from PIL import Image
from werkzeug.middleware.proxy_fix import ProxyFix

import backend.core as core
from backend.core import _get_cached_pixel_ids, _log_security_event
from backend.data.db import BASE_DIR, get_conn, init_db, purge_expired_artworks
from backend.routes import ALL_BLUEPRINTS

load_dotenv(os.path.join(BASE_DIR, ".env"))

Image.MAX_IMAGE_PIXELS = 40_000_000

os.makedirs(core.UPLOADS_DIR, exist_ok=True)
os.makedirs(core.CLAIMS_DIR, exist_ok=True)
os.makedirs(core.THUMBS_DIR, exist_ok=True)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_is_gunicorn = "gunicorn" in os.environ.get("SERVER_SOFTWARE", "").lower() or any(
    "gunicorn" in os.path.basename(arg).lower() for arg in sys.argv
)
_strict_env = _is_gunicorn or os.environ.get("REQUIRE_STRICT_ENV", "false").strip().lower() in (
    "1",
    "true",
    "yes",
)
_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _secret_key or _secret_key.upper().startswith("CHANGE_ME_"):
    if _strict_env:
        raise RuntimeError(
            "SECRET_KEY válida es obligatoria en producción (.env). "
            "Genera una clave aleatoria de 64 caracteres hex antes de iniciar Gunicorn."
        )
    print("[AVISO] SECRET_KEY no definida en .env; se genera clave temporal para desarrollo/pruebas.")
    _secret_key = secrets.token_hex(32)

_raw_cookie_secure = os.environ.get("COOKIE_SECURE", "").strip().lower()
if _raw_cookie_secure in ("true", "1", "yes"):
    _cookie_secure = True
elif _raw_cookie_secure in ("false", "0", "no"):
    _cookie_secure = False
else:
    _cookie_secure = os.environ.get("APP_BASE_URL", "").strip().lower().startswith("https://")

app.config.update(
    SECRET_KEY=_secret_key,
    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_cookie_secure,
)

init_db()
_boot_conn = get_conn()
try:
    purge_expired_artworks(_boot_conn, core.UPLOADS_DIR)
    _boot_conn.execute("UPDATE artworks SET vip_until = '' WHERE vip_until != ''")
    _boot_conn.commit()
finally:
    _boot_conn.close()


@app.before_request
def csrf_protect():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if not request.path.startswith("/api/"):
        return None
    if request.path in ("/api/webhooks/mercadopago", "/api/webhooks/envia"):
        return None

    allowed_hosts = {request.host.lower()}
    configured_base = os.environ.get("APP_BASE_URL", "").strip()
    if configured_base:
        parsed_base = urlparse(configured_base)
        if parsed_base.netloc:
            allowed_hosts.add(parsed_base.netloc.lower())

    sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        _log_security_event("csrf_blocked", reason="sec_fetch_site", path=request.path)
        return jsonify({"error": "Solicitud bloqueada por política de seguridad (CSRF)."}), 403

    origin = (request.headers.get("Origin") or "").strip()
    referer = (request.headers.get("Referer") or "").strip()
    if origin:
        parsed_origin = urlparse(origin)
        if parsed_origin.netloc.lower() not in allowed_hosts:
            _log_security_event("csrf_blocked", reason="origin_mismatch", path=request.path)
            return jsonify({"error": "Origen no autorizado (CSRF)."}), 403
    elif referer:
        parsed_ref = urlparse(referer)
        if parsed_ref.netloc.lower() not in allowed_hosts:
            _log_security_event("csrf_blocked", reason="referer_mismatch", path=request.path)
            return jsonify({"error": "Referencia no autorizada (CSRF)."}), 403

    provided_csrf = (request.headers.get("X-CSRF-Token") or "").strip()
    expected_csrf = session.get("csrf_token") or ""
    if not provided_csrf or not expected_csrf or not hmac.compare_digest(provided_csrf, expected_csrf):
        _log_security_event(
            "csrf_blocked",
            reason="token_missing" if not provided_csrf else "token_mismatch",
            path=request.path,
        )
        return jsonify({"error": "Token de seguridad (CSRF) inválido o ausente. Recarga la página."}), 403
    return None


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    meta_id, tt_id = _get_cached_pixel_ids()
    script_src = ["'self'"]
    img_src = ["'self'", "data:", "blob:"]
    connect_src = ["'self'"]
    if meta_id:
        script_src.append("https://connect.facebook.net")
        img_src.append("https://www.facebook.com")
        connect_src.extend(["https://connect.facebook.net", "https://www.facebook.com"])
    if tt_id:
        script_src.append("https://analytics.tiktok.com")
        img_src.append("https://analytics.tiktok.com")
        connect_src.append("https://analytics.tiktok.com")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "object-src 'none'; "
        f"script-src {' '.join(script_src)}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        f"img-src {' '.join(img_src)}; "
        f"connect-src {' '.join(connect_src)}; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'",
    )
    if request.is_secure or app.config.get("SESSION_COOKIE_SECURE"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Recurso no encontrado."}), 404
    return err


@app.errorhandler(405)
def handle_405(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Método HTTP no permitido."}), 405
    return err


@app.errorhandler(413)
def handle_413(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "El archivo excede el límite máximo permitido (16 MB)."}), 413
    return "Archivo demasiado grande (máximo 16 MB).", 413


@app.errorhandler(500)
def handle_500(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Error interno del servidor."}), 500
    return "Error interno del servidor.", 500


for _bp in ALL_BLUEPRINTS:
    app.register_blueprint(_bp)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    debug = os.environ.get("FLASK_DEBUG", "0").strip().lower() in ("1", "true")
    app.run(host="127.0.0.1", port=port, debug=debug)
