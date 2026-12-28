"""Integración REST con Envia.com para cotización exacta, seguro y generación de guías PDF."""

import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import requests

GEOCODE_URL = "https://geocodes.envia.com/zipcode/MX"
PROD_API_BASE = "https://api.envia.com"
TEST_API_BASE = "https://api-test.envia.com"
REQUEST_TIMEOUT = 15

DEFAULT_CARRIERS = ["estafeta", "fedex", "dhl", "paquetexpress"]
_ZIP_CACHE: dict[str, dict] = {}


class EnviaError(Exception):
    """Error controlado al comunicarse con Envia.com."""


def _clean_secret(value: str) -> str:
    stripped = (value or "").strip()
    if not stripped or stripped.upper().startswith("CHANGE_ME_"):
        return ""
    return stripped


def get_api_key() -> str:
    return _clean_secret(os.environ.get("ENVIA_API_KEY", ""))


def is_envia_configured() -> bool:
    return bool(get_api_key())


def is_envia_sandbox() -> bool:
    return os.environ.get("ENVIA_SANDBOX", "false").strip().lower() in ("1", "true", "yes", "si", "sí")


def _api_base() -> str:
    return TEST_API_BASE if is_envia_sandbox() else PROD_API_BASE


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {get_api_key()}",
        "Content-Type": "application/json",
    }


def lookup_mx_postal_code(postal_code: str) -> dict:
    """Resuelve un código postal mexicano de 5 dígitos usando Geocodes de Envia.com."""
    cp = re.sub(r"\D", "", str(postal_code or ""))
    if len(cp) != 5:
        raise EnviaError("El código postal debe tener exactamente 5 dígitos.")

    if cp in _ZIP_CACHE:
        return _ZIP_CACHE[cp]

    try:
        resp = requests.get(f"{GEOCODE_URL}/{cp}", timeout=10)
    except requests.RequestException as exc:
        raise EnviaError("No fue posible consultar el código postal en este momento.") from exc

    if resp.status_code != 200:
        raise EnviaError("No se encontró información para ese código postal.")

    data = resp.json()
    if not isinstance(data, list) or not data:
        raise EnviaError(f"El código postal {cp} no existe en México.")

    row = data[0]
    state = row.get("state") or {}
    code_obj = state.get("code") or {}
    result = {
        "postal_code": cp,
        "city": str(row.get("locality") or state.get("name") or "").strip(),
        "state_code": str(code_obj.get("2digit") or code_obj.get("3digit") or "").strip().upper(),
        "state_name": str(state.get("name") or "").strip(),
        "suburbs": [str(s).strip() for s in (row.get("suburbs") or []) if str(s).strip()],
    }
    if not result["state_code"]:
        raise EnviaError(f"No se pudo determinar el estado para el CP {cp}.")

    if len(_ZIP_CACHE) > 500:
        _ZIP_CACHE.clear()
    _ZIP_CACHE[cp] = result
    return result


