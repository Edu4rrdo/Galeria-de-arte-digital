"""Generador de Certificado de Autenticidad y Ficha Técnica en PDF (US Letter)."""

import io
import os
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlparse

import segno
from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = letter  # 612 x 792 pt

# Paleta de impresión de galería (papel blanco/marfil, dorado museo, tinta carbón)
COLOR_BG_WHITE = colors.HexColor("#FFFFFF")
COLOR_BG_IVORY = colors.HexColor("#FAF7F0")
COLOR_GOLD = colors.HexColor("#B08D52")
COLOR_GOLD_LIGHT = colors.HexColor("#C9A66B")
COLOR_INK = colors.HexColor("#1F1B16")
COLOR_MUTED = colors.HexColor("#5D554A")
COLOR_BORDER = colors.HexColor("#E2D7C3")
COLOR_PLACEHOLDER = colors.HexColor("#F2ECE1")

SPANISH_MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def _pdf_safe(text: str) -> str:
    """Sanitiza texto a cp1252 para compatibilidad segura con fuentes Type 1 de ReportLab."""
    raw = str(text if text is not None else "")
    raw = (
        raw.replace("\u2026", "...")
        .replace("\u00a0", " ")
        .replace("\u2212", "-")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    raw = " ".join(raw.split())
    return raw.encode("cp1252", errors="ignore").decode("cp1252")


def _normalize_person_name(value: str) -> str:
    """Normaliza nombres para comparación insensible a mayúsculas, acentos y espacios."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.lower().split())


def _format_spanish_date(dt: datetime | None = None) -> str:
    if dt is None:
        dt = datetime.now(timezone.utc)
    month_name = SPANISH_MONTHS[dt.month - 1]
    return f"{dt.day} de {month_name} de {dt.year}"


def _prepare_artwork_image(image_path: str | None) -> tuple[bytes, int, int] | None:
    """Carga, corrige EXIF, aplana transparencia sobre blanco y comprime la obra para PDF."""
    if not image_path or not os.path.isfile(image_path):
        return None
    try:
        with Image.open(image_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                alpha = im.convert("RGBA")
                bg.paste(alpha, mask=alpha.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=92, optimize=True)
            return out.getvalue(), im.width, im.height
    except Exception:
        return None


def _prepare_qr_png(public_url: str) -> bytes:
    """Genera un código QR local en memoria en formato PNG."""
    qr = segno.make_qr(public_url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=4, border=1, dark="#1F1B16", light="#FFFFFF")
    return buf.getvalue()


def _truncate_lines(
    text: str, font_name: str, font_size: float, max_width: float, max_lines: int
) -> list[str]:
    clean = _pdf_safe(text)
    if not clean:
        return []
    lines = simpleSplit(clean, font_name, font_size, max_width)
    if len(lines) <= max_lines:
        return lines
    kept = lines[:max_lines]
    last = kept[-1].rstrip(" .,;:")
    while last and len(simpleSplit(f"{last}...", font_name, font_size, max_width)) > 1:
        last = last[:-1].rstrip(" .,;:")
    kept[-1] = f"{last}..." if last else "..."
    return kept


def _draw_double_border(c: canvas.Canvas) -> None:
    """Marco doble dorado museo con pequeños remates geométricos en las esquinas."""
    outer = 24
    inner = 30
    c.setFillColor(COLOR_BG_WHITE)
    c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(1.2)
    c.rect(outer, outer, PAGE_W - 2 * outer, PAGE_H - 2 * outer, stroke=1, fill=0)

    c.setStrokeColor(COLOR_GOLD_LIGHT)
    c.setLineWidth(0.55)
    c.rect(inner, inner, PAGE_W - 2 * inner, PAGE_H - 2 * inner, stroke=1, fill=0)

    # Remates geométricos en las 4 esquinas
    arm = 11
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(1.1)
    corners = [
        (inner, inner, 1, 1),
        (PAGE_W - inner, inner, -1, 1),
        (inner, PAGE_H - inner, 1, -1),
        (PAGE_W - inner, PAGE_H - inner, -1, -1),
    ]
    for cx, cy, dx, dy in corners:
        c.line(cx, cy + dy * arm, cx + dx * arm, cy + dy * arm)
        c.line(cx + dx * arm, cy, cx + dx * arm, cy + dy * arm)
        # Pequeño rombo interior
        d = 2.6
        rx = cx + dx * 4.5
        ry = cy + dy * 4.5
        p = c.beginPath()
        p.moveTo(rx, ry + d)
        p.lineTo(rx + d, ry)
        p.lineTo(rx, ry - d)
        p.lineTo(rx - d, ry)
        p.close()
        c.setFillColor(COLOR_GOLD)
        c.drawPath(p, stroke=0, fill=1)


def _draw_logo_emblem(c: canvas.Canvas, cx: float, cy: float, radius: float = 20.0) -> None:
    """Dibuja el isotipo GA oficial (static/logo-mark.png) con respaldo vectorial."""
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logo_path = os.path.join(repo_root, "static", "logo-mark.png")
    if os.path.isfile(logo_path):
        try:
            with Image.open(logo_path) as raw:
                rgba = raw.convert("RGBA")
                r, g, b, a = rgba.split()
                r = r.point(lambda p: int(p * 0.86))
                g = g.point(lambda p: int(p * 0.84))
                b = b.point(lambda p: int(p * 0.80))
                darkened = Image.merge("RGBA", (r, g, b, a))
                buf = io.BytesIO()
                darkened.save(buf, format="PNG")
                buf.seek(0)
            size = radius * 2.25
            c.drawImage(
                ImageReader(buf),
                cx - size / 2.0,
                cy - size / 2.0,
                width=size,
                height=size,
                preserveAspectRatio=True,
                mask="auto",
            )
            return
        except Exception:
            pass

    # Respaldo vectorial en caso de no existir static/logo-mark.png
    c.setFillColor(COLOR_BG_IVORY)
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(1.7)
    c.circle(cx, cy, radius, stroke=1, fill=1)

    c.setStrokeColor(COLOR_GOLD_LIGHT)
    c.setLineWidth(0.5)
    c.circle(cx, cy, radius - 3.2, stroke=1, fill=0)

    c.setFillColor(COLOR_GOLD)
    c.setFont("Times-Bold", radius * 1.15)
    c.drawCentredString(cx, cy - radius * 0.36, "G")


def _draw_header(
    c: canvas.Canvas,
    settings: dict,
    folio: str,
    issued_label: str,
    subtitle: str = "CERTIFICADO DE AUTENTICIDAD Y FICHA TÉCNICA",
) -> float:
    """Dibuja el encabezado de la galería y el recuadro de folio. Devuelve Y inferior."""
    left_x = 50
    right_x = PAGE_W - 50
    top_y = PAGE_H - 54

    gallery_name = _pdf_safe(settings.get("gallery_name") or "Galería Galán")
    location = _pdf_safe(settings.get("artist_location") or "Veracruz, México")

    # Emblema G
    emblem_r = 19.5
    emblem_cx = left_x + emblem_r
    emblem_cy = top_y - 22
    _draw_logo_emblem(c, emblem_cx, emblem_cy, emblem_r)

    # Identidad de la galería
    text_x = emblem_cx + emblem_r + 12
    c.setFillColor(COLOR_INK)
    c.setFont("Times-Bold", 15.5)
    c.drawString(text_x, emblem_cy + 8, gallery_name.upper())

    c.setFillColor(COLOR_GOLD)
    c.setFont("Helvetica-Bold", 6.8)
    c.drawString(text_x, emblem_cy - 5, _pdf_safe(subtitle))

    c.setFillColor(COLOR_MUTED)
    c.setFont("Helvetica", 7.8)
    c.drawString(text_x, emblem_cy - 16, location)

    # Recuadro de folio a la derecha
    box_w = 178
    box_h = 46
    box_x = right_x - box_w
    box_y = emblem_cy - box_h / 2 + 1

    c.setFillColor(COLOR_BG_IVORY)
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(0.9)
    c.roundRect(box_x, box_y, box_w, box_h, 3, stroke=1, fill=1)

    c.setFillColor(COLOR_GOLD)
    c.setFont("Helvetica-Bold", 6.4)
    c.drawCentredString(box_x + box_w / 2, box_y + box_h - 11, "FOLIO DE AUTENTICIDAD")

    c.setFillColor(COLOR_INK)
    c.setFont("Courier-Bold", 10.2)
    c.drawCentredString(box_x + box_w / 2, box_y + 18, _pdf_safe(folio))

    c.setFillColor(COLOR_MUTED)
    c.setFont("Helvetica", 6.7)
    c.drawCentredString(box_x + box_w / 2, box_y + 6.5, _pdf_safe(issued_label))

    # Línea divisoria dorada
    divider_y = box_y - 11
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(0.9)
    c.line(left_x, divider_y, right_x, divider_y)
    c.setStrokeColor(COLOR_BORDER)
    c.setLineWidth(0.45)
    c.line(left_x, divider_y - 2.4, right_x, divider_y - 2.4)
    return divider_y - 2.4


def _draw_artwork_frame(
    c: canvas.Canvas, top_y: float, max_h: float, image_path: str | None
) -> float:
    """Dibuja la fotografía centrada con passe-partout limpio. Devuelve Y inferior."""
    max_w = 468
    cx = PAGE_W / 2
    prepared = _prepare_artwork_image(image_path)

    if prepared is None:
        box_w, box_h = 340, min(185, max_h)
        img_x = cx - box_w / 2
        img_y = top_y - box_h
        c.setFillColor(COLOR_PLACEHOLDER)
        c.setStrokeColor(COLOR_BORDER)
        c.setLineWidth(0.8)
        c.rect(img_x, img_y, box_w, box_h, stroke=1, fill=1)
        c.setFillColor(COLOR_MUTED)
        c.setFont("Times-Italic", 11)
        c.drawCentredString(cx, img_y + box_h / 2 - 4, "Imagen de archivo no disponible")
        return img_y

    img_bytes, px_w, px_h = prepared
    scale = min(max_w / max(px_w, 1), max_h / max(px_h, 1))
    draw_w = px_w * scale
    draw_h = px_h * scale

    img_x = cx - draw_w / 2
    # Centrada verticalmente dentro de la banda asignada
    img_y = top_y - (max_h - draw_h) / 2 - draw_h

    # Passe-partout blanco con sombra sutil alineada
    pad = 6
    c.setFillColor(colors.HexColor("#EAE2D3"))
    c.rect(img_x - pad + 3.2, img_y - pad - 3.2, draw_w + 2 * pad, draw_h + 2 * pad, stroke=0, fill=1)

    c.setFillColor(COLOR_BG_WHITE)
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(0.8)
    c.rect(img_x - pad, img_y - pad, draw_w + 2 * pad, draw_h + 2 * pad, stroke=1, fill=1)

    # Borde interior fino pegado a la imagen
    c.drawImage(
        ImageReader(io.BytesIO(img_bytes)),
        img_x,
        img_y,
        width=draw_w,
        height=draw_h,
        preserveAspectRatio=True,
        mask="auto",
    )
    c.setStrokeColor(COLOR_INK)
    c.setLineWidth(0.45)
    c.rect(img_x, img_y, draw_w, draw_h, stroke=1, fill=0)
    return img_y - pad


def _draw_spec_grid(
    c: canvas.Canvas,
    top_y: float,
    artwork: dict,
    folio: str,
    order_context: dict | None,
) -> float:
    """Dibuja la cuadrícula de 2 columnas con la ficha técnica y la nota curatorial."""
    left_x = 50
    total_w = PAGE_W - 100
    col_w = total_w / 2

    creation_year = str(artwork.get("creation_year") or "").strip() or "—"
    rows: list[tuple[tuple[str, str], tuple[str, str]]] = [
        (
            ("ARTISTA / AUTOR", artwork.get("artist") or "Humberto Batista Galán"),
            ("DIMENSIONES", artwork.get("dimensions") or "—"),
        ),
        (
            ("TÉCNICA", artwork.get("technique") or "—"),
            ("AÑO DE CREACIÓN", creation_year),
        ),
        (
            ("CATEGORÍA / SALA", artwork.get("category") or "—"),
            ("EDICIÓN", "Pieza única original (1/1)"),
        ),
    ]
    if order_context:
        rows.append(
            (
                ("ADQUIRENTE / COLECCIONISTA", order_context.get("customer_name") or "—"),
                ("REFERENCIA DE PEDIDO", order_context.get("order_code") or "—"),
            )
        )

    row_h = 33
    description = (artwork.get("description") or "").strip()
    desc_lines = _truncate_lines(description, "Times-Italic", 9.0, total_w - 24, 3) if description else []
    desc_h = (22 + len(desc_lines) * 12) if desc_lines else 0

    grid_h = len(rows) * row_h
    total_h = grid_h + desc_h
    box_bottom = top_y - total_h

    # Fondo suave marfil y borde exterior
    c.setFillColor(COLOR_BG_IVORY)
    c.setStrokeColor(COLOR_BORDER)
    c.setLineWidth(0.8)
    c.rect(left_x, box_bottom, total_w, total_h, stroke=1, fill=1)

    # Acento superior dorado
    c.setStrokeColor(COLOR_GOLD)
    c.setLineWidth(1.2)
    c.line(left_x, top_y, left_x + total_w, top_y)

    # Separador vertical central para filas de 2 columnas
    c.setStrokeColor(COLOR_BORDER)
    c.setLineWidth(0.6)
    c.line(left_x + col_w, top_y - grid_h, left_x + col_w, top_y)

    for idx, (left_pair, right_pair) in enumerate(rows):
        row_top = top_y - idx * row_h
        row_bot = row_top - row_h
        if idx > 0:
            c.setStrokeColor(COLOR_BORDER)
            c.setLineWidth(0.6)
            c.line(left_x, row_top, left_x + total_w, row_top)

        for col_idx, (label, value) in enumerate((left_pair, right_pair)):
            cx = left_x + col_idx * col_w + 12
            c.setFillColor(COLOR_GOLD)
            c.setFont("Helvetica-Bold", 6.5)
            c.drawString(cx, row_top - 11.5, _pdf_safe(label))

            is_folio_cell = label == "FOLIO DE REGISTRO"
            font_name = "Courier-Bold" if is_folio_cell else "Helvetica"
            font_size = 9.0 if is_folio_cell else 9.3
            val_lines = _truncate_lines(value, font_name, font_size, col_w - 22, 1)
            c.setFillColor(COLOR_INK)
            c.setFont(font_name, font_size)
            c.drawString(cx, row_bot + 9.0, val_lines[0] if val_lines else "—")

    if desc_lines:
        desc_top = top_y - grid_h
        c.setStrokeColor(COLOR_BORDER)
        c.setLineWidth(0.6)
        c.line(left_x, desc_top, left_x + total_w, desc_top)

        c.setFillColor(COLOR_GOLD)
        c.setFont("Helvetica-Bold", 6.5)
        c.drawString(left_x + 12, desc_top - 11.5, "NOTA CURATORIAL / DESCRIPCIÓN")

        c.setFillColor(COLOR_MUTED)
        c.setFont("Times-Italic", 9.0)
        ly = desc_top - 23.5
        for line in desc_lines:
            c.drawString(left_x + 12, ly, line)
            ly -= 12

    return box_bottom


def build_artwork_certificate_pdf(
    artwork: dict,
    settings: dict,
    image_path: str | None,
    public_url: str,
    order_context: dict | None = None,
) -> bytes:
    """Genera el PDF descargable (1 página US Letter) con foto, ficha técnica, folio y QR."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, pageCompression=1)

    gallery_name = _pdf_safe(settings.get("gallery_name") or "Galería Galán")
    director_name = _pdf_safe(settings.get("artist_name") or "Humberto Batista Galán")
    contact_email = _pdf_safe(settings.get("contact_email") or "")
    artist = _pdf_safe(artwork.get("artist") or director_name)
    title = _pdf_safe(artwork.get("title") or "Obra sin título")
    folio = _pdf_safe(artwork.get("certificate_folio") or "GAL-COA-SIN-FOLIO")
    creation_year = _pdf_safe(str(artwork.get("creation_year") or "").strip())

    same_person = bool(artist) and (
        _normalize_person_name(artist) == _normalize_person_name(director_name)
    )
    if same_person:
        doc_label = "Certificado de Autenticidad"
        header_subtitle = "CERTIFICADO DE AUTENTICIDAD Y FICHA TÉCNICA"
    else:
        doc_label = "Certificado de Procedencia"
        header_subtitle = "CERTIFICADO DE PROCEDENCIA Y FICHA TÉCNICA"

    c.setTitle(f"{doc_label} - {title} ({folio})")
    c.setAuthor(gallery_name)
    c.setSubject(f"{doc_label} y Ficha Técnica - Folio {folio}")

    # 1. Marco decorativo doble
    _draw_double_border(c)

    # 2. Encabezado + folio
    issued_label = f"Emitido: {_format_spanish_date()}"
    header_bottom = _draw_header(c, settings, folio, issued_label, subtitle=header_subtitle)

    # 3. Fotografía centrada
    photo_top = header_bottom - 14
    photo_band_h = 222 if order_context else 244
    photo_bottom = _draw_artwork_frame(c, photo_top, photo_band_h, image_path)

    # 4. Título y autoría centrados
    title_y = photo_bottom - 24
    title_lines = _truncate_lines(title, "Times-Bold", 18, PAGE_W - 110, 2)
    c.setFillColor(COLOR_INK)
    c.setFont("Times-Bold", 18)
    for line in title_lines:
        c.drawCentredString(PAGE_W / 2, title_y, line)
        title_y -= 20

    c.setFillColor(COLOR_MUTED)
    c.setFont("Times-Italic", 11)
    subtitle_line = f"Obra original de {artist}" + (f" · {creation_year}" if creation_year else "")
    c.drawCentredString(PAGE_W / 2, title_y + 2, subtitle_line)

    # Pequeño ornamento bajo subtítulo
    orn_y = title_y - 7
    c.setStrokeColor(COLOR_GOLD_LIGHT)
    c.setLineWidth(0.7)
    c.line(PAGE_W / 2 - 42, orn_y, PAGE_W / 2 + 42, orn_y)

    # 5. Ficha técnica estructurada + nota curatorial
    spec_top = orn_y - 12
    spec_bottom = _draw_spec_grid(c, spec_top, artwork, folio, order_context)

    # 6. Declaración formal (autenticidad si es obra propia; procedencia si es de otro artista)
    if same_person:
        statement_text = (
            f"Por medio del presente documento, {gallery_name} certifica que la obra titulada "
            f"“{title}”, realizada por {artist}, es una creación original registrada en nuestro "
            f"archivo permanente bajo el folio {folio}. Este certificado acredita su autenticidad "
            f"y procedencia. Todos los derechos de reproducción y propiedad intelectual permanecen "
            f"reservados a favor del autor."
        )
    else:
        statement_text = (
            f"Por medio del presente documento, {gallery_name} certifica la procedencia y el "
            f"registro en catálogo de la obra titulada “{title}”, de autoría de {artist}, "
            f"archivada bajo el folio {folio}. Este documento acredita su adquisición y respaldo "
            f"a través de {gallery_name}. Los derechos de autor corresponden a su respectivo titular."
        )
    stmt_lines = _truncate_lines(statement_text, "Times-Roman", 8.8, PAGE_W - 112, 4)
    stmt_y = spec_bottom - 18
    c.setFillColor(COLOR_INK)
    c.setFont("Times-Roman", 8.8)
    for line in stmt_lines:
        c.drawCentredString(PAGE_W / 2, stmt_y, line)
        stmt_y -= 11.8

    # 7. Pie con firmas y código QR local
    qr_size = 64
    qr_x = PAGE_W - 50 - qr_size - 4
    qr_y = 70

    # Línea de pie de página micro
    parsed = urlparse(public_url or "")
    host = _pdf_safe(parsed.netloc or "")
    footer_parts = [p for p in (gallery_name, contact_email, host) if p]
    footer_line = "  ·  ".join(footer_parts)
    c.setStrokeColor(COLOR_BORDER)
    c.setLineWidth(0.5)
    c.line(50, 50, PAGE_W - 50, 50)
    c.setFillColor(COLOR_MUTED)
    c.setFont("Helvetica", 6.8)
    c.drawCentredString(PAGE_W / 2, 39, footer_line)

    # Firma única de la galería (nunca deja una línea en blanco para artistas externos)
    sig_line_y = 92
    sig_x1, sig_x2 = 110, 340
    sig_cx = (sig_x1 + sig_x2) / 2
    signer_name = artist if same_person else director_name
    signer_role = (
        f"Artista y Dirección · {gallery_name}"
        if same_person
        else f"Dirección · {gallery_name}"
    )
    c.setStrokeColor(COLOR_INK)
    c.setLineWidth(0.75)
    c.line(sig_x1, sig_line_y, sig_x2, sig_line_y)
    c.setFillColor(COLOR_INK)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString(
        sig_cx, sig_line_y - 11, _truncate_lines(signer_name, "Helvetica-Bold", 8.5, 224, 1)[0]
    )
    c.setFillColor(COLOR_MUTED)
    c.setFont("Helvetica", 7.2)
    c.drawCentredString(
        sig_cx,
        sig_line_y - 21,
        _truncate_lines(signer_role, "Helvetica", 7.2, 224, 1)[0],
    )

    # QR de verificación en línea
    if public_url:
        try:
            qr_png = _prepare_qr_png(public_url)
            c.setFillColor(COLOR_BG_WHITE)
            c.setStrokeColor(COLOR_GOLD_LIGHT)
            c.setLineWidth(0.75)
            c.rect(qr_x - 3, qr_y - 3, qr_size + 6, qr_size + 6, stroke=1, fill=1)
            c.drawImage(
                ImageReader(io.BytesIO(qr_png)),
                qr_x,
                qr_y,
                width=qr_size,
                height=qr_size,
                preserveAspectRatio=True,
            )
            c.setFillColor(COLOR_MUTED)
            c.setFont("Helvetica", 6.4)
            c.drawCentredString(qr_x + qr_size / 2, qr_y - 11, "Verificar obra en línea")
        except Exception:
            pass

    c.showPage()
    c.save()
    return buf.getvalue()
