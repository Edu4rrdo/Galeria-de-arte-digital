"""Detección automática de bordes/pared y recorte con corrección de perspectiva para obras."""

import json
import math

import cv2
import numpy as np
from PIL import Image, ImageOps

FULL_QUAD = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
_DETECT_MAX_SIDE = 800
_MIN_QUAD_AREA = 0.20
_MAX_QUAD_AREA = 0.985


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Ordena 4 puntos como [TL, TR, BR, BL]."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(4)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(diff)]
    bl = pts[np.argmax(diff)]
    return np.array([tl, tr, br, bl], dtype=np.float32)


def _polygon_area(pts: np.ndarray) -> float:
    x = pts[:, 0]
    y = pts[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))))


def _is_convex_quad(pts: np.ndarray) -> bool:
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    signs = []
    for i in range(4):
        p0 = pts[i]
        p1 = pts[(i + 1) % 4]
        p2 = pts[(i + 2) % 4]
        cross = float((p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0]))
        if abs(cross) < 1e-6:
            return False
        signs.append(cross > 0)
    return all(signs) or not any(signs)


def _quad_angles_ok(pts: np.ndarray, min_deg: float = 62.0, max_deg: float = 118.0) -> bool:
    for i in range(4):
        prev_p = pts[(i - 1) % 4]
        cur_p = pts[i]
        next_p = pts[(i + 1) % 4]
        v1 = prev_p - cur_p
        v2 = next_p - cur_p
        n1 = float(np.linalg.norm(v1))
        n2 = float(np.linalg.norm(v2))
        if n1 < 1e-5 or n2 < 1e-5:
            return False
        cos_a = max(-1.0, min(1.0, float(np.dot(v1, v2) / (n1 * n2))))
        deg = math.degrees(math.acos(cos_a))
        if deg < min_deg or deg > max_deg:
            return False
    return True


def _opposite_sides_ratio(pts: np.ndarray) -> float:
    top = float(np.linalg.norm(pts[1] - pts[0]))
    bottom = float(np.linalg.norm(pts[2] - pts[3]))
    left = float(np.linalg.norm(pts[3] - pts[0]))
    right = float(np.linalg.norm(pts[2] - pts[1]))
    if min(top, bottom, left, right) < 1e-5:
        return 99.0
    return max(max(top, bottom) / min(top, bottom), max(left, right) / min(left, right))


def _point_in_quad(pt: tuple[float, float], pts: np.ndarray) -> bool:
    return cv2.pointPolygonTest(pts.astype(np.float32), pt, False) >= 0


