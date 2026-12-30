"""Generador de material de marketing impreso (tarjetas, exhibidores de acrílico y cédulas QR)."""

import io
import os
from urllib.parse import urlparse

import segno
from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

CM = 28.3464566929  # 1 cm en puntos tipográficos (10 mm)
LETTER_W, LETTER_H = letter  # 612 x 792 pt

THEMES = {
    "dark": {
        "bg": colors.HexColor("#141210"),
        "panel": colors.HexColor("#1D1915"),
        "gold": colors.HexColor("#C9A66B"),
        "gold_soft": colors.HexColor("#8C7348"),
        "ink": colors.HexColor("#F4EFE6"),
        "muted": colors.HexColor("#B8AF9E"),
        "border": colors.HexColor("#3E3426"),
        "qr_dark": "#141210",
        "qr_bg": colors.HexColor("#FFFFFF"),
        "crop": colors.HexColor("#777777"),
        "placeholder": colors.HexColor("#24201B"),
        "logo_darken": False,
    },
    "ivory": {
        "bg": colors.HexColor("#FFFFFF"),
        "panel": colors.HexColor("#FFFFFF"),
        "gold": colors.HexColor("#B08D52"),
        "gold_soft": colors.HexColor("#C9A66B"),
        "ink": colors.HexColor("#1F1B16"),
        "muted": colors.HexColor("#5D554A"),
        "border": colors.HexColor("#DFD3BD"),
        "qr_dark": "#1F1B16",
        "qr_bg": colors.HexColor("#FFFFFF"),
        "crop": colors.HexColor("#777777"),
        "placeholder": colors.HexColor("#FFFFFF"),
        "logo_darken": True,
    },
}


def _theme_palette(theme: str) -> dict:
    return THEMES["dark"] if str(theme or "").strip().lower() == "dark" else THEMES["ivory"]


