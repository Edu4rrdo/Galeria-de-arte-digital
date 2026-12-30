"""Constantes, seguridad, sesiones, validadores, media y serializadores compartidos."""

import hashlib
import hmac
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

from flask import current_app, jsonify, request, send_file, session
from PIL import Image, ImageOps

from backend.data.catalog_seed import ARTIST_DEFAULT
from backend.data.db import BASE_DIR, get_conn, get_setting, get_settings, utc_now
from backend.services.artwork_crop import auto_crop_artwork
from backend.services.totp_auth import generate_recovery_codes, normalize_recovery_code, verify_totp
from scripts.build_thumbs import ensure_variants

Image.MAX_IMAGE_PIXELS = 40_000_000
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "MPO"}
ALLOWED_MIME_PREFIXES = (
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/pjpeg",
    "application/octet-stream",
    "",
)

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

OTP_EXPIRES_MINUTES = 15
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5

_security_logger = logging.getLogger("galan.security")
if not _security_logger.handlers:
    _sec_handler = logging.StreamHandler()
    _sec_handler.setFormatter(logging.Formatter("[SECURITY] %(asctime)s %(message)s"))
    _security_logger.addHandler(_sec_handler)
    _security_logger.setLevel(logging.INFO)
    _security_logger.propagate = False

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_STORE: dict[str, list[float]] = {}

_PIXEL_CACHE_LOCK = threading.Lock()
_PIXEL_CACHE = {"ts": 0.0, "meta": "", "tiktok": ""}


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


def _check_rate_limit(bucket: str, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    now = time.time()
    cutoff = now - window_seconds
    store_key = f"{bucket}:{key}"[:160]
    conn = None
    try:
        conn = get_conn()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM rate_limit_hits WHERE store_key = ? AND hit_ts <= ?",
            (store_key, cutoff),
        )
        if secrets.randbelow(64) == 0:
            conn.execute("DELETE FROM rate_limit_hits WHERE hit_ts <= ?", (now - 3600,))
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, MIN(hit_ts) AS oldest FROM rate_limit_hits WHERE store_key = ?",
            (store_key,),
        ).fetchone()
        cnt = int(row["cnt"] or 0) if row is not None else 0
        if cnt >= limit:
            oldest = float(row["oldest"] or now)
            retry_after = max(1, int(oldest + window_seconds - now) + 1)
            conn.commit()
            return False, retry_after
        conn.execute(
            "INSERT INTO rate_limit_hits (store_key, hit_ts) VALUES (?, ?)",
            (store_key, now),
        )
        conn.commit()
        return True, 0
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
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
    finally:
        if conn is not None:
            conn.close()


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


def _role_label(role: str) -> str:
    return {
        "admin": "Administrador",
        "owner": "Dueño",
        "cliente": "Coleccionista",
    }.get(role, role)


def _hash_otp(email: str, code: str) -> str:
    key = current_app.config["SECRET_KEY"].encode("utf-8")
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
    key = current_app.config["SECRET_KEY"].encode("utf-8")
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
        if sess_ver is None:
            session.clear()
            return None
        try:
            if int(sess_ver) != int(row["session_version"] or 1):
                session.clear()
                return None
        except (TypeError, ValueError):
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
    exact_cents = math.ceil(((base + f) / (1.0 - r)) * 100.0 - 1e-9)
    commercial_cents = (exact_cents // 1000) * 1000 + 999
    return round(commercial_cents / 100.0, 2)


def _gross_up_shipping_price(net_shipping: float, settings: dict | None) -> float:
    base = round(float(net_shipping or 0.0), 2)
    enabled, r, _ = _mp_fee_params(settings)
    if not enabled or base <= 0 or r >= 0.9:
        return base
    exact_cents = math.ceil((base / (1.0 - r)) * 100.0 - 1e-9)
    return round(exact_cents / 100.0, 2)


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
        original_url = f"/media/obra/{slug}/original?v={ver}"
        image_url = detail_url
    else:
        image_url, thumb_url = _media_urls(row["image_source"], row["image_filename"])
        detail_url = image_url
        original_url = image_url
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
        "original_url": original_url,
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


def _clean_social_url(value: str) -> str:
    url = str(value or "").strip()[:300]
    if not url:
        return ""
    if re.search(r'[\s<>"\'\x00-\x1f]', url):
        raise ValueError("El enlace de red social contiene caracteres no válidos.")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("https", "http") or not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("El enlace de red social debe ser una URL válida (https:// o http://).")
    return url


def _safe_remove_upload(filename: str) -> bool:
    """Elimina de forma segura un archivo confinado estrictamente dentro de UPLOADS_DIR."""
    fname = str(filename or "").strip()
    if (
        not fname
        or fname in (".", "..")
        or "/" in fname
        or "\\" in fname
        or "\x00" in fname
        or os.path.basename(fname) != fname
    ):
        return False
    real_base = os.path.realpath(UPLOADS_DIR)
    real_target = os.path.realpath(os.path.join(UPLOADS_DIR, fname))
    if not real_target.startswith(real_base + os.sep) or not os.path.isfile(real_target):
        return False
    try:
        os.remove(real_target)
        return True
    except OSError:
        return False


def _resolve_app_base_url() -> str:
    configured = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return request.url_root.rstrip("/")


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