def parse_crop_corners(raw) -> list[list[float]] | None:
    """Valida estrictamente 4 esquinas normalizadas [x, y] en [0.0, 1.0]."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            return None
    else:
        data = raw
    if not isinstance(data, list) or len(data) != 4:
        return None

    parsed = []
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        try:
            x = float(item[0])
            y = float(item[1])
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        if x < -0.02 or x > 1.02 or y < -0.02 or y > 1.02:
            return None
        parsed.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])

    pts = _order_quad_points(np.array(parsed, dtype=np.float32))
    if not _is_convex_quad(pts):
        return None
    if _polygon_area(pts) < 0.04:
        return None
    return [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in pts]


def _inset_quad(pts: np.ndarray, inset_ratio: float) -> np.ndarray:
    """Contrae ligeramente el cuadrilátero hacia su centro para eliminar 1-2 px de pared."""
    if inset_ratio <= 0:
        return pts
    center = pts.mean(axis=0)
    out = pts + (center - pts) * float(inset_ratio)
    return np.clip(out, 0.0, 1.0)


def _to_rgb_array(im: Image.Image) -> np.ndarray:
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        alpha = im.convert("RGBA")
        bg.paste(alpha, mask=alpha.split()[-1])
        rgb = bg
    elif im.mode != "RGB":
        rgb = im.convert("RGB")
    else:
        rgb = im
    return np.asarray(rgb, dtype=np.uint8)


def _prepare_detect_bgr(im: Image.Image) -> tuple[np.ndarray, int, int]:
    if max(im.size) > 3200:
        im = ImageOps.contain(im, (3200, 3200), Image.Resampling.LANCZOS)
    orig_w, orig_h = im.size
    rgb = _to_rgb_array(im)
    scale = min(1.0, _DETECT_MAX_SIDE / float(max(orig_w, orig_h, 1)))
    if scale < 1.0:
        new_w = max(16, int(round(orig_w * scale)))
        new_h = max(16, int(round(orig_h * scale)))
        rgb_small = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        rgb_small = rgb
    bgr = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2BGR)
    return bgr, bgr.shape[1], bgr.shape[0]


def _compute_edge_strength(bgr: np.ndarray) -> np.ndarray:
    """Mapa combinado de magnitud de gradiente (luminancia + color Lab)."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    mag_total = np.zeros(lab.shape[:2], dtype=np.float32)
    for ch, weight in ((0, 1.0), (1, 0.9), (2, 0.9)):
        plane = cv2.GaussianBlur(lab[:, :, ch], (3, 3), 0)
        gx = cv2.Sobel(plane, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(plane, cv2.CV_32F, 0, 1, ksize=3)
        mag_total += weight * cv2.magnitude(gx, gy)
    p95 = float(np.percentile(mag_total, 95)) or 1.0
    return np.clip(mag_total / p95, 0.0, 1.5)


def _edge_support_on_segment(
    grad_norm: np.ndarray,
    p0: np.ndarray,
    p1: np.ndarray,
    samples: int = 80,
    band_px: int = 4,
    thresh: float = 0.28,
) -> tuple[float, float]:
    """Devuelve (fracción con borde fuerte, gradiente medio normalizado) a lo largo de un lado."""
    h, w = grad_norm.shape
    ts = np.linspace(0.06, 0.94, samples)
    pts = p0[None, :] * (1.0 - ts[:, None]) + p1[None, :] * ts[:, None]
    d = p1 - p0
    length = float(np.linalg.norm(d))
    if length < 10.0:
        return 0.0, 0.0
    normal = np.array([-d[1] / length, d[0] / length], dtype=np.float32)
    offsets = np.arange(-band_px, band_px + 1, dtype=np.float32)
    vals = []
    for o in offsets:
        xs = np.clip(np.round(pts[:, 0] + normal[0] * o).astype(np.int32), 0, w - 1)
        ys = np.clip(np.round(pts[:, 1] + normal[1] * o).astype(np.int32), 0, h - 1)
        vals.append(grad_norm[ys, xs])
    best = np.max(np.stack(vals, axis=0), axis=0)
    frac = float(np.mean(best >= thresh))
    mean_val = float(np.mean(np.minimum(best, 1.2)))
    return frac, mean_val


def _sample_border_lab(lab: np.ndarray, margin_frac: float = 0.03) -> tuple[np.ndarray, float]:
    """Calcula color Lab mediano y desviación en el margen perimetral."""
    h, w = lab.shape[:2]
    my = max(4, int(round(h * margin_frac)))
    mx = max(4, int(round(w * margin_frac)))
    strips = [
        lab[:my, :, :].reshape(-1, 3),
        lab[-my:, :, :].reshape(-1, 3),
        lab[:, :mx, :].reshape(-1, 3),
        lab[:, -mx:, :].reshape(-1, 3),
    ]
    border = np.vstack(strips).astype(np.float32)
    med = np.median(border, axis=0)
    dists = np.linalg.norm(border - med, axis=1)
    mad = float(np.median(dists))
    return med, mad


def _strip_lab_contrast(
    lab: np.ndarray,
    p0: np.ndarray,
    p1: np.ndarray,
    center: np.ndarray,
    samples: int = 50,
) -> float:
    """Diferencia de color Lab promedio entre el interior y el exterior cercano de un lado."""
    h, w = lab.shape[:2]
    d = p1 - p0
    length = float(np.linalg.norm(d))
    if length < 10.0:
        return 0.0
    n = np.array([-d[1] / length, d[0] / length], dtype=np.float32)
    mid = 0.5 * (p0 + p1)
    if float(np.dot(center - mid, n)) < 0:
        n = -n
    ts = np.linspace(0.10, 0.90, samples)
    pts = p0[None, :] * (1.0 - ts[:, None]) + p1[None, :] * ts[:, None]
    out_off = 10.0
    in_off = 10.0
    ox = np.clip(np.round(pts[:, 0] - n[0] * out_off).astype(np.int32), 0, w - 1)
    oy = np.clip(np.round(pts[:, 1] - n[1] * out_off).astype(np.int32), 0, h - 1)
    ix = np.clip(np.round(pts[:, 0] + n[0] * in_off).astype(np.int32), 0, w - 1)
    iy = np.clip(np.round(pts[:, 1] + n[1] * in_off).astype(np.int32), 0, h - 1)
    # Verificar que el lado exterior no salga de la imagen
    raw_ox = pts[:, 0] - n[0] * out_off
    raw_oy = pts[:, 1] - n[1] * out_off
    inside = (raw_ox >= 0) & (raw_ox < w) & (raw_oy >= 0) & (raw_oy < h)
    if not np.any(inside):
        return 0.0
    diff = np.linalg.norm(
        lab[iy[inside], ix[inside]].astype(np.float32) - lab[oy[inside], ox[inside]].astype(np.float32),
        axis=1,
    )
    return float(np.median(diff))


def _quads_from_contour(cnt: np.ndarray, w: int, h: int) -> list[np.ndarray]:
    """Extrae hasta 2 cuadriláteros candidatos (approxPolyDP y minAreaRect) de un contorno."""
    area = cv2.contourArea(cnt)
    img_area = float(w * h)
    if area < img_area * _MIN_QUAD_AREA or area > img_area * 0.99:
        return []
    out = []
    hull = cv2.convexHull(cnt)
    peri = cv2.arcLength(hull, True)
    for eps in (0.02, 0.035, 0.055):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4:
            pts = _order_quad_points(approx.reshape(4, 2))
            norm = pts / np.array([float(w), float(h)], dtype=np.float32)
            out.append(norm)
            break
    rect = cv2.minAreaRect(hull)
    box = cv2.boxPoints(rect)
    pts = _order_quad_points(box)
    norm = pts / np.array([float(w), float(h)], dtype=np.float32)
    out.append(norm)
    return out


def _candidates_canny(bgr: np.ndarray) -> list[np.ndarray]:
    h, w = bgr.shape[:2]
    candidates = []
    filtered = cv2.bilateralFilter(bgr, d=9, sigmaColor=65, sigmaSpace=65)
    gray = cv2.cvtColor(filtered, cv2.COLOR_BGR2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    kernel_lg = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))

    for lo, hi, k in ((25, 90, kernel), (40, 120, kernel), (55, 160, kernel_lg)):
        edges = cv2.Canny(gray, lo, hi)
        edges = cv2.dilate(edges, kernel, iterations=1)
        closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, k, iterations=1)
        contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        contours = sorted(contours, key=cv2.contourArea, reverse=True)[:10]
        for cnt in contours:
            candidates.extend(_quads_from_contour(cnt, w, h))
    return candidates