def _pdf_safe(text: str) -> str:
    """Sanitiza texto a cp1252 para compatibilidad segura con fuentes Type 1 de ReportLab."""
    raw = str(text if text is not None else "")
    raw = (
        raw.replace("\u2026", "...")
        .replace("\u00a0", " ")
        .replace("\u2212", "-")
        .replace("\u00d7", "x")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    raw = " ".join(raw.split())
    return raw.encode("cp1252", errors="ignore").decode("cp1252")


def _truncate_lines(
    text: str, font_name: str, font_size: float, max_width: float, max_lines: int
) -> list[str]:
    clean = _pdf_safe(text)
    if not clean or max_lines <= 0 or max_width <= 4:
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


def _short_domain(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = parsed.netloc or str(url or "").strip()
    return host.replace("www.", "")[:64]


def _prepare_artwork_image(image_path: str | None, max_px: int = 1400) -> tuple[bytes, int, int] | None:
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
            im.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=92, optimize=True)
            return out.getvalue(), im.width, im.height
    except Exception:
        return None


def _draw_logo_emblem(c: canvas.Canvas, cx: float, cy: float, size: float, darken: bool = True) -> None:
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logo_path = os.path.join(repo_root, "static", "logo-mark.png")
    if os.path.isfile(logo_path):
        try:
            with Image.open(logo_path) as raw:
                rgba = raw.convert("RGBA")
                if darken:
                    r, g, b, a = rgba.split()
                    r = r.point(lambda p: int(p * 0.85))
                    g = g.point(lambda p: int(p * 0.82))
                    b = b.point(lambda p: int(p * 0.78))
                    rgba = Image.merge("RGBA", (r, g, b, a))
                buf = io.BytesIO()
                rgba.save(buf, format="PNG")
                buf.seek(0)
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

    # Respaldo vectorial minimalista
    rad = size * 0.45
    c.saveState()
    c.setStrokeColor(colors.HexColor("#B08D52") if darken else colors.HexColor("#C9A66B"))
    c.setLineWidth(max(0.8, size * 0.04))
    c.circle(cx, cy, rad, stroke=1, fill=0)
    c.setFillColor(colors.HexColor("#B08D52") if darken else colors.HexColor("#C9A66B"))
    c.setFont("Times-Bold", max(6, size * 0.42))
    c.drawCentredString(cx, cy - size * 0.14, "GA")
    c.restoreState()


def build_qr_png(url: str, theme: str = "ivory", size_px: int = 900) -> bytes:
    """Genera un código QR en PNG de alta resolución listo para impresión o digital."""
    pal = _theme_palette(theme)
    qr = segno.make_qr(str(url or "https://galeriagalan.com.mx"), error="m")
    raw_buf = io.BytesIO()
    matrix_size = max(21, qr.symbol_size(border=2)[0])
    scale = max(4, min(32, int(round(max(300, min(1600, int(size_px))) / matrix_size))))
    qr.save(raw_buf, kind="png", scale=scale, border=2, dark=pal["qr_dark"], light="#FFFFFF")
    raw_buf.seek(0)
    target = max(300, min(1600, int(size_px)))
    with Image.open(raw_buf) as im:
        rgb = im.convert("RGB")
        if rgb.width != target:
            rgb = rgb.resize((target, target), Image.Resampling.NEAREST)
        out = io.BytesIO()
        rgb.save(out, format="PNG", optimize=True)
        return out.getvalue()


def _qr_reader_for_pdf(url: str, dark_hex: str) -> ImageReader:
    qr = segno.make_qr(str(url or "https://galeriagalan.com.mx"), error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=1, dark=dark_hex, light="#FFFFFF")
    buf.seek(0)
    return ImageReader(buf)


def _draw_crop_marks(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    gap: float = 4.0,
    length: float = 9.0,
    color=None,
) -> None:
    """Dibuja marcas de corte de imprenta fuera de los bordes de la pieza."""
    c.saveState()
    c.setStrokeColor(color or colors.HexColor("#7A7A7A"))
    c.setLineWidth(0.45)
    # Inferior izquierda
    c.line(x - gap - length, y, x - gap, y)
    c.line(x, y - gap - length, x, y - gap)
    # Inferior derecha
    c.line(x + w + gap, y, x + w + gap + length, y)
    c.line(x + w, y - gap - length, x + w, y - gap)
    # Superior izquierda
    c.line(x - gap - length, y + h, x - gap, y + h)
    c.line(x, y + h + gap, x, y + h + gap + length)
    # Superior derecha
    c.line(x + w + gap, y + h, x + w + gap + length, y + h)
    c.line(x + w, y + h + gap, x + w, y + h + gap + length)
    c.restoreState()


def _draw_double_frame(
    c: canvas.Canvas, x: float, y: float, w: float, h: float, pal: dict, pad: float, lw: float = 0.9
) -> None:
    c.saveState()
    if pal["bg"] != colors.HexColor("#FFFFFF"):
        c.setFillColor(pal["bg"])
        c.rect(x, y, w, h, stroke=0, fill=1)
    c.setStrokeColor(pal["gold"])
    c.setLineWidth(lw)
    c.rect(x + pad, y + pad, w - 2 * pad, h - 2 * pad, stroke=1, fill=0)
    inner = pad + max(2.2, lw * 2.6)
    c.setStrokeColor(pal["gold_soft"])
    c.setLineWidth(max(0.35, lw * 0.45))
    c.rect(x + inner, y + inner, w - 2 * inner, h - 2 * inner, stroke=1, fill=0)
    c.restoreState()


def _draw_qr_plate(
    c: canvas.Canvas,
    qr_reader: ImageReader,
    x: float,
    y: float,
    size: float,
    pal: dict,
    pad: float = 3.5,
) -> None:
    c.saveState()
    c.setFillColor(pal["qr_bg"])
    c.setStrokeColor(pal["gold"])
    c.setLineWidth(0.7)
    c.roundRect(x, y, size, size, max(2.5, size * 0.05), stroke=1, fill=1)
    inner = max(1.5, size - 2 * pad)
    c.drawImage(qr_reader, x + pad, y + pad, width=inner, height=inner, preserveAspectRatio=True)
    c.restoreState()


def _draw_business_card_front(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    pal: dict,
    gallery_name: str,
    tagline: str,
    website_label: str,
) -> None:
    pad = max(5.0, min(w, h) * 0.055)
    _draw_double_frame(c, x, y, w, h, pal, pad=pad, lw=0.95)
    cx = x + w / 2.0

    logo_size = min(w * 0.23, h * 0.34)
    logo_cy = y + h * 0.65
    _draw_logo_emblem(c, cx, logo_cy, logo_size, darken=pal["logo_darken"])

    # Nombre de la galería
    title_sz = max(9.0, min(19.0, min(w * 0.072, h * 0.125)))
    c.saveState()
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", title_sz)
    g_lines = _truncate_lines(gallery_name, "Times-Bold", title_sz, w - pad * 4.2, 1)
    name_y = logo_cy - logo_size * 0.52 - title_sz * 0.85
    c.drawCentredString(cx, name_y, g_lines[0] if g_lines else "Galería Galán")

    # Línea ornamental dorada
    rule_y = name_y - max(5.0, h * 0.055)
    rule_half = min(w * 0.18, 42.0)
    c.setStrokeColor(pal["gold"])
    c.setLineWidth(0.75)
    c.line(cx - rule_half, rule_y, cx + rule_half, rule_y)

    # Subtítulo / lema
    tag_sz = max(5.2, min(7.6, h * 0.05))
    c.setFillColor(pal["muted"])
    c.setFont("Helvetica", tag_sz)
    t_lines = _truncate_lines(tagline, "Helvetica", tag_sz, w - pad * 4.6, 2)
    cur_y = rule_y - tag_sz * 1.45
    for ln in t_lines:
        c.drawCentredString(cx, cur_y, ln)
        cur_y -= tag_sz * 1.28

    # Dominio al pie
    dom_sz = max(5.5, min(7.8, h * 0.052))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", dom_sz)
    c.drawCentredString(cx, y + pad + dom_sz * 1.45, _pdf_safe(website_label))
    c.restoreState()


def _draw_business_card_back(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    pal: dict,
    person_name: str,
    role_line: str,
    phone: str,
    email: str,
    location: str,
    website_label: str,
    social_handles: list[tuple[str, str]],
    qr_reader: ImageReader,
    qr_caption: str,
) -> None:
    pad = max(5.0, min(w, h) * 0.055)
    _draw_double_frame(c, x, y, w, h, pal, pad=pad, lw=0.85)
    inner_pad = pad + max(6.0, min(w, h) * 0.05)

    # Columna derecha: QR
    qr_size = min(h - inner_pad * 2.55, w * 0.34)
    qr_size = max(36.0, qr_size)
    qr_x = x + w - inner_pad - qr_size
    qr_y = y + (h - qr_size) / 2.0 + max(3.0, h * 0.03)
    _draw_qr_plate(c, qr_reader, qr_x, qr_y, qr_size, pal, pad=max(2.5, qr_size * 0.055))

    cap_sz = max(4.6, min(6.2, h * 0.042))
    c.saveState()
    c.setFillColor(pal["muted"])
    c.setFont("Helvetica", cap_sz)
    cap_lines = _truncate_lines(qr_caption or "Escanea la colección", "Helvetica", cap_sz, qr_size + 6.0, 2)
    cy = qr_y - cap_sz * 1.35
    for ln in cap_lines:
        c.drawCentredString(qr_x + qr_size / 2.0, cy, ln)
        cy -= cap_sz * 1.18

    # Columna izquierda: identidad y datos de contacto
    left_x = x + inner_pad
    left_w = max(50.0, qr_x - left_x - max(8.0, w * 0.04))

    name_sz = max(8.0, min(12.5, h * 0.088))
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", name_sz)
    name_y = y + h - inner_pad - name_sz * 0.72
    p_lines = _truncate_lines(person_name, "Times-Bold", name_sz, left_w, 2)
    for ln in p_lines:
        c.drawString(left_x, name_y, ln)
        name_y -= name_sz * 1.08

    role_sz = max(5.0, min(7.0, h * 0.046))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", role_sz)
    r_lines = _truncate_lines(role_line, "Helvetica-Bold", role_sz, left_w, 2)
    cur_y = name_y - 1.5
    for ln in r_lines:
        c.drawString(left_x, cur_y, ln)
        cur_y -= role_sz * 1.25

    rule_y = cur_y - 1.5
    c.setStrokeColor(pal["gold_soft"])
    c.setLineWidth(0.55)
    c.line(left_x, rule_y, left_x + min(left_w * 0.55, 58.0), rule_y)

    # Bloques de contacto
    info_items: list[tuple[str, str]] = []
    if phone.strip():
        info_items.append(("Tel:", phone.strip()))
    if email.strip():
        info_items.append(("Correo:", email.strip()))
    if location.strip():
        info_items.append(("Lugar:", location.strip()))
    if website_label.strip():
        info_items.append(("Web:", website_label.strip()))
    for label, handle in social_handles:
        if handle.strip():
            info_items.append((f"{label}:", handle.strip()))

    info_sz = max(4.8, min(6.6, h * 0.044))
    line_step = max(6.4, info_sz * 1.38)
    avail_h = max(12.0, (rule_y - 5.0) - (y + inner_pad * 0.72))
    max_rows = max(1, int(avail_h // line_step))
    if len(info_items) > max_rows:
        info_items = info_items[:max_rows]
    row_y = rule_y - max(7.0, info_sz * 1.45)

    for lbl, val in info_items:
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", info_sz)
        lbl_safe = _pdf_safe(lbl)
        c.drawString(left_x, row_y, lbl_safe)
        lbl_w = c.stringWidth(lbl_safe, "Helvetica-Bold", info_sz) + 3.0
        c.setFillColor(pal["ink"])
        c.setFont("Helvetica", info_sz)
        v_lines = _truncate_lines(val, "Helvetica", info_sz, max(20.0, left_w - lbl_w), 1)
        if v_lines:
            c.drawString(left_x + lbl_w, row_y, v_lines[0])
        row_y -= line_step
    c.restoreState()


def build_business_card_pdf(
    *,
    width_cm: float = 9.0,
    height_cm: float = 5.0,
    theme: str = "dark",
    layout: str = "sheet",
    gallery_name: str = "Galería Galán",
    person_name: str = "Humberto Batista Galán",
    role_line: str = "Fundador y Director · Pintor Original",
    tagline: str = "Cuadros Originales · Óleo, Acrílico y Técnica Mixta",
    phone: str = "",
    email: str = "",
    location: str = "",
    website_label: str = "galeriagalan.com.mx",
    social_handles: list[tuple[str, str]] | None = None,
    qr_url: str = "https://galeriagalan.com.mx",
    qr_caption: str = "Escanea la colección",
) -> bytes:
    """Genera PDF de tarjetas de presentación (planilla Carta doble cara o tarjeta individual)."""
    pal = _theme_palette(theme)
    card_w = float(width_cm) * CM
    card_h = float(height_cm) * CM
    qr_reader = _qr_reader_for_pdf(qr_url, pal["qr_dark"])
    handles = social_handles or []

    buf = io.BytesIO()
    if layout == "single":
        c = canvas.Canvas(buf, pagesize=(card_w, card_h))
        c.setTitle(_pdf_safe(f"Tarjeta de Presentacion - {gallery_name}"))
        _draw_business_card_front(c, 0, 0, card_w, card_h, pal, gallery_name, tagline, website_label)
        c.showPage()
        _draw_business_card_back(
            c, 0, 0, card_w, card_h, pal,
            person_name, role_line, phone, email, location, website_label, handles, qr_reader, qr_caption
        )
        c.showPage()
        c.save()
        return buf.getvalue()

    # Planilla Carta doble cara con marcas de corte y reversos espejados horizontalmente
    c = canvas.Canvas(buf, pagesize=(LETTER_W, LETTER_H))
    c.setTitle(_pdf_safe(f"Planilla Tarjetas - {gallery_name} ({width_cm:g}x{height_cm:g}cm)"))
    margin = 1.2 * CM
    gap = 0.45 * CM
    cols = max(1, int((LETTER_W - 2 * margin + gap) // (card_w + gap)))
    rows = max(1, int((LETTER_H - 2 * margin + gap - 18) // (card_h + gap)))
    grid_w = cols * card_w + (cols - 1) * gap
    grid_h = rows * card_h + (rows - 1) * gap
    start_x = (LETTER_W - grid_w) / 2.0
    start_y = (LETTER_H - grid_h) / 2.0 - 6.0

    # Página 1: Frentes
    c.setFillColor(colors.HexColor("#555555"))
    c.setFont("Helvetica", 7.2)
    c.drawCentredString(
        LETTER_W / 2.0,
        LETTER_H - 20,
        _pdf_safe(
            f"FRENTE - {width_cm:g} x {height_cm:g} cm ({cols * rows} tarjetas) - "
            f"Imprimir a tamano real (100%) en papel grueso, voltear por el borde largo para el reverso."
        ),
    )
    positions = []
    for r_idx in range(rows):
        for c_idx in range(cols):
            cx = start_x + c_idx * (card_w + gap)
            cy = start_y + r_idx * (card_h + gap)
            positions.append((cx, cy))
            _draw_business_card_front(c, cx, cy, card_w, card_h, pal, gallery_name, tagline, website_label)
            _draw_crop_marks(c, cx, cy, card_w, card_h, color=pal["crop"])
    c.showPage()

    # Página 2: Reversos (x espejada para registro exacto en impresión dúplex borde largo)
    c.setFillColor(colors.HexColor("#555555"))
    c.setFont("Helvetica", 7.2)
    c.drawCentredString(
        LETTER_W / 2.0,
        LETTER_H - 20,
        _pdf_safe(
            f"REVERSO (alineado para doble cara borde largo) - {gallery_name} - "
            f"Imprimir al 100% sin ajustar a pagina."
        ),
    )
    for cx, cy in positions:
        mx = LETTER_W - cx - card_w
        _draw_business_card_back(
            c, mx, cy, card_w, card_h, pal,
            person_name, role_line, phone, email, location, website_label, handles, qr_reader, qr_caption
        )
        _draw_crop_marks(c, mx, cy, card_w, card_h, color=pal["crop"])
    c.showPage()
    c.save()
    return buf.getvalue()


def _draw_stand_gallery_content(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    pal: dict,
    gallery_name: str,
    eyebrow: str,
    headline: str,
    message: str,
    qr_reader: ImageReader,
    qr_caption: str,
    website_label: str,
    contact_line: str,
    social_line: str,
) -> None:
    is_landscape = w > h * 1.08
    unit = min(w, h)
    pad = max(10.0, unit * 0.055)
    _draw_double_frame(c, x, y, w, h, pal, pad=pad, lw=max(0.85, unit * 0.0045))
    inner_x = x + pad * 2.2
    inner_w = w - pad * 4.4
    cx = x + w / 2.0

    c.saveState()
    if is_landscape:
        # Diseño horizontal: texto editorial a la izquierda, placa QR a la derecha
        qr_size = min(h * 0.56, w * 0.36)
        qr_x = x + w - pad * 2.3 - qr_size
        qr_y = y + (h - qr_size) / 2.0 + h * 0.04
        _draw_qr_plate(c, qr_reader, qr_x, qr_y, qr_size, pal, pad=max(4.0, qr_size * 0.05))

        cap_sz = max(6.0, min(9.5, unit * 0.029))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", cap_sz)
        cap_lines = _truncate_lines(qr_caption, "Helvetica-Bold", cap_sz, qr_size + 10.0, 2)
        cy = qr_y - cap_sz * 1.5
        for ln in cap_lines:
            c.drawCentredString(qr_x + qr_size / 2.0, cy, ln)
            cy -= cap_sz * 1.25

        left_w = max(80.0, qr_x - inner_x - pad * 1.4)
        logo_sz = min(unit * 0.16, 48.0)
        top_y = y + h - pad * 2.1
        _draw_logo_emblem(c, inner_x + logo_sz / 2.0, top_y - logo_sz / 2.0, logo_sz, darken=pal["logo_darken"])
        g_sz = max(9.5, min(16.0, unit * 0.052))
        c.setFillColor(pal["ink"])
        c.setFont("Times-Bold", g_sz)
        c.drawString(inner_x + logo_sz + 8, top_y - logo_sz * 0.45, _pdf_safe(gallery_name))
        eye_sz = max(5.5, min(7.5, unit * 0.022))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", eye_sz)
        c.drawString(
            inner_x + logo_sz + 8,
            top_y - logo_sz * 0.45 - eye_sz * 1.4,
            _pdf_safe(eyebrow.upper()),
        )

        head_sz = max(13.0, min(28.0, unit * 0.088))
        c.setFillColor(pal["ink"])
        c.setFont("Times-Bold", head_sz)
        h_lines = _truncate_lines(headline, "Times-Bold", head_sz, left_w, 3)
        cur_y = top_y - logo_sz - max(14.0, h * 0.07)
        for ln in h_lines:
            c.drawString(inner_x, cur_y, ln)
            cur_y -= head_sz * 1.12

        c.setStrokeColor(pal["gold"])
        c.setLineWidth(0.9)
        c.line(inner_x, cur_y + 2, inner_x + min(left_w * 0.45, 70), cur_y + 2)

        msg_sz = max(7.0, min(11.0, unit * 0.034))
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", msg_sz)
        m_lines = _truncate_lines(message, "Helvetica", msg_sz, left_w, 4)
        cur_y -= max(10.0, msg_sz * 1.4)
        for ln in m_lines:
            c.drawString(inner_x, cur_y, ln)
            cur_y -= msg_sz * 1.38

        foot_y = y + pad * 2.1
        dom_sz = max(7.0, min(11.0, unit * 0.033))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", dom_sz)
        c.drawString(inner_x, foot_y + dom_sz * 1.35, _pdf_safe(website_label))
        c_sz = max(5.8, min(8.2, unit * 0.025))
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", c_sz)
        foot_info = " · ".join(p for p in (contact_line, social_line) if p)
        if foot_info:
            fi_lines = _truncate_lines(foot_info, "Helvetica", c_sz, left_w, 2)
            fy = foot_y
            for ln in fi_lines[:1]:
                c.drawString(inner_x, fy, ln)
        c.restoreState()
        return

    # Diseño vertical/cuadrado centrado para exhibidor de acrílico (escala según proporción real)
    v_scale = max(0.62, min(1.0, h / max(1.0, w * 1.42)))
    top_y = y + h - pad * (1.55 if v_scale < 0.85 else 2.0)
    logo_sz = min(w * 0.20, h * 0.125) * (0.86 if v_scale < 0.85 else 1.0)
    _draw_logo_emblem(c, cx, top_y - logo_sz / 2.0, logo_sz, darken=pal["logo_darken"])

    g_sz = max(8.5, min(20.0, unit * 0.060 * v_scale))
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", g_sz)
    g_y = top_y - logo_sz - g_sz * 0.90
    c.drawCentredString(cx, g_y, _truncate_lines(gallery_name, "Times-Bold", g_sz, inner_w, 1)[0])

    eye_sz = max(4.8, min(8.2, unit * 0.023 * v_scale))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", eye_sz)
    eye_y = g_y - eye_sz * 1.55
    c.drawCentredString(cx, eye_y, _truncate_lines(eyebrow.upper(), "Helvetica-Bold", eye_sz, inner_w, 1)[0])

    rule_y = eye_y - max(4.0, h * 0.014)
    c.setStrokeColor(pal["gold"])
    c.setLineWidth(0.85)
    c.line(cx - min(w * 0.16, 48), rule_y, cx + min(w * 0.16, 48), rule_y)

    head_sz = max(10.0, min(25.0, unit * 0.072 * v_scale))
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", head_sz)
    h_lines = _truncate_lines(headline, "Times-Bold", head_sz, inner_w, 2 if v_scale >= 0.78 else 1)
    cur_y = rule_y - head_sz * 1.18
    for ln in h_lines:
        c.drawCentredString(cx, cur_y, ln)
        cur_y -= head_sz * 1.10

    # Pie fijo para calcular presupuesto vertical exacto antes del mensaje y el QR
    foot_bottom = y + pad * (1.45 if v_scale < 0.85 else 1.85)
    extra_parts = [p for p in (contact_line, social_line) if p]
    max_extra = 2 if v_scale >= 0.85 else 1
    shown_parts = extra_parts[:max_extra]
    c_sz = max(4.6, min(8.0, unit * 0.023 * v_scale))
    dom_sz = max(5.8, min(11.0, unit * 0.032 * v_scale))
    foot_top = foot_bottom + dom_sz * 1.15 + (c_sz * 1.38 * len(shown_parts))

    cap_sz = max(5.0, min(9.2, unit * 0.026 * v_scale))
    cap_lines = _truncate_lines(qr_caption, "Helvetica-Bold", cap_sz, inner_w, 1 if v_scale < 0.88 else 2)
    cap_block_h = cap_sz * 1.25 * len(cap_lines) + cap_sz * 0.65
    qr_space_bottom = foot_top + cap_block_h + max(4.0, h * 0.014)

    # Ajustar dinámicamente líneas del mensaje para que siempre quede espacio limpio para el QR
    msg_sz = max(5.4, min(10.5, unit * 0.030 * v_scale))
    min_qr_needed = max(42.0, min(inner_w * 0.42, h * 0.28))
    raw_msg_lines = _truncate_lines(message, "Helvetica", msg_sz, inner_w, 3) if message else []
    msg_lines: list[str] = []
    for k in range(len(raw_msg_lines), -1, -1):
        test_top = cur_y - (max(2.0, msg_sz * 0.35) + k * msg_sz * 1.28) - max(4.0, h * 0.012)
        if (test_top - qr_space_bottom) >= min_qr_needed:
            msg_lines = raw_msg_lines[:k]
            break

    c.setFillColor(pal["muted"])
    c.setFont("Helvetica", msg_sz)
    if msg_lines:
        cur_y -= max(2.0, msg_sz * 0.35)
        for ln in msg_lines:
            c.drawCentredString(cx, cur_y, ln)
            cur_y -= msg_sz * 1.28

    qr_space_top = cur_y - max(4.0, h * 0.014)
    avail_qr = max(24.0, qr_space_top - qr_space_bottom)
    qr_size = min(inner_w * 0.66, avail_qr, h * 0.42)
    qr_x = cx - qr_size / 2.0
    qr_y = qr_space_bottom + (avail_qr - qr_size) / 2.0
    _draw_qr_plate(c, qr_reader, qr_x, qr_y, qr_size, pal, pad=max(2.6, qr_size * 0.048))

    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", cap_sz)
    cap_y = qr_y - cap_sz * 1.25
    for ln in cap_lines:
        c.drawCentredString(cx, cap_y, ln)
        cap_y -= cap_sz * 1.18

    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", dom_sz)
    dom_y = foot_bottom + (c_sz * 1.38 * len(shown_parts))
    c.drawCentredString(cx, dom_y, _pdf_safe(website_label))

    c.setFillColor(pal["muted"])
    c.setFont("Helvetica", c_sz)
    ey = foot_bottom + (c_sz * 1.32 if len(shown_parts) >= 2 else 0)
    for part in shown_parts:
        ln = _truncate_lines(part, "Helvetica", c_sz, inner_w, 1)
        if ln:
            c.drawCentredString(cx, ey, ln[0])
        ey -= c_sz * 1.32
    c.restoreState()


def _draw_stand_artwork_content(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    pal: dict,
    gallery_name: str,
    artwork: dict,
    qr_reader: ImageReader,
    qr_caption: str,
    website_label: str,
) -> None:
    is_landscape = w > h * 1.08
    unit = min(w, h)
    pad = max(9.0, unit * 0.05)
    _draw_double_frame(c, x, y, w, h, pal, pad=pad, lw=max(0.85, unit * 0.0045))
    inner_x = x + pad * 2.1
    inner_w = w - pad * 4.2
    cx = x + w / 2.0

    img_data = _prepare_artwork_image(artwork.get("image_path"), max_px=1400)
    title = str(artwork.get("title") or "Obra original")
    artist = str(artwork.get("artist") or "")
    meta_parts = [
        p for p in (
            str(artwork.get("technique") or "").strip(),
            str(artwork.get("dimensions") or "").strip(),
            str(artwork.get("creation_year") or "").strip(),
        )
        if p
    ]
    meta_line = " · ".join(meta_parts)
    price_text = str(artwork.get("price_text") or "").strip()

    c.saveState()
    if is_landscape:
        # Izquierda: foto de la obra enmarcada. Derecha: ficha técnica + QR
        art_box_w = inner_w * 0.48
        art_box_h = h - pad * 4.4
        art_box_x = inner_x
        art_box_y = y + pad * 2.2
        c.setFillColor(pal["placeholder"])
        c.setStrokeColor(pal["border"])
        c.setLineWidth(0.75)
        c.rect(art_box_x, art_box_y, art_box_w, art_box_h, stroke=1, fill=1)
        if img_data:
            raw_b, iw, ih = img_data
            scale = min((art_box_w - 8) / max(1, iw), (art_box_h - 8) / max(1, ih))
            dw, dh = iw * scale, ih * scale
            c.drawImage(
                ImageReader(io.BytesIO(raw_b)),
                art_box_x + (art_box_w - dw) / 2.0,
                art_box_y + (art_box_h - dh) / 2.0,
                width=dw,
                height=dh,
                preserveAspectRatio=True,
            )

        rx = art_box_x + art_box_w + pad * 1.4
        rw = max(70.0, (x + w - pad * 2.1) - rx)
        top_y = y + h - pad * 2.2
        logo_sz = min(unit * 0.13, 36.0)
        _draw_logo_emblem(c, rx + logo_sz / 2.0, top_y - logo_sz / 2.0, logo_sz, darken=pal["logo_darken"])
        g_sz = max(7.5, min(12.0, unit * 0.038))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", g_sz * 0.72)
        c.drawString(rx + logo_sz + 6, top_y - logo_sz * 0.52, _pdf_safe(gallery_name.upper()))

        t_sz = max(11.0, min(20.0, unit * 0.064))
        c.setFillColor(pal["ink"])
        c.setFont("Times-Bold", t_sz)
        cur_y = top_y - logo_sz - t_sz * 0.95
        for ln in _truncate_lines(title, "Times-Bold", t_sz, rw, 2):
            c.drawString(rx, cur_y, ln)
            cur_y -= t_sz * 1.12

        a_sz = max(7.0, min(10.5, unit * 0.033))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", a_sz)
        if artist:
            c.drawString(rx, cur_y, _truncate_lines(artist, "Helvetica-Bold", a_sz, rw, 1)[0])
            cur_y -= a_sz * 1.45

        m_sz = max(6.2, min(9.2, unit * 0.028))
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", m_sz)
        for ln in _truncate_lines(meta_line, "Helvetica", m_sz, rw, 2):
            c.drawString(rx, cur_y, ln)
            cur_y -= m_sz * 1.32

        if price_text:
            p_sz = max(10.5, min(16.0, unit * 0.052))
            c.setFillColor(pal["ink"])
            c.setFont("Helvetica-Bold", p_sz)
            cur_y -= 4
            c.drawString(rx, cur_y, _pdf_safe(price_text))
            cur_y -= p_sz * 1.1

        qr_size = min(rw * 0.58, max(44.0, cur_y - (y + pad * 2.2) - 18.0), h * 0.36)
        qr_y = y + pad * 2.2 + 12.0
        _draw_qr_plate(c, qr_reader, rx, qr_y, qr_size, pal, pad=max(3.0, qr_size * 0.05))
        cap_sz = max(5.6, min(7.8, unit * 0.024))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", cap_sz)
        cap_x = rx + qr_size + 7
        cap_w = max(30.0, rw - qr_size - 7)
        cy = qr_y + qr_size * 0.62
        for ln in _truncate_lines(qr_caption, "Helvetica-Bold", cap_sz, cap_w, 3):
            c.drawString(cap_x, cy, ln)
            cy -= cap_sz * 1.25
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", max(5.2, cap_sz * 0.9))
        c.drawString(cap_x, cy - 2, _truncate_lines(website_label, "Helvetica", max(5.2, cap_sz * 0.9), cap_w, 1)[0])
        c.restoreState()
        return

    # Vertical/cuadrado: cabecera + foto + ficha técnica + franja inferior con QR
    v_scale = max(0.62, min(1.0, h / max(1.0, w * 1.42)))
    top_y = y + h - pad * (1.45 if v_scale < 0.85 else 1.85)
    logo_sz = min(w * 0.14, h * 0.08, 36.0) * (0.85 if v_scale < 0.85 else 1.0)
    _draw_logo_emblem(c, cx, top_y - logo_sz / 2.0, logo_sz, darken=pal["logo_darken"])
    g_sz = max(5.2, min(9.0, unit * 0.026 * v_scale))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", g_sz)
    g_y = top_y - logo_sz - g_sz * 1.08
    c.drawCentredString(cx, g_y, _pdf_safe(gallery_name.upper()))

    # Franja inferior fija con QR
    qr_size = min(w * 0.28, h * 0.19, 98.0) * (0.9 if v_scale < 0.85 else 1.0)
    strip_y = y + pad * (1.45 if v_scale < 0.85 else 1.85)
    _draw_qr_plate(c, qr_reader, inner_x, strip_y, qr_size, pal, pad=max(2.4, qr_size * 0.05))
    cap_x = inner_x + qr_size + 9.0
    cap_w = max(44.0, inner_w - qr_size - 9.0)
    cap_sz = max(5.4, min(9.8, unit * 0.029 * v_scale))
    c.setFillColor(pal["ink"])
    c.setFont("Helvetica-Bold", cap_sz)
    cy = strip_y + qr_size * 0.68
    for ln in _truncate_lines(qr_caption, "Helvetica-Bold", cap_sz, cap_w, 2 if v_scale >= 0.8 else 1):
        c.drawString(cap_x, cy, ln)
        cy -= cap_sz * 1.22
    sub_sz = max(4.8, min(8.0, unit * 0.024 * v_scale))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", sub_sz)
    c.drawString(cap_x, strip_y + qr_size * 0.20, _truncate_lines(website_label, "Helvetica-Bold", sub_sz, cap_w, 1)[0])

    # Línea separadora arriba del QR
    sep_y = strip_y + qr_size + max(5.0, h * 0.018)
    c.setStrokeColor(pal["border"])
    c.setLineWidth(0.7)
    c.line(inner_x, sep_y, inner_x + inner_w, sep_y)

    # Ficha técnica arriba del separador
    t_sz = max(8.5, min(18.5, unit * 0.054 * v_scale))
    a_sz = max(5.4, min(9.8, unit * 0.028 * v_scale))
    m_sz = max(4.8, min(8.4, unit * 0.024 * v_scale))
    p_sz = max(7.6, min(14.5, unit * 0.044 * v_scale))

    text_y = sep_y + max(6.0, h * 0.016)
    if price_text:
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", p_sz)
        c.drawCentredString(cx, text_y, _pdf_safe(price_text))
        text_y += p_sz * 1.18
    if meta_line:
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", m_sz)
        ml = _truncate_lines(meta_line, "Helvetica", m_sz, inner_w, 1)
        if ml:
            c.drawCentredString(cx, text_y, ml[0])
            text_y += m_sz * 1.32
    if artist and v_scale >= 0.78:
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica-Oblique", a_sz)
        c.drawCentredString(cx, text_y, _truncate_lines(artist, "Helvetica-Oblique", a_sz, inner_w, 1)[0])
        text_y += a_sz * 1.35
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", t_sz)
    for ln in reversed(_truncate_lines(title, "Times-Bold", t_sz, inner_w, 2 if v_scale >= 0.85 else 1)):
        c.drawCentredString(cx, text_y, ln)
        text_y += t_sz * 1.10

    # Espacio restante para fotografía de la obra (nunca solapa texto)
    art_top = g_y - max(5.0, h * 0.018)
    art_bottom = text_y + max(3.0, h * 0.012)
    art_box_h = max(24.0, art_top - art_bottom)
    art_box_w = inner_w
    c.setFillColor(pal["placeholder"])
    c.setStrokeColor(pal["border"])
    c.setLineWidth(0.75)
    c.rect(inner_x, art_bottom, art_box_w, art_box_h, stroke=1, fill=1)
    if img_data:
        raw_b, iw, ih = img_data
        scale = min((art_box_w - 8) / max(1, iw), (art_box_h - 8) / max(1, ih))
        dw, dh = iw * scale, ih * scale
        c.drawImage(
            ImageReader(io.BytesIO(raw_b)),
            inner_x + (art_box_w - dw) / 2.0,
            art_bottom + (art_box_h - dh) / 2.0,
            width=dw,
            height=dh,
            preserveAspectRatio=True,
        )
    c.restoreState()


def build_display_stand_pdf(
    *,
    width_cm: float = 10.0,
    height_cm: float = 15.0,
    orientation: str = "portrait",
    mode: str = "gallery",
    theme: str = "dark",
    paper_mode: str = "letter_crop",
    gallery_name: str = "Galería Galán",
    eyebrow: str = "EXPOSICIÓN Y TIENDA EN LÍNEA",
    headline: str = "Explora la colección completa",
    message: str = "Escanea el código QR para ver obras disponibles, tamaños a escala en tu sala, precios y envíos asegurados a todo México.",
    qr_url: str = "https://galeriagalan.com.mx",
    qr_caption: str = "Escanea con tu cámara",
    website_label: str = "galeriagalan.com.mx",
    contact_line: str = "",
    social_line: str = "",
    artwork: dict | None = None,
) -> bytes:
    """Genera PDF de exhibidor/pancartita para portamenú de acrílico (a medida o en Carta con marcas de corte)."""
    pal = _theme_palette(theme)
    w_cm = float(width_cm)
    h_cm = float(height_cm)
    if orientation == "landscape" and w_cm < h_cm:
        w_cm, h_cm = h_cm, w_cm
    elif orientation == "portrait" and w_cm > h_cm:
        w_cm, h_cm = h_cm, w_cm

    card_w = w_cm * CM
    card_h = h_cm * CM
    qr_reader = _qr_reader_for_pdf(qr_url, pal["qr_dark"])

    # Verificar si cabe en hoja US Letter (con orientación óptima) cuando paper_mode == "letter_crop"
    fits_portrait = card_w <= (LETTER_W - 1.2 * CM) and card_h <= (LETTER_H - 1.6 * CM)
    fits_landscape = card_w <= (LETTER_H - 1.2 * CM) and card_h <= (LETTER_W - 1.6 * CM)

    buf = io.BytesIO()
    if paper_mode == "letter_crop" and (fits_portrait or fits_landscape):
        page_size = (LETTER_W, LETTER_H) if fits_portrait else (LETTER_H, LETTER_W)
        pw, ph = page_size
        c = canvas.Canvas(buf, pagesize=page_size)
        c.setTitle(_pdf_safe(f"Exhibidor Acrilico - {gallery_name} ({w_cm:g}x{h_cm:g}cm)"))
        ox = (pw - card_w) / 2.0
        oy = (ph - card_h) / 2.0 - 5.0
        c.setFillColor(colors.HexColor("#555555"))
        c.setFont("Helvetica", 7.4)
        c.drawCentredString(
            pw / 2.0,
            ph - 20,
            _pdf_safe(
                f"EXHIBIDOR {w_cm:g} x {h_cm:g} cm - Imprimir a tamano real (100%) y recortar sobre las guias."
            ),
        )
        if mode == "artwork" and artwork:
            _draw_stand_artwork_content(
                c, ox, oy, card_w, card_h, pal, gallery_name, artwork, qr_reader, qr_caption, website_label
            )
        else:
            _draw_stand_gallery_content(
                c, ox, oy, card_w, card_h, pal, gallery_name, eyebrow, headline, message,
                qr_reader, qr_caption, website_label, contact_line, social_line,
            )
        _draw_crop_marks(c, ox, oy, card_w, card_h, gap=5.0, length=12.0, color=pal["crop"])
        c.showPage()
        c.save()
        return buf.getvalue()

    c = canvas.Canvas(buf, pagesize=(card_w, card_h))
    c.setTitle(_pdf_safe(f"Exhibidor Acrilico - {gallery_name} ({w_cm:g}x{h_cm:g}cm)"))
    if mode == "artwork" and artwork:
        _draw_stand_artwork_content(
            c, 0, 0, card_w, card_h, pal, gallery_name, artwork, qr_reader, qr_caption, website_label
        )
    else:
        _draw_stand_gallery_content(
            c, 0, 0, card_w, card_h, pal, gallery_name, eyebrow, headline, message,
            qr_reader, qr_caption, website_label, contact_line, social_line,
        )
    c.showPage()
    c.save()
    return buf.getvalue()


def _draw_qr_cedule_card(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    pal: dict,
    gallery_name: str,
    item: dict,
    show_price: bool,
    show_thumb: bool,
    show_cta: bool,
) -> None:
    unit = min(w, h)
    pad = max(5.0, unit * 0.055)
    _draw_double_frame(c, x, y, w, h, pal, pad=pad, lw=0.75)

    url = str(item.get("public_url") or "https://galeriagalan.com.mx")
    qr_reader = _qr_reader_for_pdf(url, pal["qr_dark"])
    domain = _short_domain(url)
    title = str(item.get("title") or "Obra")
    artist = str(item.get("artist") or "")
    meta = " · ".join(
        p for p in (
            str(item.get("technique") or "").strip(),
            str(item.get("dimensions") or "").strip(),
            str(item.get("creation_year") or "").strip(),
        )
        if p
    )
    price_text = str(item.get("price_text") or "").strip() if show_price else ""
    img_data = _prepare_artwork_image(item.get("image_path"), max_px=420) if show_thumb else None

    c.saveState()
    inner_pad = pad + max(5.0, unit * 0.045)

    # Formato cuadrado compacto (ej. 6x6 cm)
    if w < h * 1.18:
        cx = x + w / 2.0
        top_y = y + h - inner_pad
        g_sz = max(4.8, min(7.2, w * 0.046))
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", g_sz)
        c.drawCentredString(cx, top_y - g_sz * 0.7, _pdf_safe(gallery_name.upper()))

        t_sz = max(6.8, min(11.0, w * 0.068))
        c.setFillColor(pal["ink"])
        c.setFont("Times-Bold", t_sz)
        ty = top_y - g_sz * 1.8 - t_sz * 0.5
        t_lines = _truncate_lines(title, "Times-Bold", t_sz, w - inner_pad * 2, 2)
        for ln in t_lines:
            c.drawCentredString(cx, ty, ln)
            ty -= t_sz * 1.1

        foot_y = y + inner_pad * 0.9
        cta_sz = max(4.6, min(6.8, w * 0.042))
        extra_h = cta_sz * 2.5 if show_cta else cta_sz * 1.4
        if price_text:
            extra_h += cta_sz * 1.6
        avail_qr = max(34.0, (ty + 2) - (foot_y + extra_h))
        qr_size = min(w - inner_pad * 2.6, avail_qr)
        qr_y = foot_y + extra_h + (avail_qr - qr_size) / 2.0
        _draw_qr_plate(c, qr_reader, cx - qr_size / 2.0, qr_y, qr_size, pal, pad=max(2.0, qr_size * 0.045))

        cy = foot_y + (cta_sz * 1.3 if show_cta else 0)
        if price_text:
            c.setFillColor(pal["ink"])
            c.setFont("Helvetica-Bold", cta_sz * 1.15)
            c.drawCentredString(cx, cy + cta_sz * 1.25, _pdf_safe(price_text))
        if show_cta:
            c.setFillColor(pal["muted"])
            c.setFont("Helvetica", cta_sz)
            c.drawCentredString(cx, cy, "Escanea para ver la obra")
        c.setFillColor(pal["gold"])
        c.setFont("Helvetica-Bold", max(4.4, cta_sz * 0.9))
        c.drawCentredString(cx, foot_y, _pdf_safe(domain))
        c.restoreState()
        return

    # Formato cédula horizontal de museo (ej. 10x7 cm, 8x5 cm)
    qr_size = min(h - inner_pad * 2.35, w * 0.38)
    qr_size = max(36.0, qr_size)
    qr_x = x + w - inner_pad - qr_size
    qr_y = y + (h - qr_size) / 2.0 + (4.0 if show_cta else 0.0)
    _draw_qr_plate(c, qr_reader, qr_x, qr_y, qr_size, pal, pad=max(2.2, qr_size * 0.045))
    if show_cta:
        cap_sz = max(4.4, min(6.0, h * 0.036))
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", cap_sz)
        c.drawCentredString(qr_x + qr_size / 2.0, qr_y - cap_sz * 1.35, "Escanea con tu cámara")

    left_x = x + inner_pad
    left_w = max(48.0, qr_x - left_x - max(8.0, w * 0.035))
    top_y = y + h - inner_pad

    g_sz = max(4.8, min(6.8, h * 0.042))
    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", g_sz)
    c.drawString(left_x, top_y - g_sz * 0.65, _pdf_safe(gallery_name.upper()))

    t_sz = max(7.5, min(13.0, h * 0.08))
    c.setFillColor(pal["ink"])
    c.setFont("Times-Bold", t_sz)
    cur_y = top_y - g_sz * 1.85 - t_sz * 0.45
    for ln in _truncate_lines(title, "Times-Bold", t_sz, left_w, 2):
        c.drawString(left_x, cur_y, ln)
        cur_y -= t_sz * 1.1

    a_sz = max(5.2, min(7.8, h * 0.048))
    if artist:
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica-Oblique", a_sz)
        c.drawString(left_x, cur_y, _truncate_lines(artist, "Helvetica-Oblique", a_sz, left_w, 1)[0])
        cur_y -= a_sz * 1.35

    m_sz = max(4.8, min(6.8, h * 0.042))
    if meta:
        c.setFillColor(pal["muted"])
        c.setFont("Helvetica", m_sz)
        for ln in _truncate_lines(meta, "Helvetica", m_sz, left_w, 2):
            c.drawString(left_x, cur_y, ln)
            cur_y -= m_sz * 1.28

    dom_sz = max(4.6, min(6.2, h * 0.038))
    foot_y = y + inner_pad * 0.9
    if img_data and (cur_y - foot_y) > 28.0:
        raw_b, iw, ih = img_data
        th_h = min(cur_y - foot_y - 12.0, h * 0.28)
        th_w = min(left_w * 0.42, th_h * (iw / max(1, ih)))
        th_h = th_w * (ih / max(1, iw))
        if th_h > 14.0 and th_w > 14.0:
            c.drawImage(
                ImageReader(io.BytesIO(raw_b)),
                left_x,
                foot_y + dom_sz * 1.6,
                width=th_w,
                height=th_h,
                preserveAspectRatio=True,
            )
            if price_text:
                p_sz = max(6.8, min(10.5, h * 0.064))
                c.setFillColor(pal["ink"])
                c.setFont("Helvetica-Bold", p_sz)
                c.drawString(left_x + th_w + 7, foot_y + dom_sz * 1.6 + th_h * 0.35, _pdf_safe(price_text))
    elif price_text:
        p_sz = max(6.8, min(10.5, h * 0.064))
        c.setFillColor(pal["ink"])
        c.setFont("Helvetica-Bold", p_sz)
        c.drawString(left_x, foot_y + dom_sz * 1.7, _pdf_safe(price_text))

    c.setFillColor(pal["gold"])
    c.setFont("Helvetica-Bold", dom_sz)
    c.drawString(left_x, foot_y, _pdf_safe(domain))
    c.restoreState()


def build_artwork_qr_sheet_pdf(
    *,
    items: list[dict],
    width_cm: float = 10.0,
    height_cm: float = 7.0,
    theme: str = "ivory",
    show_price: bool = True,
    show_thumb: bool = True,
    show_cta: bool = True,
    gallery_name: str = "Galería Galán",
) -> bytes:
    """Genera planillas US Letter con cédulas museográficas QR listas para recortar."""
    pal = _theme_palette(theme)
    card_w = float(width_cm) * CM
    card_h = float(height_cm) * CM
    margin = 1.0 * CM
    gap = 0.4 * CM
    cols = max(1, int((LETTER_W - 2 * margin + gap) // (card_w + gap)))
    rows = max(1, int((LETTER_H - 2 * margin + gap - 18) // (card_h + gap)))
    per_page = cols * rows
    grid_w = cols * card_w + (cols - 1) * gap
    grid_h = rows * card_h + (rows - 1) * gap
    start_x = (LETTER_W - grid_w) / 2.0
    start_y = (LETTER_H - grid_h) / 2.0 - 6.0

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(LETTER_W, LETTER_H))
    c.setTitle(_pdf_safe(f"Cedulas QR Exposiciones - {gallery_name}"))

    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    for page_idx in range(total_pages):
        chunk = items[page_idx * per_page : (page_idx + 1) * per_page]
        c.setFillColor(colors.HexColor("#555555"))
        c.setFont("Helvetica", 7.2)
        c.drawCentredString(
            LETTER_W / 2.0,
            LETTER_H - 20,
            _pdf_safe(
                f"CEDULAS QR EXPOSICION - {width_cm:g} x {height_cm:g} cm - "
                f"Pagina {page_idx + 1} de {total_pages} - Imprimir al 100% y recortar en las guias."
            ),
        )
        for idx, item in enumerate(chunk):
            r_idx = rows - 1 - (idx // cols)
            c_idx = idx % cols
            cx = start_x + c_idx * (card_w + gap)
            cy = start_y + r_idx * (card_h + gap)
            _draw_qr_cedule_card(
                c, cx, cy, card_w, card_h, pal, gallery_name, item,
                show_price=show_price, show_thumb=show_thumb, show_cta=show_cta,
            )
            _draw_crop_marks(c, cx, cy, card_w, card_h, color=pal["crop"])
        c.showPage()
    c.save()
    return buf.getvalue()
