"""Implementación RFC 6238 TOTP (2FA), códigos QR SVG locales y códigos de recuperación."""

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote

import segno

RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_secret() -> str:
    """Genera un secreto Base32 de 160 bits (32 caracteres sin padding)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def format_secret_groups(secret: str) -> str:
    clean = re.sub(r"\s+", "", str(secret or "")).upper()
    return " ".join(clean[i : i + 4] for i in range(0, len(clean), 4))


def _decode_secret(secret: str) -> bytes:
    clean = re.sub(r"[\s-]+", "", str(secret or "")).upper()
    pad = (-len(clean)) % 8
    return base64.b32decode(clean + ("=" * pad), casefold=True)


def _hotp(secret: str, counter: int, digits: int = 6) -> str:
    key = _decode_secret(secret)
    msg = struct.pack(">Q", int(counter))
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def generate_totp(secret: str, for_time: int | None = None, step: int = 30, digits: int = 6) -> str:
    ts = int(time.time()) if for_time is None else int(for_time)
    return _hotp(secret, ts // step, digits=digits)


def verify_totp(
    secret: str,
    code: str,
    last_step: int = 0,
    window: int = 1,
    step: int = 30,
    for_time: int | None = None,
) -> int | None:
    """Verifica un código TOTP de 6 dígitos con ventana ±1 y protección anti-reuso."""
    clean_code = re.sub(r"\s+", "", str(code or ""))
    if not secret or not re.match(r"^\d{6}$", clean_code):
        return None
    ts = int(time.time()) if for_time is None else int(for_time)
    current_counter = ts // step
    for delta in range(-window, window + 1):
        candidate_counter = current_counter + delta
        if candidate_counter <= int(last_step or 0):
            continue
        expected = _hotp(secret, candidate_counter, digits=6)
        if hmac.compare_digest(expected, clean_code):
            return candidate_counter
    return None


def build_otpauth_uri(
    secret: str,
    account_name: str,
    issuer: str = "Galán Galería Digital",
) -> str:
    label = f"{quote(issuer)}:{quote(account_name)}"
    return (
        f"otpauth://totp/{label}"
        f"?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
    )


def build_qr_data_uri(otpauth_uri: str) -> str:
    qr = segno.make(otpauth_uri, error="m")
    return qr.svg_data_uri(scale=5, border=2, dark="#0d0c0b", light="#f4efe6")


def generate_recovery_codes(count: int = 8) -> list[str]:
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def normalize_recovery_code(raw: str) -> str:
    return re.sub(r"[\s-]+", "", str(raw or "")).upper()