def _candidates_lab_bg(bgr: np.ndarray, lab: np.ndarray) -> list[np.ndarray]:
    h, w = bgr.shape[:2]
    candidates = []
    med_lab, _ = _sample_border_lab(lab, margin_frac=0.03)
    diff = np.linalg.norm(lab.astype(np.float32) - med_lab[None, None, :], axis=2)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    for thresh in (12.0, 20.0, 30.0, 42.0):
        bg_mask = (diff <= thresh).astype(np.uint8)
        bg_mask = cv2.morphologyEx(bg_mask, cv2.MORPH_OPEN, kernel, iterations=1)
        # Conservar solo la parte del fondo conectada a los 4 bordes exteriores
        num_labels, labels = cv2.connectedComponents(bg_mask)
        border_labels = set(np.unique(labels[0, :]).tolist())
        border_labels.update(np.unique(labels[-1, :]).tolist())
        border_labels.update(np.unique(labels[:, 0]).tolist())
        border_labels.update(np.unique(labels[:, -1]).tolist())
        border_labels.discard(0)
        if not border_labels:
            continue
        ext_bg = np.isin(labels, list(border_labels)).astype(np.uint8) * 255
        fg = cv2.bitwise_not(ext_bg)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel, iterations=1)
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel, iterations=2)
        contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        largest = max(contours, key=cv2.contourArea)
        candidates.extend(_quads_from_contour(largest, w, h))
    return candidates


def _intersect_lines(l1: tuple[float, float, float, float], l2: tuple[float, float, float, float]) -> np.ndarray | None:
    x1, y1, x2, y2 = l1
    x3, y3, x4, y4 = l2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-6:
        return None
    px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
    py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
    return np.array([px, py], dtype=np.float32)