def estimate_package_from_artwork(artwork: dict) -> dict:
    """Calcula dimensiones y peso empacados (en cm y kg) a partir del texto de medidas de la obra."""
    dims_text = str(artwork.get("dimensions") or "").lower().replace("×", "x")
    nums = re.findall(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", dims_text)

    if nums:
        # En caso de tríptico, toma las dimensiones máximas estimadas en conjunto
        if "pzas" in dims_text and len(nums) >= 2:
            w1, h1 = float(nums[0][0]), float(nums[0][1])
            w2, h2 = float(nums[1][0]), float(nums[1][1])
            raw_a = max(h1, h2)
            raw_b = max(w1, w2)
            thickness = 12
        else:
            raw_a = float(nums[0][0])
            raw_b = float(nums[0][1])
            thickness = 8
        # Si dice metros o ambos números son <= 3.0, convertir a cm
        if " m" in dims_text or dims_text.endswith("m") or (raw_a <= 3.0 and raw_b <= 3.0):
            if "cm" not in dims_text:
                raw_a *= 100.0
                raw_b *= 100.0
    else:
        raw_a, raw_b, thickness = 40.0, 50.0, 8

    # Añadir margen de empaque protector (esquineros + burbuja + cartón doble)
    length = max(25, int(round(max(raw_a, raw_b) + 8)))
    width = max(20, int(round(min(raw_a, raw_b) + 8)))
    height = max(8, int(thickness))

    area_m2 = (raw_a * raw_b) / 10000.0
    weight = round(min(12.0, max(1.0, 0.9 + area_m2 * 3.8)), 2)

    declared_value = round(max(100.0, float(artwork.get("price_mxn") or 0)), 2)
    return {
        "length": length,
        "width": width,
        "height": height,
        "weight": weight,
        "declared_value": declared_value,
    }


def build_packages(artworks: list[dict], insured: bool = True) -> list[dict]:
    """Construye el arreglo packages compatible con /ship/rate/ y /ship/generate/."""
    packages = []
    for art in artworks:
        est = estimate_package_from_artwork(art)
        title = str(art.get("title") or "Cuadro original").strip()[:60]
        pkg = {
            "content": f"Obra de arte: {title}"[:100],
            "amount": 1,
            "type": "box",
            "dimensions": {
                "length": est["length"],
                "width": est["width"],
                "height": est["height"],
            },
            "weight": est["weight"],
            "weightUnit": "KG",
            "lengthUnit": "CM",
            "declaredValue": est["declared_value"],
            "insurance": 0,
        }
        if insured:
            pkg["additionalServices"] = [
                {
                    "service": "envia_insurance",
                    "data": {"amount": est["declared_value"]},
                }
            ]
        packages.append(pkg)
    return packages


def _format_address(addr: dict, fallback_name: str = "Contacto") -> dict:
    phone = re.sub(r"\D", "", str(addr.get("phone") or "")) or "2290000000"
    if len(phone) > 10:
        phone = phone[-10:]
    return {
        "name": str(addr.get("name") or fallback_name).strip()[:60],
        "company": str(addr.get("company") or "").strip()[:60],
        "email": str(addr.get("email") or "").strip()[:100],
        "phone": phone,
        "street": str(addr.get("street") or "Centro").strip()[:80],
        "number": str(addr.get("number") or "S/N").strip()[:20],
        "district": str(addr.get("district") or "Centro").strip()[:60],
        "city": str(addr.get("city") or "").strip()[:60],
        "state": str(addr.get("state") or "").strip().upper()[:4],
        "country": "MX",
        "postalCode": re.sub(r"\D", "", str(addr.get("postal_code") or addr.get("postalCode") or ""))[:5],
    }


def _rate_for_carrier(carrier: str, origin: dict, destination: dict, packages: list[dict]) -> list[dict]:
    payload = {
        "origin": origin,
        "destination": destination,
        "packages": packages,
        "shipment": {"carrier": carrier, "type": 1},
        "settings": {"currency": "MXN"},
    }
    try:
        resp = requests.post(
            f"{_api_base()}/ship/rate/",
            json=payload,
            headers=_headers(),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException:
        return []

    if resp.status_code != 200:
        return []

    try:
        body = resp.json()
    except ValueError:
        return []

    items = body.get("data")
    if not isinstance(items, list):
        return []

    quotes = []
    for it in items:
        if not isinstance(it, dict):
            continue
        # Priorizar opciones puerta a puerta (dropOff == 0)
        if it.get("dropOff") not in (0, None):
            continue
        total_price = round(float(it.get("totalPrice") or 0), 2)
        if total_price <= 0:
            continue
        base_price = round(float(it.get("basePrice") or 0) + float(it.get("basePriceTaxes") or 0), 2)
        ins_cost = round(float(it.get("additionalServices") or 0) + float(it.get("additionalServicesTaxes") or 0), 2)
        quotes.append(
            {
                "carrier": str(it.get("carrier") or carrier),
                "carrier_name": str(it.get("carrierDescription") or carrier.title()),
                "service": str(it.get("service") or ""),
                "service_name": str(it.get("serviceDescription") or it.get("service") or ""),
                "delivery_estimate": str(it.get("deliveryEstimate") or ""),
                "base_price": base_price,
                "insurance_cost": ins_cost,
                "total_price": total_price,
                "currency": str(it.get("currency") or "MXN"),
            }
        )
    return quotes


def quote_shipping_rates(
    origin: dict,
    destination: dict,
    artworks: list[dict],
    insured: bool = True,
    carriers: list[str] | None = None,
) -> list[dict]:
    """Cotiza tarifas reales en paralelo entre las principales paqueterías de México."""
    if not is_envia_configured():
        raise EnviaError("Envia.com no está configurado todavía (falta ENVIA_API_KEY en .env).")
    if not artworks:
        raise EnviaError("No hay obras para cotizar envío.")

    origin_fmt = _format_address(origin, fallback_name="Galería Galán")
    dest_fmt = _format_address(destination, fallback_name="Cliente")
    packages = build_packages(artworks, insured=insured)
    carrier_list = carriers or DEFAULT_CARRIERS

    all_quotes: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(carrier_list)) as pool:
        futures = [
            pool.submit(_rate_for_carrier, c, origin_fmt, dest_fmt, packages)
            for c in carrier_list
        ]
        for fut in as_completed(futures):
            try:
                all_quotes.extend(fut.result())
            except Exception:
                continue

    # Evitar duplicados carrier+service manteniendo el menor precio
    best: dict[tuple[str, str], dict] = {}
    for q in all_quotes:
        key = (q["carrier"], q["service"])
        if key not in best or q["total_price"] < best[key]["total_price"]:
            best[key] = q

    results = sorted(best.values(), key=lambda x: x["total_price"])
    return results


def generate_shipping_label(
    origin: dict,
    destination: dict,
    artworks: list[dict],
    carrier: str,
    service: str,
    insured: bool = True,
    comments: str = "",
) -> dict:
    """Genera y compra una guía prepagada PDF en Envia.com."""
    if not is_envia_configured():
        raise EnviaError("Envia.com no está configurado (falta ENVIA_API_KEY en .env).")
    if not carrier or not service:
        raise EnviaError("Falta la paquetería o servicio para generar la guía.")

    payload = {
        "origin": _format_address(origin, fallback_name="Galería Galán"),
        "destination": _format_address(destination, fallback_name="Cliente"),
        "packages": build_packages(artworks, insured=insured),
        "shipment": {
            "carrier": carrier,
            "service": service,
            "type": 1,
        },
        "settings": {
            "printFormat": "PDF",
            "printSize": "STOCK_4X6",
            "currency": "MXN",
            "comments": (comments or "Obra de arte frágil — manejar con cuidado")[:120],
        },
    }

    try:
        resp = requests.post(
            f"{_api_base()}/ship/generate/",
            json=payload,
            headers=_headers(),
            timeout=25,
        )
    except requests.RequestException as exc:
        raise EnviaError("No fue posible conectar con Envia.com para generar la guía.") from exc

    try:
        body = resp.json()
    except ValueError as exc:
        raise EnviaError(f"Respuesta inesperada de Envia.com ({resp.status_code}).") from exc

    if resp.status_code not in (200, 201) or body.get("meta") == "error":
        err = body.get("error") or {}
        detail = err.get("message") or err.get("description") or ""
        raise EnviaError(
            f"Envia.com no pudo generar la guía. {detail}".strip()
        )

    data = body.get("data") or []
    first = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
    tracking = str(first.get("trackingNumber") or "").strip()
    label_url = str(first.get("label") or "").strip()
    track_url = str(first.get("trackUrl") or "").strip()

    if not tracking or not label_url:
        raise EnviaError("Envia.com no devolvió número de rastreo o URL de guía PDF.")

    return {
        "tracking_number": tracking,
        "label_url": label_url,
        "track_url": track_url,
        "total_price": round(float(first.get("totalPrice") or 0), 2),
        "carrier": str(first.get("carrier") or carrier),
        "service": str(first.get("service") or service),
    }


def cancel_shipping_label(carrier: str, tracking_number: str) -> dict:
    """Anula una guía sin escanear en Envia.com y solicita el reembolso al saldo prepagado."""
    if not is_envia_configured():
        raise EnviaError("Envia.com no está configurado (falta ENVIA_API_KEY en .env).")
    clean_carrier = str(carrier or "").strip().lower()
    clean_tracking = str(tracking_number or "").strip()
    if not clean_carrier or not clean_tracking:
        raise EnviaError("Falta la paquetería o número de rastreo para cancelar la guía.")

    payload = {
        "carrier": clean_carrier,
        "trackingNumber": clean_tracking,
    }
    try:
        resp = requests.post(
            f"{_api_base()}/ship/cancel/",
            json=payload,
            headers=_headers(),
            timeout=20,
        )
    except requests.RequestException as exc:
        raise EnviaError("No fue posible conectar con Envia.com para cancelar la guía.") from exc

    try:
        body = resp.json()
    except ValueError as exc:
        raise EnviaError(f"Respuesta inesperada de Envia.com al cancelar ({resp.status_code}).") from exc

    # Envia.com puede devolver HTTP 200 con meta == "error"
    if resp.status_code not in (200, 201) or body.get("meta") == "error":
        err = body.get("error") or {}
        detail = err.get("message") or err.get("description") or ""
        raise EnviaError(
            f"Envia.com no pudo cancelar la guía. {detail}".strip()
        )

    data = body.get("data") or []
    first = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
    return {
        "cancelled": True,
        "carrier": clean_carrier,
        "tracking_number": clean_tracking,
        "balance_returned": bool(first.get("balanceReturned", True)),
        "refunded_amount": round(float(first.get("refundedAmount") or 0), 2),
        "balance_return_date": str(first.get("balanceReturnDate") or "").strip(),
    }


def _parse_envia_timestamp_to_utc(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = (
                datetime.fromisoformat(candidate)
                if fmt is None
                else datetime.strptime(text, fmt)
            )
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return ""


def _map_envia_tracking_status(status_raw: str, status_id=None) -> str:
    try:
        sid = int(status_id) if status_id not in (None, "") else None
    except (TypeError, ValueError):
        sid = None
    norm = str(status_raw or "").strip().lower()
    if sid == 3 or "delivered" in norm or "entregad" in norm:
        return "entregado"
    in_transit_tokens = (
        "shipped",
        "in transit",
        "in_transit",
        "out for delivery",
        "picked up",
        "picked_up",
        "tránsito",
        "transito",
        "en camino",
        "recolectad",
        "enviado",
        "en reparto",
    )
    if any(tok in norm for tok in in_transit_tokens):
        return "enviado"
    return ""


def track_shipments(tracking_numbers: list[str]) -> dict[str, dict]:
    """Consulta el estado real de una o más guías en Envia.com (/ship/generaltrack/)."""
    if not is_envia_configured():
        raise EnviaError("Envia.com no está configurado (falta ENVIA_API_KEY en .env).")
    clean_nums = [str(n or "").strip() for n in tracking_numbers if str(n or "").strip()]
    clean_nums = list(dict.fromkeys(clean_nums))[:20]
    if not clean_nums:
        return {}

    try:
        resp = requests.post(
            f"{_api_base()}/ship/generaltrack/",
            json={"trackingNumbers": clean_nums},
            headers=_headers(),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise EnviaError("No fue posible consultar el rastreo en Envia.com.") from exc

    try:
        body = resp.json()
    except ValueError as exc:
        raise EnviaError(f"Respuesta inesperada de Envia.com al rastrear ({resp.status_code}).") from exc

    if resp.status_code not in (200, 201) or body.get("meta") == "error":
        err = body.get("error") or {}
        detail = err.get("message") or err.get("description") or ""
        raise EnviaError(f"Envia.com no pudo consultar el rastreo. {detail}".strip())

    raw_data = body.get("data") or []
    entries = raw_data if isinstance(raw_data, list) else [raw_data]
    results: dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        tn = str(entry.get("trackingNumber") or entry.get("tracking_number") or "").strip()
        if not tn:
            continue
        status_raw = str(entry.get("status") or "").strip()
        status_id = entry.get("status_id") if entry.get("status_id") is not None else entry.get("statusId")
        status_mapped = _map_envia_tracking_status(status_raw, status_id)

        delivered_at = _parse_envia_timestamp_to_utc(
            entry.get("deliveredAt") or entry.get("delivered_at") or ""
        )
        events = entry.get("eventHistory") or entry.get("events") or []
        last_event = ""
        if isinstance(events, list) and events:
            for ev in events:
                if not isinstance(ev, dict):
                    continue
                ev_desc = str(ev.get("description") or ev.get("event") or ev.get("status") or "").strip()
                ev_date = _parse_envia_timestamp_to_utc(ev.get("date") or ev.get("timestamp") or "")
                if ev_desc and not last_event:
                    last_event = ev_desc[:140]
                if not delivered_at and _map_envia_tracking_status(ev_desc) == "entregado" and ev_date:
                    delivered_at = ev_date
            if not delivered_at and status_mapped == "entregado":
                for ev in reversed(events):
                    if isinstance(ev, dict):
                        ev_date = _parse_envia_timestamp_to_utc(ev.get("date") or ev.get("timestamp") or "")
                        if ev_date:
                            delivered_at = ev_date
                            break

        results[tn] = {
            "tracking_number": tn,
            "status_raw": status_raw,
            "status_mapped": status_mapped,
            "delivered_at": delivered_at,
            "last_event": last_event,
        }
    return results
