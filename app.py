"""Aplicación Flask para Galería Galán — Galería Virtual y E-Commerce."""

import csv
import hashlib
import hmac
import io
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote, urlparse
from xml.sax.saxutils import escape as xml_escape

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_file,
    session,
)
from PIL import Image, ImageOps
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from catalog_seed import ARTIST_DEFAULT, CATEGORIES
from db import (
    BASE_DIR,
    TRASH_RETENTION_DAYS,
    ensure_category,
    generate_certificate_folio,
    get_categories,
    get_categories_with_counts,
    get_conn,
    get_setting,
    get_settings,
    init_db,
    purge_expired_artworks,
    unique_slug,
    upsert_vip_subscriber,
    utc_now,
)
from certificate_pdf import build_artwork_certificate_pdf
from artwork_crop import auto_crop_artwork, detect_artwork_quad, parse_crop_corners
from mailer import (
    MailerError,
    is_email_configured,
    send_damage_claim_email,
    send_email_change_code,
    send_order_notification_email,
    send_password_reset_email,
    send_promo_artwork_email,
    send_verification_email,
)
from totp_auth import (
    build_otpauth_uri,
    build_qr_data_uri,
    format_secret_groups,
    generate_recovery_codes,
    generate_secret as generate_totp_secret,
    normalize_recovery_code,
    verify_totp,
)
from scripts.build_thumbs import ensure_variants

Image.MAX_IMAGE_PIXELS = 40_000_000
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "MPO"}
ALLOWED_MIME_PREFIXES = ("image/jpeg", "image/jpg", "image/png", "image/webp", "image/pjpeg", "application/octet-stream", "")
from shipping_envia import (
    EnviaError,
    cancel_shipping_label,
    estimate_package_from_artwork,
    generate_shipping_label,
    is_envia_configured,
    lookup_mx_postal_code,
    quote_shipping_rates,
    track_shipments,
)
from payments_mp import (
    MercadoPagoError,
    create_checkout_order,
    fetch_order,
    fetch_payment,
    get_webhook_secret,
    is_mp_configured,
    is_mp_sandbox,
    map_mp_order_status,
    map_mp_status,
    verify_webhook_signature,
)

load_dotenv(os.path.join(BASE_DIR, ".env"))

IMG_DIR = os.path.join(BASE_DIR, "img")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
CLAIMS_DIR = os.path.join(UPLOADS_DIR, "claims")
THUMBS_DIR = os.path.join(BASE_DIR, "static", "thumbs")

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VALID_ROLES = {"admin", "owner", "cliente"}
VALID_ARTWORK_STATUSES = {"disponible", "reservada", "vendida", "exhibicion"}
VALID_ORDER_STATUSES = {"pendiente", "confirmado", "enviado", "entregado", "cancelado"}
VALID_CLAIM_STATUSES = {"en_revision", "en_tramite_seguro", "resuelto", "rechazado"}
CLAIM_WINDOW_HOURS = 48
CLAIM_MAX_PHOTOS = 4
CLAIM_MAX_SIDE_PX = 1400
CLAIM_JPEG_QUALITY = 78
MP_PAYMENT_METHOD = "Mercado Pago (Tarjeta / SPEI / MSI / OXXO)"
VALID_PAYMENT_METHODS = {
    MP_PAYMENT_METHOD,
    "Mercado Pago (Tarjeta / MSI / OXXO)",
}

os.makedirs(UPLOADS_DIR, exist_ok=True)
os.makedirs(CLAIMS_DIR, exist_ok=True)
os.makedirs(THUMBS_DIR, exist_ok=True)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _secret_key or _secret_key.upper().startswith("CHANGE_ME_"):
    print("[AVISO] SECRET_KEY no definida en .env; se genera clave temporal para este proceso.")
    _secret_key = secrets.token_hex(32)

app.config.update(
    SECRET_KEY=_secret_key,
    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").strip().lower() == "true",
)

_security_logger = logging.getLogger("galan.security")
if not _security_logger.handlers:
    _sec_handler = logging.StreamHandler()
    _sec_handler.setFormatter(logging.Formatter("[SECURITY] %(asctime)s %(message)s"))
    _security_logger.addHandler(_sec_handler)
    _security_logger.setLevel(logging.INFO)
    _security_logger.propagate = False


def _mask_email(value: str) -> str:
    raw = str(value or "").strip()
    if "@" not in raw:
        return "***" if raw else ""
    local, domain = raw.split("@", 1)
    if len(local) <= 1:
        return f"*@{domain}"
    return f"{local[0]}***@{domain}"


def _client_ip() -> str:
    return str(request.remote_addr or "unknown").strip()[:64]


def _log_security_event(event: str, **fields) -> None:
    safe_parts = [f"event={event}", f"ip={_client_ip()}"]
    for key, val in fields.items():
        if key in ("email", "identifier"):
            val_str = _mask_email(str(val)) if "@" in str(val) else f"{str(val)[:2]}***"
        else:
            val_str = re.sub(r"[\r\n\t]+", " ", str(val))[:80]
        safe_parts.append(f"{key}={val_str}")
    _security_logger.info(" ".join(safe_parts))


_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_STORE: dict[str, list[float]] = {}


def _check_rate_limit(bucket: str, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    now = time.monotonic()
    cutoff = now - window_seconds
    store_key = f"{bucket}:{key}"
    with _RATE_LIMIT_LOCK:
        if len(_RATE_LIMIT_STORE) > 5000:
            stale_keys = [k for k, vals in _RATE_LIMIT_STORE.items() if not vals or vals[-1] <= cutoff]
            for sk in stale_keys:
                _RATE_LIMIT_STORE.pop(sk, None)
        hits = [ts for ts in _RATE_LIMIT_STORE.get(store_key, []) if ts > cutoff]
        if len(hits) >= limit:
            retry_after = max(1, int(hits[0] + window_seconds - now) + 1)
            _RATE_LIMIT_STORE[store_key] = hits
            return False, retry_after
        hits.append(now)
        _RATE_LIMIT_STORE[store_key] = hits
        return True, 0


def _rate_limit_response(bucket: str, retry_after: int):
    _log_security_event("rate_limited", bucket=bucket, retry_after=retry_after)
    resp = jsonify({"error": f"Demasiadas solicitudes. Intenta nuevamente en {retry_after} segundos."})
    resp.status_code = 429
    resp.headers["Retry-After"] = str(retry_after)
    return resp


def _enforce_rate_limit(bucket: str, limit: int, window_seconds: int, key: str | None = None):
    ok, retry_after = _check_rate_limit(bucket, key or _client_ip(), limit, window_seconds)
    if not ok:
        return _rate_limit_response(bucket, retry_after)
    return None


def _get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def _start_user_session(user_id: int, session_version: int = 1) -> str:
    session.clear()
    session.permanent = True
    session["user_id"] = int(user_id)
    session["sv"] = int(session_version or 1)
    token = secrets.token_hex(32)
    session["csrf_token"] = token
    return token


def _check_allowed_fields(data: dict, allowed: set[str]) -> str | None:
    if not isinstance(data, dict):
        return "Formato de solicitud inválido."
    unexpected = sorted(str(k) for k in data.keys() if k not in allowed)
    if unexpected:
        return f"Campos no permitidos en la solicitud: {', '.join(unexpected[:5])}."
    return None


def _verify_image_magic_bytes(stream, ext: str) -> None:
    stream.seek(0)
    header = stream.read(16)
    stream.seek(0)
    is_jpeg = header.startswith(b"\xff\xd8\xff")
    is_png = header.startswith(b"\x89PNG\r\n\x1a\n")
    is_webp = len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if ext in (".jpg", ".jpeg") and not is_jpeg:
        raise ValueError("El contenido del archivo no corresponde a una imagen JPG válida.")
    if ext == ".png" and not is_png:
        raise ValueError("El contenido del archivo no corresponde a una imagen PNG válida.")
    if ext == ".webp" and not is_webp:
        raise ValueError("El contenido del archivo no corresponde a una imagen WebP válida.")
    if not (is_jpeg or is_png or is_webp):
        raise ValueError("El contenido del archivo no corresponde a una imagen JPG, PNG o WebP válida.")

init_db()
_boot_conn = get_conn()
try:
    purge_expired_artworks(_boot_conn, UPLOADS_DIR)
    _boot_conn.execute("UPDATE artworks SET vip_until = '' WHERE vip_until != ''")
    _boot_conn.commit()
finally:
    _boot_conn.close()


def _role_label(role: str) -> str:
    return {
        "admin": "Administrador",
        "owner": "Dueño",
        "cliente": "Coleccionista",
    }.get(role, role)


OTP_EXPIRES_MINUTES = 15
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5


def _hash_otp(email: str, code: str) -> str:
    key = app.config["SECRET_KEY"].encode("utf-8")
    msg = f"{email.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _parse_utc(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _serialize_user(row) -> dict:
    keys = row.keys()
    email_verified = bool(row["email_verified"]) if "email_verified" in keys else True
    totp_enabled = bool(row["totp_enabled"]) if "totp_enabled" in keys else False
    marketing_opt_in = bool(row["marketing_opt_in"]) if "marketing_opt_in" in keys else False
    terms_accepted_at = (row["terms_accepted_at"] or "") if "terms_accepted_at" in keys else ""
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": row["role"],
        "role_label": _role_label(row["role"]),
        "is_active": bool(row["is_active"]),
        "email_verified": email_verified,
        "totp_enabled": totp_enabled,
        "totp_required": row["role"] in ("admin", "owner"),
        "marketing_opt_in": marketing_opt_in,
        "terms_accepted_at": terms_accepted_at,
        "created_at": row["created_at"],
    }