def _candidates_hough(bgr: np.ndarray, grad_norm: np.ndarray) -> list[np.ndarray]:
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(cv2.bilateralFilter(bgr, 7, 50, 50), cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 30, 100)
    min_len = int(round(min(w, h) * 0.18))
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=50, minLineLength=min_len, maxLineGap=40)
    if lines is None:
        return []

    horiz_top, horiz_bot, vert_left, vert_right = [], [], [], []
    max_slope_rad = math.radians(10.0)

    def _extend_span(line_pts: tuple[float, float, float, float], horizontal: bool):
        x1, y1, x2, y2 = line_pts
        if horizontal:
            dx = x2 - x1
            if abs(dx) < 1e-5:
                return None
            m = (y2 - y1) / dx
            b = y1 - m * x1
            return np.array([0.0, b], dtype=np.float32), np.array([float(w - 1), m * (w - 1) + b], dtype=np.float32)
        dy = y2 - y1
        if abs(dy) < 1e-5:
            return None
        m = (x2 - x1) / dy
        b = x1 - m * y1
        return np.array([b, 0.0], dtype=np.float32), np.array([m * (h - 1) + b, float(h - 1)], dtype=np.float32)

    for raw in lines[:, 0, :]:
        x1, y1, x2, y2 = map(float, raw)
        dx = x2 - x1
        dy = y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < min_len:
            continue
        angle = abs(math.atan2(dy, dx))
        if angle > math.pi / 2:
            angle = math.pi - angle
        mid_x = 0.5 * (x1 + x2)
        mid_y = 0.5 * (y1 + y2)

        if angle <= max_slope_rad and seg_len >= w * 0.14:
            span = _extend_span((x1, y1, x2, y2), horizontal=True)
            if span is None:
                continue
            full_frac, full_mean = _edge_support_on_segment(grad_norm, span[0], span[1], samples=70, band_px=4)
            if full_frac < 0.45:
                continue
            score = (0.65 * full_frac + 0.35 * full_mean) * (1.0 + min(0.4, seg_len / float(w)))
            if mid_y < h * 0.32:
                horiz_top.append((score, mid_y, (x1, y1, x2, y2)))
            elif mid_y > h * 0.68:
                horiz_bot.append((score, mid_y, (x1, y1, x2, y2)))
        elif (math.pi / 2 - angle) <= max_slope_rad and seg_len >= h * 0.18:
            span = _extend_span((x1, y1, x2, y2), horizontal=False)
            if span is None:
                continue
            full_frac, full_mean = _edge_support_on_segment(grad_norm, span[0], span[1], samples=70, band_px=4)
            if full_frac < 0.45:
                continue
            score = (0.65 * full_frac + 0.35 * full_mean) * (1.0 + min(0.4, seg_len / float(h)))
            if mid_x < w * 0.30:
                vert_left.append((score, mid_x, (x1, y1, x2, y2)))
            elif mid_x > w * 0.70:
                vert_right.append((score, mid_x, (x1, y1, x2, y2)))

    def _pick_distinct(items: list, min_gap: float, keep: int = 3):
        items.sort(key=lambda x: x[0], reverse=True)
        picked = []
        for it in items:
            if any(abs(it[1] - p[1]) < min_gap for p in picked):
                continue
            picked.append(it)
            if len(picked) >= keep:
                break
        return picked

    horiz_top = _pick_distinct(horiz_top, h * 0.03)
    horiz_bot = _pick_distinct(horiz_bot, h * 0.03)
    vert_left = _pick_distinct(vert_left, w * 0.03)
    vert_right = _pick_distinct(vert_right, w * 0.03)

    candidates = []
    for _, _, lt in horiz_top:
        for _, _, lb in horiz_bot:
            for _, _, vl in vert_left:
                for _, _, vr in vert_right:
                    tl = _intersect_lines(lt, vl)
                    tr = _intersect_lines(lt, vr)
                    br = _intersect_lines(lb, vr)
                    bl = _intersect_lines(lb, vl)
                    if any(p is None for p in (tl, tr, br, bl)):
                        continue
                    pts = np.stack([tl, tr, br, bl], axis=0)
                    pts[:, 0] = np.clip(pts[:, 0], 0.0, float(w))
                    pts[:, 1] = np.clip(pts[:, 1], 0.0, float(h))
                    norm = pts / np.array([float(w), float(h)], dtype=np.float32)
                    candidates.append(norm)
    return candidates


