"""Generación idempotente de miniaturas optimizadas (WebP y JPEG) para img/ y uploads/."""

import hashlib
import os
import sys
import uuid

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 40_000_000

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(BASE_DIR, "img")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
THUMBS_DIR = os.path.join(BASE_DIR, "static", "thumbs")

ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VARIANTS = {
    "thumb": (600, 750, 80, 82),    # (max_w, max_h, webp_q, jpg_q)
    "detail": (1200, 1400, 84, 85),
}


def source_dir(source: str) -> str:
    return IMG_DIR if source == "img" else UPLOADS_DIR


def variant_key(source: str, filename: str, mtime: int, variant: str) -> str:
    digest = hashlib.sha256(f"{source}:{filename}:{mtime}:{variant}".encode("utf-8")).hexdigest()[:24]
    return digest


def variant_paths(source: str, filename: str, original_path: str, variant: str = "thumb") -> tuple[str, str]:
    mtime = int(os.path.getmtime(original_path))
    digest = variant_key(source, filename, mtime, variant)
    width = VARIANTS[variant][0]
    webp_path = os.path.join(THUMBS_DIR, f"{digest}_{width}.webp")
    jpg_path = os.path.join(THUMBS_DIR, f"{digest}_{width}.jpg")
    return webp_path, jpg_path


def _to_rgb(im: Image.Image) -> Image.Image:
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (18, 16, 14))
        alpha = im.convert("RGBA")
        bg.paste(alpha, mask=alpha.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _atomic_save(im: Image.Image, target_path: str, fmt: str, quality: int) -> None:
    tmp_path = f"{target_path}.{uuid.uuid4().hex[:6]}.tmp"
    save_kwargs = {"format": fmt, "quality": quality}
    if fmt == "JPEG":
        save_kwargs["optimize"] = True
        save_kwargs["progressive"] = True
    elif fmt == "WEBP":
        save_kwargs["method"] = 4
    im.save(tmp_path, **save_kwargs)
    os.replace(tmp_path, target_path)


def ensure_variants(
    source: str,
    filename: str,
    original_path: str,
    variant: str = "thumb",
) -> tuple[str, str]:
    """Garantiza que existan WebP y JPEG para la variante solicitada."""
    os.makedirs(THUMBS_DIR, exist_ok=True)
    webp_path, jpg_path = variant_paths(source, filename, original_path, variant)
    src_mtime = os.path.getmtime(original_path)

    need_webp = not os.path.isfile(webp_path) or os.path.getmtime(webp_path) < src_mtime
    need_jpg = not os.path.isfile(jpg_path) or os.path.getmtime(jpg_path) < src_mtime

    if not need_webp and not need_jpg:
        return webp_path, jpg_path

    max_w, max_h, webp_q, jpg_q = VARIANTS[variant]
    with Image.open(original_path) as raw:
        rgb = _to_rgb(raw)
        rgb.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        if need_webp:
            _atomic_save(rgb, webp_path, "WEBP", webp_q)
        if need_jpg:
            _atomic_save(rgb, jpg_path, "JPEG", jpg_q)

    return webp_path, jpg_path


def build_all() -> dict:
    os.makedirs(THUMBS_DIR, exist_ok=True)
    stats = {"processed": 0, "skipped": 0, "errors": 0, "orig_bytes": 0, "webp600_bytes": 0, "webp1200_bytes": 0}

    for source in ("img", "uploads"):
        folder = source_dir(source)
        if not os.path.isdir(folder):
            continue
        for fname in sorted(os.listdir(folder)):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in ALLOWED_EXTS:
                continue
            full_path = os.path.join(folder, fname)
            if not os.path.isfile(full_path):
                continue
            stats["orig_bytes"] += os.path.getsize(full_path)
            try:
                src_mtime = os.path.getmtime(full_path)
                already_fresh = True
                for var in VARIANTS:
                    wp, jp = variant_paths(source, fname, full_path, var)
                    if not (os.path.isfile(wp) and os.path.isfile(jp) and os.path.getmtime(wp) >= src_mtime and os.path.getmtime(jp) >= src_mtime):
                        already_fresh = False
                        break
                wp600, _ = ensure_variants(source, fname, full_path, "thumb")
                wp1200, _ = ensure_variants(source, fname, full_path, "detail")
                stats["webp600_bytes"] += os.path.getsize(wp600)
                stats["webp1200_bytes"] += os.path.getsize(wp1200)
                if already_fresh:
                    stats["skipped"] += 1
                else:
                    stats["processed"] += 1
            except Exception as exc:
                stats["errors"] += 1
                print(f"[AVISO] No se pudo generar miniatura para {source}/{fname}: {exc}", file=sys.stderr)

    return stats


if __name__ == "__main__":
    result = build_all()
    orig_mb = result["orig_bytes"] / (1024 * 1024)
    w600_mb = result["webp600_bytes"] / (1024 * 1024)
    w1200_mb = result["webp1200_bytes"] / (1024 * 1024)
    print(
        f"THUMBS_READY processed={result['processed']} skipped={result['skipped']} "
        f"errors={result['errors']} orig={orig_mb:.2f}MB webp600={w600_mb:.2f}MB webp1200={w1200_mb:.2f}MB"
    )
    if result["errors"] > 0:
        sys.exit(1)