_PIXEL_CACHE_LOCK = threading.Lock()
_PIXEL_CACHE = {"ts": 0.0, "meta": "", "tiktok": ""}


def _clean_meta_pixel_id(raw: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if not re.match(r"^\d{5,25}$", val):
        raise ValueError("El ID de Meta Pixel debe contener solo entre 5 y 25 dígitos.")
    return val


def _clean_tiktok_pixel_id(raw: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if not re.match(r"^[A-Za-z0-9]{6,40}$", val):
        raise ValueError("El ID de TikTok Pixel debe ser alfanumérico (6 a 40 caracteres).")
    return val


def _clean_creation_year(raw: str) -> str:
    val = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not val:
        return ""
    if len(val) > 16 or not re.match(
        r"^(?:c\.\s*)?\d{4}(?:\s*[–\-/]\s*\d{2,4})?$", val, re.IGNORECASE
    ):
        raise ValueError(
            "El año de creación debe ser válido (ej. 2025, 2023–2024 o c. 2021)."
        )
    return val


def _get_pixel_ids(settings: dict) -> tuple[str, str]:
    raw_meta = str(settings.get("meta_pixel_id") or "").strip()
    raw_tt = str(settings.get("tiktok_pixel_id") or "").strip()
    meta_id = raw_meta if re.match(r"^\d{5,25}$", raw_meta) else ""
    tt_id = raw_tt if re.match(r"^[A-Za-z0-9]{6,40}$", raw_tt) else ""
    return meta_id, tt_id


def _get_cached_pixel_ids() -> tuple[str, str]:
    now = time.monotonic()
    with _PIXEL_CACHE_LOCK:
        if now - _PIXEL_CACHE["ts"] < 10.0:
            return _PIXEL_CACHE["meta"], _PIXEL_CACHE["tiktok"]
    try:
        conn = get_conn()
        try:
            settings = get_settings(conn)
            meta_id, tt_id = _get_pixel_ids(settings)
        finally:
            conn.close()
    except Exception:
        return "", ""
    with _PIXEL_CACHE_LOCK:
        _PIXEL_CACHE["ts"] = now
        _PIXEL_CACHE["meta"] = meta_id
        _PIXEL_CACHE["tiktok"] = tt_id
    return meta_id, tt_id


def _invalidate_pixel_cache() -> None:
    with _PIXEL_CACHE_LOCK:
        _PIXEL_CACHE["ts"] = 0.0


def _hash_recovery_code(user_id: int, raw_code: str) -> str:
    norm = normalize_recovery_code(raw_code)
    key = app.config["SECRET_KEY"].encode("utf-8")
    msg = f"recovery:{int(user_id)}:{norm}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _issue_recovery_codes(conn, user_id: int) -> list[str]:
    codes = generate_recovery_codes(8)
    now = utc_now()
    conn.execute("DELETE FROM totp_recovery_codes WHERE user_id = ?", (user_id,))
    for c in codes:
        conn.execute(
            "INSERT INTO totp_recovery_codes (user_id, code_hash, used_at, created_at) VALUES (?, ?, '', ?)",
            (user_id, _hash_recovery_code(user_id, c), now),
        )
    return codes


def _verify_totp_or_recovery(conn, user_row, raw_code: str) -> tuple[bool, bool]:
    clean = str(raw_code or "").strip()
    compact = re.sub(r"\s+", "", clean)
    if re.match(r"^\d{6}$", compact):
        matched_step = verify_totp(
            user_row["totp_secret"],
            compact,
            last_step=int(user_row["totp_last_step"] or 0),
        )
        if matched_step is not None:
            conn.execute(
                "UPDATE users SET totp_last_step = ? WHERE id = ?",
                (matched_step, user_row["id"]),
            )
            conn.commit()
            return True, False
        return False, False

    norm = normalize_recovery_code(clean)
    if len(norm) == 8 and norm.isalnum():
        provided_hash = _hash_recovery_code(user_row["id"], norm)
        rows = conn.execute(
            "SELECT id, code_hash FROM totp_recovery_codes WHERE user_id = ? AND used_at = ''",
            (user_row["id"],),
        ).fetchall()
        for r in rows:
            if hmac.compare_digest(r["code_hash"], provided_hash):
                conn.execute(
                    "UPDATE totp_recovery_codes SET used_at = ? WHERE id = ?",
                    (utc_now(), r["id"]),
                )
                conn.commit()
                return True, True
    return False, False


def _current_user(conn=None):
    user_id = session.get("user_id")
    if not user_id:
        return None
    close_conn = False
    if conn is None:
        conn = get_conn()
        close_conn = True
    try:
        row = conn.execute(
            "SELECT id, username, email, full_name, role, is_active, email_verified, "
            "session_version, totp_enabled, marketing_opt_in, terms_accepted_at, created_at "
            "FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if row is None or not row["is_active"]:
            session.clear()
            return None
        sess_ver = session.get("sv")
        if sess_ver is not None and int(sess_ver) != int(row["session_version"] or 1):
            session.clear()
            return None
        return row
    finally:
        if close_conn:
            conn.close()


def _media_urls(source: str, filename: str) -> tuple[str, str]:
    encoded = quote(filename, safe="")
    return f"/media/{source}/{encoded}", f"/media/thumb/{source}/{encoded}"


def _mp_fee_params(settings: dict | None) -> tuple[bool, float, float]:
    s = settings or {}
    enabled = str(s.get("mp_fee_pass_through", "true")).strip().lower() in ("true", "1", "yes", "si", "sí")
    try:
        pct = float(s.get("mp_fee_percent", "3.49") or 3.49)
    except (TypeError, ValueError):
        pct = 3.49
    try:
        fixed = float(s.get("mp_fee_fixed_mxn", "4.00") or 4.00)
    except (TypeError, ValueError):
        fixed = 4.00
    try:
        iva = float(s.get("mp_fee_iva_percent", "16") or 16.0)
    except (TypeError, ValueError):
        iva = 16.0
    pct = max(0.0, min(35.0, pct))
    fixed = max(0.0, min(500.0, fixed))
    iva = max(0.0, min(30.0, iva))
    r = (pct / 100.0) * (1.0 + iva / 100.0)
    f = fixed * (1.0 + iva / 100.0)
    return enabled, r, f


def _serialize_mp_fee(settings: dict | None) -> dict:
    s = settings or {}
    enabled, _, _ = _mp_fee_params(s)
    try:
        pct = max(0.0, min(35.0, float(s.get("mp_fee_percent", "3.49") or 3.49)))
    except (TypeError, ValueError):
        pct = 3.49
    try:
        fixed = max(0.0, min(500.0, float(s.get("mp_fee_fixed_mxn", "4.00") or 4.00)))
    except (TypeError, ValueError):
        fixed = 4.00
    try:
        iva = max(0.0, min(30.0, float(s.get("mp_fee_iva_percent", "16") or 16.0)))
    except (TypeError, ValueError):
        iva = 16.0
    return {
        "enabled": enabled,
        "percent": round(pct, 2),
        "fixed_mxn": round(fixed, 2),
        "iva_percent": round(iva, 2),
    }


def _gross_up_artwork_price(net_price: float, settings: dict | None) -> float:
    base = round(float(net_price or 0.0), 2)
    enabled, r, f = _mp_fee_params(settings)
    if not enabled or base <= 0 or r >= 0.9:
        return base
    return float(math.ceil((base + f) / (1.0 - r)))


def _gross_up_shipping_price(net_shipping: float, settings: dict | None) -> float:
    base = round(float(net_shipping or 0.0), 2)
    enabled, r, _ = _mp_fee_params(settings)
    if not enabled or base <= 0 or r >= 0.9:
        return base
    return float(math.ceil(base / (1.0 - r)))


def _apply_shipping_fee_to_quotes(quotes: list[dict], settings: dict | None) -> list[dict]:
    out = []
    for q in quotes:
        item = dict(q)
        raw_price = round(float(item.get("total_price", item.get("price_mxn", 0)) or 0), 2)
        charged = _gross_up_shipping_price(raw_price, settings)
        item["base_price_mxn"] = raw_price
        item["total_price"] = charged
        item["price_mxn"] = charged
        out.append(item)
    return out


def _serialize_artwork(
    row, favorite_ids=None, include_folio: bool = False, settings: dict | None = None
) -> dict:
    keys = row.keys()
    slug = (row["slug"] if "slug" in keys else "") or ""
    if slug:
        media_path = _resolve_media_path(row["image_source"], row["image_filename"])
        if media_path is not None:
            ver = str(int(os.path.getmtime(media_path)))
        else:
            ver = re.sub(r"\D+", "", str(row["updated_at"] or "")) or "1"
        thumb_url = f"/media/obra/{slug}/thumb?v={ver}"
        detail_url = f"/media/obra/{slug}/detail?v={ver}"
        image_url = detail_url
    else:
        image_url, thumb_url = _media_urls(row["image_source"], row["image_filename"])
        detail_url = image_url
    base_price = round(float(row["price_mxn"]), 2)
    final_price = (
        0.0 if row["status"] == "exhibicion" else _gross_up_artwork_price(base_price, settings)
    )
    data = {
        "id": row["id"],
        "slug": slug,
        "title": row["title"],
        "artist": row["artist"],
        "dimensions": row["dimensions"],
        "category": row["category"],
        "technique": row["technique"],
        "creation_year": (row["creation_year"] or "") if "creation_year" in keys else "",
        "description": row["description"],
        "price_mxn": final_price,
        "status": row["status"],
        "featured": bool(row["featured"]),
        "image_source": row["image_source"],
        "image_filename": row["image_filename"],
        "image_url": image_url,
        "detail_url": detail_url,
        "thumb_url": thumb_url,
        "display_order": row["display_order"],
        "is_favorite": bool(favorite_ids and row["id"] in favorite_ids),
        "vip_until": "",
        "vip_active": False,
        "vip_locked": False,
        "vip_seconds_remaining": 0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_folio:
        data["base_price_mxn"] = base_price
        if "certificate_folio" in keys:
            data["certificate_folio"] = row["certificate_folio"] or ""
    return data


def _resolve_media_path(source: str, filename: str):
    if source == "img":
        base_dir = os.path.realpath(IMG_DIR)
    elif source == "uploads":
        base_dir = os.path.realpath(UPLOADS_DIR)
    else:
        return None

    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        return None

    candidate = os.path.realpath(os.path.join(base_dir, filename))
    if not candidate.startswith(base_dir + os.sep):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate


def _ensure_thumbnail(source: str, filename: str, original_path: str) -> str:
    mtime = int(os.path.getmtime(original_path))
    digest = hashlib.sha256(f"{source}:{filename}:{mtime}".encode("utf-8")).hexdigest()[:24]
    thumb_path = os.path.join(THUMBS_DIR, f"{digest}.jpg")
    if os.path.isfile(thumb_path):
        return thumb_path

    with Image.open(original_path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (20, 19, 17))
            alpha = im.convert("RGBA")
            bg.paste(alpha, mask=alpha.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((900, 1100), Image.Resampling.LANCZOS)
        tmp_path = thumb_path + f".{uuid.uuid4().hex[:6]}.tmp"
        im.save(tmp_path, format="JPEG", quality=82, optimize=True)
        os.replace(tmp_path, thumb_path)
    return thumb_path


def _save_uploaded_image(file_storage, auto_crop: bool = True, crop_corners=None) -> str:
    raw_name = file_storage.filename or ""
    ext = os.path.splitext(raw_name)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Formato de imagen no válido. Usa JPG, PNG o WebP.")

    declared_mime = (file_storage.mimetype or "").strip().lower()
    if declared_mime and declared_mime not in ALLOWED_MIME_PREFIXES:
        raise ValueError("El tipo MIME del archivo no corresponde a una imagen válida.")

    new_name = f"obra_{uuid.uuid4().hex}{'.jpg' if ext == '.jpeg' else ext}"
    target_path = os.path.join(UPLOADS_DIR, new_name)

    try:
        # 1. Verificación real por magic bytes antes de abrir con Pillow
        _verify_image_magic_bytes(file_storage.stream, ext)

        # 2. Verificación estructural real del archivo con Pillow (detecta .txt renombrado a .jpg)
        file_storage.stream.seek(0)
        with Image.open(file_storage.stream) as probe:
            if (probe.format or "").upper() not in ALLOWED_IMAGE_FORMATS:
                raise ValueError("Formato de imagen real no permitido.")
            probe.verify()

        # 2. Re-codificación limpia (elimina metadatos peligrosos, recorta bordes/pared y limita tamaño)
        file_storage.stream.seek(0)
        with Image.open(file_storage.stream) as im:
            im = ImageOps.exif_transpose(im)
            if auto_crop or crop_corners is not None:
                im, _, _ = auto_crop_artwork(im, corners=crop_corners, auto_crop=auto_crop)
            if max(im.size) > 2600:
                im.thumbnail((2600, 2600), Image.Resampling.LANCZOS)
            if ext in (".jpg", ".jpeg"):
                if im.mode != "RGB":
                    im = im.convert("RGB")
                im.save(target_path, format="JPEG", quality=88, optimize=True)
            elif ext == ".png":
                im.save(target_path, format="PNG", optimize=True)
            else:
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                im.save(target_path, format="WEBP", quality=86)

        # 3. Pre-generar miniaturas WebP y JPG inmediatamente
        ensure_variants("uploads", new_name, target_path, "thumb")
        ensure_variants("uploads", new_name, target_path, "detail")
    except ValueError:
        if os.path.exists(target_path):
            os.remove(target_path)
        raise
    except Exception as exc:
        if os.path.exists(target_path):
            os.remove(target_path)
        raise ValueError("El archivo subido no es una imagen válida.") from exc

    return new_name


def _generate_order_code(conn) -> str:
    year = utc_now()[:4]
    row = conn.execute("SELECT COUNT(*) AS cnt FROM orders").fetchone()
    seq = int(row["cnt"]) + 1
    while True:
        code = f"GAL-{year}-{seq:04d}"
        exists = conn.execute("SELECT 1 FROM orders WHERE order_code = ?", (code,)).fetchone()
        if exists is None:
            return code
        seq += 1


_QUOTE_CACHE: dict[tuple, tuple[float, list[dict]]] = {}
_QUOTE_CACHE_TTL_SECONDS = 900


def _origin_from_settings(settings: dict) -> dict:
    return {
        "name": settings.get("origin_name", "Galería Galán"),
        "phone": settings.get("origin_phone", "2290000000"),
        "street": settings.get("origin_street", "Av. Independencia"),
        "number": settings.get("origin_number", "100"),
        "district": settings.get("origin_district", "Centro"),
        "postal_code": settings.get("origin_postal_code", "91700"),
        "city": settings.get("origin_city", "Veracruz"),
        "state": settings.get("origin_state", "VE"),
        "email": settings.get("contact_email", ""),
    }


def _get_cached_or_live_quotes(origin: dict, dest_zip: str, artworks: list[dict], insured: bool) -> tuple[dict, list[dict]]:
    art_key = tuple(sorted((int(a["id"]), round(float(a["price_mxn"]), 2)) for a in artworks))
    cache_key = (art_key, dest_zip, bool(insured))
    dest_info = lookup_mx_postal_code(dest_zip)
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

    quotes = quote_shipping_rates(origin, destination, artworks, insured=insured)
    if len(_QUOTE_CACHE) > 200:
        _QUOTE_CACHE.clear()
    _QUOTE_CACHE[cache_key] = (now_ts, quotes)
    return dest_info, quotes


def _save_compressed_claim_photo(file_storage) -> str:
    """Valida, redimensiona (máx 1400px) y comprime fotos de evidencia de siniestro a JPEG ligero."""
    raw_name = file_storage.filename or ""
    ext = os.path.splitext(raw_name)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Solo se permiten fotos JPG, PNG o WebP.")

    declared_mime = (file_storage.mimetype or "").strip().lower()
    if declared_mime and declared_mime not in ALLOWED_MIME_PREFIXES:
        raise ValueError("El tipo MIME de la foto no es válido.")

    new_name = f"claim_{uuid.uuid4().hex}.jpg"
    target_path = os.path.join(CLAIMS_DIR, new_name)
    try:
        _verify_image_magic_bytes(file_storage.stream, ext)
        file_storage.stream.seek(0)
        with Image.open(file_storage.stream) as probe:
            if (probe.format or "").upper() not in ALLOWED_IMAGE_FORMATS:
                raise ValueError("Formato real de imagen no permitido.")
            probe.verify()

        file_storage.stream.seek(0)
        with Image.open(file_storage.stream) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (20, 18, 16))
                alpha = im.convert("RGBA")
                bg.paste(alpha, mask=alpha.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((CLAIM_MAX_SIDE_PX, CLAIM_MAX_SIDE_PX), Image.Resampling.LANCZOS)
            im.save(
                target_path,
                format="JPEG",
                quality=CLAIM_JPEG_QUALITY,
                optimize=True,
                progressive=True,
            )
    except ValueError:
        if os.path.exists(target_path):
            os.remove(target_path)
        raise
    except Exception as exc:
        if os.path.exists(target_path):
            os.remove(target_path)
        raise ValueError("Una de las fotos subidas no es una imagen válida.") from exc
    return new_name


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


def _serialize_order(conn, row) -> dict:
    items = conn.execute(
        """
        SELECT id, artwork_id, title_snapshot, dimensions_snapshot, price_mxn
          FROM order_items
         WHERE order_id = ?
         ORDER BY id ASC
        """,
        (row["id"],),
    ).fetchall()
    keys = row.keys()
    delivered_at = row["delivered_at"] if "delivered_at" in keys else ""
    claim_row = conn.execute(
        "SELECT * FROM damage_claims WHERE order_id = ?",
        (row["id"],),
    ).fetchone()
    claim_data = None
    if claim_row is not None:
        try:
            photo_names = json.loads(claim_row["photos_json"] or "[]")
            if not isinstance(photo_names, list):
                photo_names = []
        except ValueError:
            photo_names = []
        claim_data = {
            "id": int(claim_row["id"]),
            "status": claim_row["status"],
            "description": claim_row["description"],
            "admin_notes": claim_row["admin_notes"] or "",
            "created_at": claim_row["created_at"],
            "updated_at": claim_row["updated_at"],
            "photos": [
                {
                    "filename": fn,
                    "url": f"/api/orders/{row['id']}/claim/photo/{quote(fn, safe='')}",
                }
                for fn in photo_names
            ],
        }

    claim_window_expired = False
    if row["status"] == "entregado" and delivered_at:
        try:
            deliv_dt = _parse_utc(delivered_at)
            if (datetime.now(timezone.utc) - deliv_dt).total_seconds() > CLAIM_WINDOW_HOURS * 3600:
                claim_window_expired = True
        except ValueError:
            pass
    can_report_damage = (
        claim_data is None
        and row["status"] in ("enviado", "entregado")
        and not claim_window_expired
    )

    return {
        "id": row["id"],
        "order_code": row["order_code"],
        "user_id": row["user_id"],
        "customer_name": row["customer_name"],
        "customer_email": row["customer_email"],
        "customer_phone": row["customer_phone"],
        "shipping_address": row["shipping_address"],
        "payment_method": row["payment_method"],
        "notes": row["notes"],
        "subtotal_mxn": float(row["subtotal_mxn"]),
        "shipping_mxn": float(row["shipping_mxn"]),
        "total_mxn": float(row["total_mxn"]),
        "status": row["status"],
        "payment_provider": row["payment_provider"],
        "payment_status": row["payment_status"],
        "mp_preference_id": row["mp_preference_id"],
        "mp_payment_id": row["mp_payment_id"],
        "mp_checkout_url": row["mp_checkout_url"],
        "paid_at": row["paid_at"],
        "delivered_at": delivered_at,
        "claim": claim_data,
        "can_report_damage": can_report_damage,
        "claim_window_expired": claim_window_expired,
        "dest_postal_code": row["dest_postal_code"] if "dest_postal_code" in keys else "",
        "dest_city": row["dest_city"] if "dest_city" in keys else "",
        "dest_state": row["dest_state"] if "dest_state" in keys else "",
        "dest_district": row["dest_district"] if "dest_district" in keys else "",
        "dest_street": row["dest_street"] if "dest_street" in keys else "",
        "dest_number": row["dest_number"] if "dest_number" in keys else "",
        "shipping_carrier": row["shipping_carrier"] if "shipping_carrier" in keys else "",
        "shipping_service": row["shipping_service"] if "shipping_service" in keys else "",
        "shipping_service_name": row["shipping_service_name"] if "shipping_service_name" in keys else "",
        "shipping_insured": bool(row["shipping_insured"]) if "shipping_insured" in keys else True,
        "tracking_number": row["tracking_number"] if "tracking_number" in keys else "",
        "label_url": row["label_url"] if "label_url" in keys else "",
        "track_url": row["track_url"] if "track_url" in keys else "",
        "label_status": row["label_status"] if "label_status" in keys else "",
        "label_error": row["label_error"] if "label_error" in keys else "",
        "created_at": row["created_at"],
        "items": [
            {
                "id": it["id"],
                "artwork_id": it["artwork_id"],
                "title": it["title_snapshot"],
                "dimensions": it["dimensions_snapshot"],
                "price_mxn": float(it["price_mxn"]),
            }
            for it in items
        ],
    }


def _parse_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _clean_email(value: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value or ""))


def _clean_username(value: str) -> bool:
    return bool(re.match(r"^[a-zA-Z0-9._-]{3,32}$", value or ""))


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = _current_user()
        if user is None:
            return jsonify({"error": "Debes iniciar sesión para continuar."}), 401
        return fn(*args, **kwargs)

    return wrapper


def require_gallery_access(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        conn = get_conn()
        try:
            require_login = get_setting(conn, "require_login", "false") == "true"
            if require_login and _current_user(conn) is None:
                return jsonify({"error": "Acceso privado. Inicia sesión para ver la galería."}), 401
        finally:
            conn.close()
        return fn(*args, **kwargs)

    return wrapper


def require_roles(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = _current_user()
            if user is None:
                return jsonify({"error": "Debes iniciar sesión para continuar."}), 401
            if user["role"] not in roles:
                return jsonify({"error": "No tienes permisos para realizar esta acción."}), 403
            return fn(*args, **kwargs)

        return wrapper

    return decorator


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
    if provided_csrf:
        expected_csrf = session.get("csrf_token") or ""
        if not expected_csrf or not hmac.compare_digest(provided_csrf, expected_csrf):
            _log_security_event("csrf_blocked", reason="token_mismatch", path=request.path)
            return jsonify({"error": "Token de seguridad (CSRF) inválido. Recarga la página."}), 403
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


def _clean_social_url(value: str) -> str:
    url = str(value or "").strip()[:300]
    if not url:
        return ""
    if not re.match(r"^https?://[^\s]+$", url, re.IGNORECASE):
        raise ValueError("El enlace de red social debe comenzar con https:// o http://")
    return url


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
    }


@app.route("/terminos")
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


@app.route("/favicon.ico")
def favicon_ico():
    return send_file(
        os.path.join(BASE_DIR, "static", "favicon.ico"),
        mimetype="image/x-icon",
        max_age=604800,
    )


@app.route("/")
def index():
    conn = get_conn()
    try:
        settings = get_settings(conn)
        base_url = _resolve_app_base_url()
        ctx = _build_home_seo(conn, settings, base_url)
    finally:
        conn.close()
    return render_template("index.html", **ctx)


@app.route("/obra/<slug>")
def artwork_page(slug: str):
    conn = get_conn()
    try:
        settings = get_settings(conn)
        require_login = settings.get("require_login", "false") == "true"
        art = None
        if not require_login or _current_user(conn) is not None:
            art = conn.execute(
                "SELECT slug, title, artist, dimensions, technique, creation_year, category, "
                "description, price_mxn, status FROM artworks WHERE slug = ? AND deleted_at = ''",
                (slug,),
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
    )


@app.route("/robots.txt")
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


@app.route("/sitemap.xml")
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


@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


def _serialize_artist(settings: dict) -> dict:
    photo_filename = (settings.get("artist_photo") or "").strip()
    photo_url = ""
    if photo_filename:
        candidate = os.path.join(UPLOADS_DIR, photo_filename)
        if os.path.isfile(candidate):
            ver = int(os.path.getmtime(candidate))
            photo_url = f"/media/artist?v={ver}"
    return {
        "name": settings.get("artist_name", ARTIST_DEFAULT),
        "subtitle": settings.get("artist_subtitle", ""),
        "location": settings.get("artist_location", ""),
        "quote": settings.get("artist_quote", ""),
        "bio": settings.get("artist_bio", ""),
        "photo_url": photo_url,
    }


def _serialize_social(settings: dict) -> dict:
    return {
        "facebook": (settings.get("social_facebook") or "").strip(),
        "tiktok": (settings.get("social_tiktok") or "").strip(),
        "youtube": (settings.get("social_youtube") or "").strip(),
    }


def _serialize_public_settings(settings: dict, include_origin: bool = False) -> dict:
    meta_id, tt_id = _get_pixel_ids(settings)
    data = {
        "gallery_name": settings["gallery_name"],
        "gallery_tagline": settings["gallery_tagline"],
        "require_login": settings["require_login"] == "true",
        "require_email_verification": settings.get("require_email_verification", "false") == "true",
        "shipping_flat_mxn": float(settings["shipping_flat_mxn"] or 0),
        "shipping_insured_default": settings.get("shipping_insured_default", "true") == "true",
        "auto_generate_label": settings.get("auto_generate_label", "true") == "true",
        "mp_fee": _serialize_mp_fee(settings),
        "contact_email": settings["contact_email"],
        "artist": _serialize_artist(settings),
        "social": _serialize_social(settings),
        "meta_pixel_id": meta_id,
        "tiktok_pixel_id": tt_id,
    }
    if include_origin:
        data["origin"] = _origin_from_settings(settings)
    return data


@app.route("/api/public-config")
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


@app.route("/api/auth/me")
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


@app.route("/api/auth/login", methods=["POST"])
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
            if is_2fa_enabled:
                return jsonify({
                    "authenticated": False,
                    "totp_required": True,
                    "account_label": row["email"],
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
                "account_label": row["email"],
                "csrf_token": csrf_token,
            }), 200

        csrf_token = _start_user_session(row["id"], row["session_version"])
        _log_security_event("login_success", user_id=row["id"], role=row["role"])
        return jsonify({"authenticated": True, "user": _serialize_user(row), "csrf_token": csrf_token})
    finally:
        conn.close()


@app.route("/api/auth/2fa/verify", methods=["POST"])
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
        return jsonify({"error": "Tu sesión de verificación expiró. Inicia sesión nuevamente."}), 401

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
            _log_security_event("totp_failed", user_id=row["id"])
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


@app.route("/api/auth/2fa/setup-confirm", methods=["POST"])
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
        return jsonify({"error": "La configuración 2FA expiró. Inicia sesión nuevamente."}), 401

    matched_step = verify_totp(pending_secret, code, last_step=0)
    if matched_step is None:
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


@app.route("/api/auth/register", methods=["POST"])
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


@app.route("/api/auth/register/verify", methods=["POST"])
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


@app.route("/api/auth/register/resend", methods=["POST"])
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


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/password-reset/request", methods=["POST"])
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


@app.route("/api/auth/password-reset/confirm", methods=["POST"])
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
            "SELECT id, username, email, full_name, role, is_active, email_verified, session_version, created_at "
            "FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
        csrf_token = _start_user_session(refreshed["id"], refreshed["session_version"])
        _log_security_event("password_reset", user_id=refreshed["id"])
        return jsonify({"authenticated": True, "user": _serialize_user(refreshed), "csrf_token": csrf_token}), 200
    finally:
        conn.close()


# ---- Mi Cuenta (perfil, correo y contraseña del usuario autenticado) ----

@app.route("/api/account/profile", methods=["PATCH"])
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


@app.route("/api/account/email/request", methods=["POST"])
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


@app.route("/api/account/email/confirm", methods=["POST"])
@require_auth
def account_email_confirm():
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


@app.route("/api/account/password", methods=["POST"])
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


@app.route("/api/account/2fa")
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


@app.route("/api/account/2fa/setup", methods=["POST"])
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


@app.route("/api/account/2fa/enable", methods=["POST"])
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


@app.route("/api/account/2fa/recovery", methods=["POST"])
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


@app.route("/api/account/2fa/disable", methods=["POST"])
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


@app.route("/api/artworks")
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


@app.route("/api/artworks/<int:artwork_id>")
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


@app.route("/api/favorites/<int:artwork_id>", methods=["POST"])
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


def _send_optimized_variant(source: str, filename: str, variant: str):
    path = _resolve_media_path(source, filename)
    if path is None:
        return jsonify({"error": "Archivo no encontrado."}), 404
    try:
        webp_path, jpg_path = ensure_variants(source, filename, path, variant)
    except Exception:
        return send_file(path, conditional=True, max_age=3600)

    accept = (request.headers.get("Accept") or "").lower()
    if "image/webp" in accept and os.path.isfile(webp_path):
        resp = send_file(webp_path, mimetype="image/webp", conditional=True, max_age=604800)
    else:
        resp = send_file(jpg_path, mimetype="image/jpeg", conditional=True, max_age=604800)
    resp.headers["Vary"] = "Accept"
    return resp


@app.route("/media/obra/<slug>/<variant>")
@require_gallery_access
def serve_artwork_variant(slug: str, variant: str):
    if variant not in ("thumb", "detail"):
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
    return _send_optimized_variant(row["image_source"], row["image_filename"], variant)


@app.route("/media/og-cover")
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


@app.route("/media/og-obra/<slug>")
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


@app.route("/media/artist")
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


@app.route("/media/<source>/<path:filename>")
@require_roles("admin", "owner")
def serve_media(source: str, filename: str):
    path = _resolve_media_path(source, filename)
    if path is None:
        return jsonify({"error": "Archivo no encontrado."}), 404
    return send_file(path, conditional=True, max_age=3600)


@app.route("/media/thumb/<source>/<path:filename>")
@require_gallery_access
def serve_thumb(source: str, filename: str):
    return _send_optimized_variant(source, filename, "thumb")


def _resolve_app_base_url() -> str:
    configured = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return request.url_root.rstrip("/")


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

    order = conn.execute("SELECT * FROM orders WHERE order_code = ?", (order_code,)).fetchone()
    if order is None:
        return None, f"Pedido no encontrado: {order_code}"

    mp_order_id = str(mp_order_data.get("id") or "").strip()
    mp_status = str(mp_order_data.get("status") or "").strip().lower()
    mp_detail = str(mp_order_data.get("status_detail") or "").strip().lower()
    currency_id = str(mp_order_data.get("currency") or mp_order_data.get("currency_id") or "").strip().upper()

    try:
        tx_amount = float(mp_order_data.get("total_amount") or 0)
    except (TypeError, ValueError):
        tx_amount = 0.0

    # Extraer el primer ID de pago dentro de transactions.payments si viene incluido
    mp_payment_id = ""
    txs = mp_order_data.get("transactions") or {}
    if isinstance(txs, dict):
        payments = txs.get("payments") or []
        if isinstance(payments, list) and payments and isinstance(payments[0], dict):
            mp_payment_id = str(payments[0].get("id") or "").strip()

    # Seguridad: validar moneda y monto exacto antes de confirmar una compra
    if mp_status == "processed" and mp_detail != "refunded":
        if currency_id and currency_id != "MXN":
            return None, f"Moneda inválida en orden {mp_order_id}: {currency_id}"
        if abs(tx_amount - float(order["total_mxn"])) > 0.05:
            return None, f"Monto no coincide en orden {mp_order_id}: {tx_amount} vs {order['total_mxn']}"

    prev_payment_status = str(order["payment_status"] or "").strip().lower()
    payment_status, order_status, artwork_status = map_mp_order_status(mp_status, mp_detail)
    # Idempotencia: no degradar pedidos ya enviados/entregados cuando llega un webhook repetido.
    if order["status"] in ("enviado", "entregado") and order_status == "confirmado":
        order_status = order["status"]
    now = utc_now()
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

    conn.commit()
    _handle_mp_label_automation(conn, order["id"], payment_status)
    updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order["id"],)).fetchone()
    serialized = _serialize_order(conn, updated)
    if payment_status == "aprobado" and prev_payment_status != "aprobado":
        _notify_owner_order(conn, serialized, event="paid")
    return serialized, "ok"


def _generate_label_for_order(conn, order_id: int, mark_shipped: bool = True) -> tuple[dict, dict, bool]:
    """Genera y guarda la guía PDF en Envia.com de forma idempotente."""
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        raise LookupError("Pedido no encontrado.")
    keys = order.keys()
    cur_label_status = order["label_status"] if "label_status" in keys else ""
    if order["label_url"] and cur_label_status != "cancelada":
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
            info = lookup_mx_postal_code(dest_cp)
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

    label_info = generate_shipping_label(
        origin=origin,
        destination=destination,
        artworks=artworks,
        carrier=carrier,
        service=service,
        insured=bool(order["shipping_insured"]),
        comments=f"Pedido {order['order_code']} — Obra de arte frágil",
    )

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

    res = cancel_shipping_label(order["shipping_carrier"], order["tracking_number"])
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
    if not is_envia_configured():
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

    order = conn.execute("SELECT * FROM orders WHERE order_code = ?", (order_code,)).fetchone()
    if order is None:
        return None, f"Pedido no encontrado: {order_code}"

    mp_status = str(payment_data.get("status") or "").strip().lower()
    currency_id = str(payment_data.get("currency_id") or "").strip().upper()
    mp_payment_id = str(payment_data.get("id") or "").strip()

    try:
        tx_amount = float(payment_data.get("transaction_amount") or 0)
    except (TypeError, ValueError):
        tx_amount = 0.0

    # Seguridad: no aprobar si la moneda o el monto no coinciden con la orden real en BD.
    if mp_status == "approved":
        if currency_id and currency_id != "MXN":
            return None, f"Moneda inválida en pago {mp_payment_id}: {currency_id}"
        if abs(tx_amount - float(order["total_mxn"])) > 0.05:
            return None, f"Monto no coincide en pago {mp_payment_id}: {tx_amount} vs {order['total_mxn']}"

    prev_payment_status = str(order["payment_status"] or "").strip().lower()
    payment_status, order_status, artwork_status = map_mp_status(mp_status)
    # Idempotencia: no degradar pedidos ya enviados/entregados cuando llega un webhook repetido.
    if order["status"] in ("enviado", "entregado") and order_status == "confirmado":
        order_status = order["status"]
    now = utc_now()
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

    conn.commit()
    _handle_mp_label_automation(conn, order["id"], payment_status)
    updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order["id"],)).fetchone()
    serialized = _serialize_order(conn, updated)
    if payment_status == "aprobado" and prev_payment_status != "aprobado":
        _notify_owner_order(conn, serialized, event="paid")
    return serialized, "ok"


@app.route("/api/shipping/zipcode/<postal_code>")
def shipping_zipcode_lookup(postal_code: str):
    limited = _enforce_rate_limit("shipping_zip", limit=40, window_seconds=300)
    if limited:
        return limited
    try:
        info = lookup_mx_postal_code(postal_code)
        return jsonify(info)
    except EnviaError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/shipping/quote", methods=["POST"])
def shipping_quote():
    limited = _enforce_rate_limit("shipping_quote", limit=40, window_seconds=300)
    if limited:
        return limited
    if not is_envia_configured():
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
        origin = _origin_from_settings(settings)
        artworks = [dict(r) for r in rows]

        try:
            dest_info, quotes = _get_cached_or_live_quotes(origin, postal_code, artworks, insured=insured)
        except EnviaError as exc:
            return jsonify({"error": str(exc)}), 400

        return jsonify(
            {
                "destination": dest_info,
                "insured": insured,
                "quotes": _apply_shipping_fee_to_quotes(quotes, settings),
                "packages": [estimate_package_from_artwork(a) for a in artworks],
            }
        )
    finally:
        conn.close()


@app.route("/api/orders", methods=["POST"])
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
    if not is_mp_configured():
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
        charged_prices = {
            r["id"]: _gross_up_artwork_price(float(r["price_mxn"]), settings)
            for r in rows
        }
        subtotal = round(sum(charged_prices[r["id"]] for r in rows), 2)
        shipping_service_name = ""

        # Seguridad: siempre recalcular/verificar la tarifa de envío real en el servidor.
        has_quoted_selection = bool(shipping_carrier and shipping_service and len(dest_postal_code) == 5)
        if has_quoted_selection and is_envia_configured():
            try:
                dest_info, quotes = _get_cached_or_live_quotes(
                    _origin_from_settings(settings),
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
        elif use_mp and is_envia_configured():
            return jsonify(
                {
                    "error": "Ingresa tu código postal de 5 dígitos y selecciona una opción de envío cotizada antes de pagar con Mercado Pago."
                }
            ), 400
        else:
            shipping = 0.0

        total = round(subtotal + shipping, 2)
        order_code = _generate_order_code(conn)
        now = utc_now()
        provider = "mercadopago" if use_mp else "manual"

        # Reserva atómica para impedir sobreventa / race conditions
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")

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
                mp_res = create_checkout_order(order_ctx, mp_items, _resolve_app_base_url())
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
        _notify_owner_order(conn, serialized, event="created")
        payload = {"order": serialized}
        if checkout_url:
            payload["checkout_url"] = checkout_url
        return jsonify(payload), 201
    finally:
        conn.close()


@app.route("/api/orders/<int:order_id>/mercadopago/checkout", methods=["POST"])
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

        if not is_mp_configured():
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
            mp_res = create_checkout_order(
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


@app.route("/api/payments/mercadopago/sync", methods=["POST"])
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
                mp_data = fetch_order(lookup_id)
                ext_ref = str(mp_data.get("external_reference") or "").strip()
                mp_status = str(mp_data.get("status") or "")
            else:
                mp_data = fetch_payment(lookup_id)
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
            updated_order, reason = _apply_mp_order_to_order(conn, mp_data)
        else:
            updated_order, reason = _apply_mp_payment_to_order(conn, mp_data)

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


@app.route("/api/webhooks/mercadopago", methods=["POST"])
def mercadopago_webhook():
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

    secret = get_webhook_secret()
    x_request_id = request.headers.get("x-request-id", "")
    if secret:
        x_signature = request.headers.get("x-signature", "")
        if not verify_webhook_signature(x_signature, x_request_id, data_id, secret):
            _log_security_event("webhook_invalid_signature", data_id=data_id)
            return jsonify({"error": "Firma de webhook inválida."}), 401

    is_order_event = event_type in ("order", "orders", "orders_v2") or data_id.upper().startswith("ORD")
    is_payment_event = event_type == "payment"

    if not is_order_event and not is_payment_event:
        return jsonify({"ok": True, "ignored": event_type or "unknown"}), 200
    if not data_id:
        return jsonify({"ok": True, "ignored": "missing_id"}), 200
    if not is_mp_configured():
        return jsonify({"ok": True, "ignored": "mp_not_configured"}), 200

    conn = get_conn()
    try:
        if is_order_event:
            try:
                mp_data = fetch_order(data_id)
            except MercadoPagoError as exc:
                print(f"[AVISO MP WEBHOOK ORDER] {exc}")
                return jsonify({"ok": False, "error": "fetch_failed"}), 200
            updated_order, reason = _apply_mp_order_to_order(conn, mp_data)
        else:
            if not data_id.isdigit():
                return jsonify({"ok": True, "ignored": "invalid_payment_id"}), 200
            try:
                mp_data = fetch_payment(data_id)
            except MercadoPagoError as exc:
                print(f"[AVISO MP WEBHOOK PAYMENT] {exc}")
                return jsonify({"ok": False, "error": "fetch_failed"}), 200
            updated_order, reason = _apply_mp_payment_to_order(conn, mp_data)

        if updated_order is None:
            print(f"[AVISO MP WEBHOOK] Evento {data_id} ignorado: {reason}")
            return jsonify({"ok": True, "status": "ignored", "reason": reason}), 200
        event_key = f"{x_request_id or data_id}:{updated_order.get('payment_status', '')}"[:120]
        conn.execute(
            "INSERT OR IGNORE INTO webhook_events (event_key, received_at) VALUES (?, ?)",
            (event_key, utc_now()),
        )
        conn.commit()
        return jsonify({"ok": True, "order_code": updated_order["order_code"]}), 200
    finally:
        conn.close()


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


@app.route("/api/addresses")
@require_auth
def list_addresses():
    conn = get_conn()
    try:
        user = _current_user(conn)
        return jsonify({"addresses": _list_user_addresses(conn, user["id"])})
    finally:
        conn.close()


@app.route("/api/addresses", methods=["POST"])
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


@app.route("/api/addresses/<int:addr_id>", methods=["PUT"])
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


@app.route("/api/addresses/<int:addr_id>/default", methods=["POST"])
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


@app.route("/api/addresses/<int:addr_id>", methods=["DELETE"])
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


_TRACK_SYNC_LAST: dict[int, float] = {}
_TRACK_SYNC_TTL_SECONDS = 300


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
    if not is_envia_configured() or not order_rows:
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
    tracked = track_shipments(tnums)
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


@app.route("/api/orders/mine")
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
            changed, _ = _sync_tracking_for_orders(conn, rows, force=False)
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


# ---- Panel de Gestión (Administrador y Dueño) ----

@app.route("/api/manage/dashboard")
@require_roles("admin", "owner")
def manage_dashboard():
    conn = get_conn()
    try:
        purge_expired_artworks(conn, UPLOADS_DIR)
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


@app.route("/api/manage/artworks/detect-crop", methods=["POST"])
@require_roles("admin", "owner")
def detect_artwork_crop():
    limited = _enforce_rate_limit(
        "manage_detect_crop",
        limit=40,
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


@app.route("/api/manage/artworks", methods=["POST"])
@require_roles("admin", "owner")
def create_artwork():
    is_multipart = request.content_type and "multipart/form-data" in request.content_type
    data = request.form if is_multipart else (request.get_json(silent=True) or {})

    title = str(data.get("title", "")).strip()
    artist = str(data.get("artist", ARTIST_DEFAULT)).strip() or ARTIST_DEFAULT
    dimensions = str(data.get("dimensions", "")).strip()
    category = str(data.get("category", CATEGORIES[0])).strip()
    technique = str(data.get("technique", "")).strip()
    description = str(data.get("description", "")).strip()
    status = str(data.get("status", "disponible")).strip()
    featured = 1 if _parse_bool(data.get("featured", False)) else 0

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


@app.route("/api/manage/artworks/<int:artwork_id>", methods=["PUT"])
@require_roles("admin", "owner")
def update_artwork(artwork_id: int):
    is_multipart = request.content_type and "multipart/form-data" in request.content_type
    data = request.form if is_multipart else (request.get_json(silent=True) or {})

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
        old_upload = None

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
                old_upload = os.path.join(UPLOADS_DIR, image_filename)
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

        if old_upload and os.path.isfile(old_upload):
            try:
                os.remove(old_upload)
            except OSError:
                pass

        row = conn.execute("SELECT * FROM artworks WHERE id = ?", (artwork_id,)).fetchone()
        return jsonify(
            {
                "artwork": _serialize_artwork(row, include_folio=True, settings=get_settings(conn)),
                "categories": get_categories(conn),
            }
        )
    finally:
        conn.close()


@app.route("/api/manage/artworks/<int:artwork_id>/certificate.pdf")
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
        base_url = request.url_root.rstrip("/")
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


@app.route("/api/manage/artworks/trash")
@require_roles("admin", "owner")
def list_trashed_artworks():
    conn = get_conn()
    try:
        purge_expired_artworks(conn, UPLOADS_DIR)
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


@app.route("/api/manage/artworks/<int:artwork_id>", methods=["DELETE"])
@require_roles("admin", "owner")
def delete_artwork(artwork_id: int):
    conn = get_conn()
    try:
        purge_expired_artworks(conn, UPLOADS_DIR)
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


@app.route("/api/manage/artworks/<int:artwork_id>/restore", methods=["POST"])
@require_roles("admin", "owner")
def restore_artwork(artwork_id: int):
    conn = get_conn()
    try:
        purge_expired_artworks(conn, UPLOADS_DIR)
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


@app.route("/api/manage/artworks/<int:artwork_id>/permanent", methods=["DELETE"])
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
            fname = os.path.basename(str(existing["image_filename"]))
            if fname:
                path = os.path.join(UPLOADS_DIR, fname)
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        _log_security_event(
            "artwork_deleted_permanent",
            user_id=session.get("user_id"),
            artwork_id=artwork_id,
        )
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/manage/categories")
@require_roles("admin", "owner")
def manage_list_categories():
    conn = get_conn()
    try:
        return jsonify({"categories": get_categories_with_counts(conn)})
    finally:
        conn.close()


@app.route("/api/manage/categories", methods=["POST"])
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


@app.route("/api/manage/categories/<int:cat_id>", methods=["DELETE"])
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


@app.route("/api/manage/orders")
@require_roles("admin", "owner")
def manage_orders():
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC, id DESC").fetchall()
        try:
            changed, _ = _sync_tracking_for_orders(conn, rows, force=False)
            if changed:
                rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC, id DESC").fetchall()
        except EnviaError as exc:
            print(f"[AVISO SYNC RASTREO MANAGE] {exc}")
        return jsonify({"orders": [_serialize_order(conn, r) for r in rows]})
    finally:
        conn.close()


@app.route("/api/manage/orders/<int:order_id>", methods=["PATCH"])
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
                    _cancel_label_for_order(conn, order_id)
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


@app.route("/api/orders/<int:order_id>/claim", methods=["POST"])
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
                p = os.path.join(CLAIMS_DIR, fn)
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
        recipients = _get_owner_notification_emails(conn)
        _log_security_event("damage_claim_created", order_id=order_id, user_id=user["id"], photos=len(saved_files))
        _notify_owner_damage_claim_bg(
            recipients=recipients,
            order=order_dict,
            claim={"description": description, "photo_count": len(saved_files)},
            gallery_name=gallery_name,
            base_url=_resolve_app_base_url(),
        )
        return jsonify({"ok": True, "order": serialized}), 201
    except Exception:
        for fn in saved_files:
            p = os.path.join(CLAIMS_DIR, fn)
            if os.path.isfile(p):
                os.remove(p)
        raise
    finally:
        conn.close()


@app.route("/api/orders/<int:order_id>/claim/photo/<filename>")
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

    base_real = os.path.realpath(CLAIMS_DIR)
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


@app.route("/api/manage/orders/<int:order_id>/claim", methods=["PATCH"])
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


@app.route("/api/manage/orders/<int:order_id>/generate-label", methods=["POST"])
@require_roles("admin", "owner")
def manage_generate_label(order_id: int):
    conn = get_conn()
    try:
        try:
            order_data, label_info, already = _generate_label_for_order(conn, order_id, mark_shipped=True)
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


@app.route("/api/manage/orders/<int:order_id>/cancel-label", methods=["POST"])
@require_roles("admin", "owner")
def manage_cancel_label(order_id: int):
    conn = get_conn()
    try:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            return jsonify({"error": "Pedido no encontrado."}), 404
        try:
            res = _cancel_label_for_order(conn, order_id)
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


@app.route("/api/manage/orders/<int:order_id>/sync-tracking", methods=["POST"])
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
            _, info_map = _sync_tracking_for_orders(conn, [order], force=True)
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


@app.route("/api/webhooks/envia", methods=["POST", "GET", "HEAD"])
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
        if not is_envia_configured():
            return jsonify({"ok": True, "ignored": "envia_not_configured"})
        # Seguridad anti-suplantación: siempre re-verifica el estado real contra la API de Envia.com
        try:
            changed, info_map = _sync_tracking_for_orders(conn, [order], force=True)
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


@app.route("/api/manage/settings", methods=["PUT"])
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
            _QUOTE_CACHE.clear()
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


# ---- Suscripciones de promociones y avisos ----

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


@app.route("/api/promotions/unsubscribe/<token>")
@app.route("/api/vip/unsubscribe/<token>")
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


@app.route("/api/manage/promotions")
@app.route("/api/manage/vip")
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


@app.route("/api/manage/promotions/export.csv")
@app.route("/api/manage/vip/export.csv")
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


@app.route("/api/manage/promotions/notify-artwork/<int:artwork_id>", methods=["POST"])
@app.route("/api/manage/vip/notify-artwork/<int:artwork_id>", methods=["POST"])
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


@app.route("/api/manage/promotions/<int:sub_id>", methods=["DELETE"])
@app.route("/api/manage/vip/<int:sub_id>", methods=["DELETE"])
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


@app.route("/api/manage/artist-photo", methods=["POST"])
@require_roles("admin", "owner")
def upload_artist_photo():
    image_file = request.files.get("photo") or request.files.get("image")
    if image_file is None or not image_file.filename:
        return jsonify({"error": "Selecciona una imagen para el retrato del artista."}), 400

    try:
        saved_filename = _save_uploaded_image(image_file)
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
            old_path = os.path.join(UPLOADS_DIR, old_filename)
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        settings = get_settings(conn)
        return jsonify({"artist": _serialize_artist(settings)})
    finally:
        conn.close()


# ---- Administración de Usuarios (Solo Administrador) ----

@app.route("/api/admin/users")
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


@app.route("/api/admin/users", methods=["POST"])
@require_roles("admin")
def create_user():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip().lower()
    email = str(data.get("email", "")).strip().lower()
    full_name = str(data.get("full_name", "")).strip()
    role = str(data.get("role", "cliente")).strip()
    password = str(data.get("password", ""))

    if not _clean_username(username):
        return jsonify({"error": "Usuario inválido (3-32 caracteres)."}), 400
    if not _clean_email(email):
        return jsonify({"error": "Correo inválido."}), 400
    if len(full_name) < 2:
        return jsonify({"error": "Ingresa el nombre completo."}), 400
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


@app.route("/api/admin/users/<int:user_id>", methods=["PATCH"])
@require_roles("admin")
def update_user(user_id: int):
    data = request.get_json(silent=True) or {}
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

        if target["id"] == me["id"]:
            if not new_active:
                return jsonify({"error": "No puedes desactivar tu propia cuenta de administrador."}), 400
            if new_role != "admin":
                return jsonify({"error": "No puedes quitar tu propio rol de administrador."}), 400

        if "password" in data and str(data["password"]).strip():
            new_pw = str(data["password"])
            if len(new_pw) < 8:
                return jsonify({"error": "La nueva contraseña debe tener al menos 8 caracteres."}), 400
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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    debug = os.environ.get("FLASK_ENV", "production").lower() == "development"
    app.run(host="127.0.0.1", port=port, debug=debug)