def _candidates_grabcut(bgr: np.ndarray) -> list[np.ndarray]:
    h, w = bgr.shape[:2]
    scale = min(1.0, 300.0 / float(max(w, h, 1)))
    sw = max(40, int(round(w * scale)))
    sh = max(40, int(round(h * scale)))
    small = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA)
    mask = np.full((sh, sw), cv2.GC_PR_FGD, dtype=np.uint8)
    mx = max(3, int(round(sw * 0.02)))
    my = max(3, int(round(sh * 0.02)))
    mask[:my, :] = cv2.GC_BGD
    mask[-my:, :] = cv2.GC_BGD
    mask[:, :mx] = cv2.GC_BGD
    mask[:, -mx:] = cv2.GC_BGD
    mask[sh // 4 : (3 * sh) // 4, sw // 4 : (3 * sw) // 4] = cv2.GC_PR_FGD

    bgd_model = np.zeros((1, 65), np.float64)
    fgd_model = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(small, mask, None, bgd_model, fgd_model, 2, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return []
    fg = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel, iterations=1)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    largest = max(contours, key=cv2.contourArea)
    return _quads_from_contour(largest, sw, sh)


def _score_quad(
    norm_quad: np.ndarray,
    w: int,
    h: int,
    grad_norm: np.ndarray,
    lab: np.ndarray,
    border_lab: np.ndarray,
) -> float:
    pts = _order_quad_points(np.clip(norm_quad, 0.0, 1.0))
    if not _is_convex_quad(pts):
        return -1.0
    area = _polygon_area(pts)
    if area < _MIN_QUAD_AREA or area > _MAX_QUAD_AREA:
        return -1.0
    if not _point_in_quad((0.5, 0.5), pts):
        return -1.0
    if not _quad_angles_ok(pts, 62.0, 118.0):
        return -1.0
    if _opposite_sides_ratio(pts) > 1.42:
        return -1.0

    px = pts * np.array([float(w), float(h)], dtype=np.float32)
    center = px.mean(axis=0)

    # Soporte de gradiente en cada uno de los 4 lados
    fracs = []
    means = []
    contrasts = []
    for i in range(4):
        p0 = px[i]
        p1 = px[(i + 1) % 4]
        frac, gmean = _edge_support_on_segment(grad_norm, p0, p1)
        fracs.append(frac)
        means.append(gmean)
        contrasts.append(_strip_lab_contrast(lab, p0, p1, center))

    min_frac = min(fracs)
    avg_frac = sum(fracs) / 4.0
    avg_gmean = sum(means) / 4.0
    # Penalizar fuerte si alguno de los 4 lados no tiene borde real (evita cortar la obra)
    if min_frac < 0.34:
        return -1.0

    avg_contrast = min(1.0, (sum(contrasts) / 4.0) / 28.0)

    # Comparar color del área recortada fuera del polígono vs color del borde de la imagen
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillConvexPoly(mask, np.round(px).astype(np.int32), 255)
    out_pixels = lab[mask == 0]
    in_pixels = lab[mask == 255]
    if len(out_pixels) < 50 or len(in_pixels) < 50:
        return -1.0

    out_dist_to_border = float(np.median(np.linalg.norm(out_pixels.astype(np.float32) - border_lab, axis=1)))
    # Queremos que lo que se recorta sea pared/borde (baja desviación respecto al margen exterior)
    bg_consistency = max(0.0, 1.0 - out_dist_to_border / 55.0)
    in_dist_to_border = float(np.median(np.linalg.norm(in_pixels.astype(np.float32) - border_lab, axis=1)))
    fg_sep = min(1.0, in_dist_to_border / 35.0)

    # Ligera preferencia por abarcar el cuadro completo (incluyendo marco si lo hay)
    area_bonus = 0.06 + 0.34 * min(1.0, area / 0.92)

    # Penalizar ligeramente si una esquina coincide exactamente con el borde del frame en solo 1 lado
    edge_touches = int(np.sum((pts[:, 0] < 0.006) | (pts[:, 0] > 0.994) | (pts[:, 1] < 0.006) | (pts[:, 1] > 0.994)))
    touch_penalty = 0.04 * max(0, edge_touches - 2)

    score = (
        0.34 * avg_frac
        + 0.14 * min_frac
        + 0.12 * min(1.0, avg_gmean)
        + 0.18 * avg_contrast
        + 0.12 * bg_consistency
        + 0.08 * fg_sep
        + area_bonus
        - touch_penalty
    )
    return float(score / 1.32)


def _dedupe_candidates(candidates: list[np.ndarray]) -> list[np.ndarray]:
    unique = []
    for raw in candidates:
        pts = _order_quad_points(np.clip(raw, 0.0, 1.0))
        if any(float(np.max(np.abs(pts - u))) < 0.015 for u in unique):
            continue
        unique.append(pts)
    return unique


def detect_artwork_quad(im: Image.Image) -> dict:
    """Detecta automáticamente las 4 esquinas de la obra dentro de la foto."""
    orig_w, orig_h = im.size
    bgr, w, h = _prepare_detect_bgr(im)
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    grad_norm = _compute_edge_strength(bgr)
    border_lab, _ = _sample_border_lab(lab, margin_frac=0.03)

    candidates = []
    candidates.extend(_candidates_canny(bgr))
    candidates.extend(_candidates_lab_bg(bgr, lab))
    candidates.extend(_candidates_hough(bgr, grad_norm))
    candidates.extend(_candidates_grabcut(bgr))

    candidates = _dedupe_candidates(candidates)
    best_quad = None
    best_score = -1.0
    for q in candidates:
        sc = _score_quad(q, w, h, grad_norm, lab, border_lab)
        if sc > best_score:
            best_score = sc
            best_quad = q

    if best_quad is None or best_score < 0.48:
        return {
            "detected": False,
            "confidence": round(max(0.0, best_score), 3),
            "width": orig_w,
            "height": orig_h,
            "corners": [list(p) for p in FULL_QUAD],
        }

    return {
        "detected": True,
        "confidence": round(min(1.0, best_score), 3),
        "width": orig_w,
        "height": orig_h,
        "corners": [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in best_quad],
    }


def warp_artwork_quad(
    im: Image.Image, corners: list[list[float]], inset_ratio: float = 0.0
) -> Image.Image:
    """Recorta y rectifica la perspectiva de la obra según las 4 esquinas normalizadas."""
    pts = _order_quad_points(np.array(corners, dtype=np.float32))
    pts = _inset_quad(pts, inset_ratio)

    # Si prácticamente cubre todo el encuadre, evitar re-muestrear innecesariamente
    if _polygon_area(pts) >= 0.985 and np.all(
        (pts[:, 0] <= 0.01) | (pts[:, 0] >= 0.99)
    ) and np.all((pts[:, 1] <= 0.01) | (pts[:, 1] >= 0.99)):
        return im

    if max(im.size) > 3200:
        im = ImageOps.contain(im, (3200, 3200), Image.Resampling.LANCZOS)
    orig_w, orig_h = im.size
    rgb = _to_rgb_array(im)
    src = pts * np.array([float(orig_w), float(orig_h)], dtype=np.float32)

    width_top = float(np.linalg.norm(src[1] - src[0]))
    width_bot = float(np.linalg.norm(src[2] - src[3]))
    height_left = float(np.linalg.norm(src[3] - src[0]))
    height_right = float(np.linalg.norm(src[2] - src[1]))

    dst_w = max(32, int(round(0.5 * (width_top + width_bot))))
    dst_h = max(32, int(round(0.5 * (height_left + height_right))))

    dst = np.array(
        [[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(
        rgb,
        matrix,
        (dst_w, dst_h),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return Image.fromarray(warped, mode="RGB")


def auto_crop_artwork(
    im: Image.Image,
    corners: list[list[float]] | None = None,
    auto_crop: bool = True,
) -> tuple[Image.Image, bool, list[list[float]]]:
    """Aplica recorte explícito o detección automática sobre la imagen PIL."""
    if corners is not None:
        return warp_artwork_quad(im, corners, inset_ratio=0.0), True, corners
    if not auto_crop:
        return im, False, [list(p) for p in FULL_QUAD]

    result = detect_artwork_quad(im)
    if not result["detected"]:
        return im, False, result["corners"]

    cropped = warp_artwork_quad(im, result["corners"], inset_ratio=0.008)
    return cropped, True, result["corners"]
