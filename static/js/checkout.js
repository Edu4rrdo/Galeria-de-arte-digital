/** Cotización de envíos Envia.com, checkout y retorno de Mercado Pago, historial de pedidos y reclamos 48h. */

import { MP_METHOD, esc, fmtMXN, fmtMXNHtml, hooks, openModal, safeUrl, saveCart, state, toast } from "./state.js";
import { api } from "./api.js";
import { loadArtworks } from "./gallery.js";
import { getSelectedAddress, renderCart } from "./cart.js";

export async function handleMercadoPagoReturn() {
  const params = new URLSearchParams(window.location.search);
  const payReturn = params.get("payment_return");
  if (!payReturn) return false;

  const paymentId = params.get("payment_id") || params.get("collection_id") || "";
  const mpOrderId = params.get("order_id") || "";
  const orderCode = params.get("external_reference") || params.get("order_code") || "";

  window.history.replaceState({}, document.title, window.location.pathname);

  if (state.user && (mpOrderId || paymentId || orderCode)) {
    try {
      const res = await api("/api/payments/mercadopago/sync", {
        method: "POST",
        json: {
          mp_order_id: mpOrderId,
          payment_id: paymentId,
          order_code: orderCode,
        },
      });
      await loadArtworks();
      const st = (res.mp_status || "").toLowerCase();
      if (st === "approved" || st === "processed") {
        toast(`¡Pago aprobado! Tu pedido ${res.order.order_code} está confirmado.`, "success");
        window.GalanPixels?.purchase(res.order);
      } else if (["rejected", "cancelled", "canceled", "failed", "expired"].includes(st)) {
        toast(`El pago del pedido ${res.order.order_code} no fue aprobado.`, "error");
      } else {
        toast(`Tu pago de ${res.order.order_code} está en proceso de confirmación.`, "info");
      }
    } catch (err) {
      toast(err.message, "error");
    }
  } else if (payReturn === "failure") {
    toast("El pago en Mercado Pago fue cancelado o rechazado.", "error");
  } else if (payReturn === "pending") {
    toast("Tu pago quedó pendiente de confirmación en Mercado Pago.", "info");
  } else if (payReturn === "success") {
    toast("Regresaste desde Mercado Pago. Verifica el estado en Mis Pedidos.", "success");
  }

  if (state.user) {
    hooks.switchView("orders");
  }
  return true;
}

export function updatePaymentMethodNote() {
  const sel = document.getElementById("co-payment");
  const note = document.getElementById("mp-status-note");
  const submitBtn = document.getElementById("checkout-submit-btn");
  if (!sel || !note || !submitBtn) return;

  note.classList.remove("hidden");
  if (state.config.mercadopago_enabled) {
    note.classList.remove("warn");
    const modeTag = state.config.mercadopago_sandbox
      ? ` <span class="mp-sandbox-tag">Modo Pruebas</span>`
      : "";
    note.innerHTML =
      `Pago seguro en Mercado Pago (tarjeta, MSI, SPEI u OXXO).${modeTag} Tu galería nunca almacena datos de tarjeta.`;
    submitBtn.disabled = false;
    submitBtn.textContent = "Pagar con Mercado Pago";
  } else {
    note.classList.add("warn");
    note.textContent =
      "Mercado Pago aún no está activado en el servidor. Intenta nuevamente más tarde.";
    submitBtn.disabled = true;
    submitBtn.textContent = "Pago no disponible";
  }
}

export function renderShippingRates() {
  const listEl = document.getElementById("shipping-rates-list");
  const msgEl = document.getElementById("shipping-quote-msg");
  if (!listEl || !msgEl) return;

  if (!state.shippingRates.length) {
    listEl.innerHTML = "";
    return;
  }

  const insured = document.getElementById("co-insured").checked;
  listEl.innerHTML = state.shippingRates
    .map((q, idx) => {
      const selected =
        state.selectedRate &&
        state.selectedRate.carrier === q.carrier &&
        state.selectedRate.service === q.service;
      const insNote =
        insured && q.insurance_cost > 0
          ? ` · seguro ${fmtMXN(q.insurance_cost)} incl.`
          : "";
      return `
      <label class="rate-option ${selected ? "selected" : ""}">
        <input type="radio" name="shipping_rate" value="${idx}" ${selected ? "checked" : ""}>
        <div>
          <div class="rate-title">
            <span>${esc(q.carrier_name)} — ${esc(q.service_name)}</span>
            ${insured ? `<span class="insured-pill">Asegurado</span>` : ""}
          </div>
          <div class="rate-sub">Entrega estimada: ${esc(q.delivery_estimate || "2-5 días")}${insNote}</div>
        </div>
        <div class="rate-price">${fmtMXNHtml(q.total_price)}</div>
      </label>`;
    })
    .join("");
  msgEl.textContent = "Tarifas reales cotizadas en Envia.com según medidas y valor de tus obras.";
}

export async function quoteCheckoutShipping() {
  if (!state.config.envia_enabled || !state.cart.length) return;
  const addr = getSelectedAddress();
  const cp = addr ? String(addr.postal_code || "").replace(/\D/g, "") : "";
  const msgEl = document.getElementById("shipping-quote-msg");
  const listEl = document.getElementById("shipping-rates-list");
  if (cp.length !== 5) {
    if (msgEl) msgEl.textContent = "Agrega o selecciona una dirección con código postal de 5 dígitos para cotizar.";
    return;
  }
  const insured = document.getElementById("co-insured").checked;
  const key = `${[...state.cart].sort().join(",")}:${cp}:${insured}`;
  if (key === state.lastQuotedKey && state.shippingRates.length) {
    renderShippingRates();
    return;
  }

  msgEl.textContent = "Cotizando tarifas reales con Estafeta, FedEx, DHL y Paquetexpress…";
  listEl.innerHTML = "";
  try {
    const res = await api("/api/shipping/quote", {
      method: "POST",
      json: {
        artwork_ids: state.cart,
        postal_code: cp,
        insured,
      },
    });
    state.shippingRates = res.quotes || [];
    state.selectedRate = state.shippingRates[0] || null;
    state.lastQuotedKey = key;
    if (!state.shippingRates.length) {
      msgEl.textContent = "No encontramos tarifa automática para ese CP/tamaño. Verifica tu código postal o prueba otra dirección.";
    }
    renderShippingRates();
    renderCart();
  } catch (err) {
    state.shippingRates = [];
    state.selectedRate = null;
    msgEl.textContent = err.message;
    renderCart();
  }
}

export async function submitCheckout(e) {
  e.preventDefault();
  const errEl = document.getElementById("checkout-error");
  errEl.classList.add("hidden");

  if (!state.user) {
    state.postAuthAction = { type: "openCart" };
    hooks.showAuthGate("login");
    toast("Inicia sesión o crea tu cuenta verificada para comprar.", "info");
    return;
  }

  const addr = getSelectedAddress();
  if (!addr) {
    errEl.textContent = "Agrega o selecciona una dirección de envío antes de confirmar tu pedido.";
    errEl.classList.remove("hidden");
    return;
  }

  const paymentMethod = document.getElementById("co-payment").value;
  if (paymentMethod === MP_METHOD && state.config.envia_enabled && !state.selectedRate) {
    errEl.textContent = "Espera a que se cotice el envío o selecciona una paquetería antes de pagar con Mercado Pago.";
    errEl.classList.remove("hidden");
    return;
  }

  const acceptPolicy = Boolean(document.getElementById("co-accept-policy")?.checked);
  if (!acceptPolicy) {
    errEl.textContent = "Debes confirmar que aceptas la política de venta final (sin devoluciones una vez entregada la obra) antes de pagar.";
    errEl.classList.remove("hidden");
    return;
  }

  try {
    const shippingInsured = document.getElementById("co-insured")
      ? document.getElementById("co-insured").checked
      : true;

    const res = await api("/api/orders", {
      method: "POST",
      json: {
        artwork_ids: state.cart,
        address_id: addr.id,
        shipping_carrier: state.selectedRate ? state.selectedRate.carrier : "",
        shipping_service: state.selectedRate ? state.selectedRate.service : "",
        shipping_insured: shippingInsured,
        payment_method: paymentMethod,
        accept_no_returns: acceptPolicy,
        notes: document.getElementById("co-notes").value.trim(),
      },
    });
    state.cart = [];
    state.shippingRates = [];
    state.selectedRate = null;
    state.lastQuotedKey = "";
    saveCart();
    window.GalanPixels?.purchase(res.order);
    await loadArtworks();

    document.getElementById("cart-layout").classList.add("hidden");
    document.getElementById("cart-empty").classList.add("hidden");
    document.getElementById("success-order-code").textContent = res.order.order_code;
    document.getElementById("success-order-total").innerHTML = fmtMXNHtml(res.order.total_mxn);

    const mpBtn = document.getElementById("cart-success-mp-btn");
    const hintEl = document.getElementById("success-order-hint");
    if (res.checkout_url) {
      mpBtn.href = res.checkout_url;
      mpBtn.classList.remove("hidden");
      hintEl.textContent = "Redirigiendo a Mercado Pago para completar tu pago de forma segura…";
      toast(`Pedido ${res.order.order_code} creado. Redirigiendo a Mercado Pago…`, "success");
      setTimeout(() => {
        window.location.href = res.checkout_url;
      }, 700);
    } else {
      mpBtn.classList.add("hidden");
      hintEl.innerHTML =
        "Las obras quedaron reservadas. Puedes consultar el estado en <strong>Mis Pedidos</strong>.";
      toast(`Pedido ${res.order.order_code} registrado.`, "success");
    }

    document.getElementById("cart-success").classList.remove("hidden");
    document.getElementById("checkout-form").reset();
    updatePaymentMethodNote();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

export async function loadMyOrders() {
  const wrap = document.getElementById("my-orders-list");
  wrap.innerHTML = `<div class="muted">Cargando pedidos…</div>`;
  try {
    const res = await api("/api/orders/mine");
    const orders = res.orders || [];
    if (!orders.length) {
      wrap.innerHTML = `<div class="empty-state">Aún no has realizado pedidos.</div>`;
      return;
    }
    wrap.innerHTML = orders.map((o) => renderOrderCard(o, false)).join("");
  } catch (err) {
    wrap.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
  }
}

export function renderOrderCard(order, allowManage) {
  const statusOptions = ["pendiente", "confirmado", "enviado", "entregado", "cancelado"];
  const isMp = order.payment_provider === "mercadopago";
  const payLabel = {
    aprobado: "Pago aprobado",
    en_proceso: "Pago en proceso",
    pendiente: "Pago pendiente",
    rechazado: "Pago rechazado",
    cancelado: "Pago cancelado",
    reembolsado: "Reembolsado",
  }[order.payment_status] || order.payment_status || "Pendiente";

  const canPayMp =
    !allowManage &&
    order.status === "pendiente" &&
    (isMp || order.mp_checkout_url);

  const canGenerateLabel =
    allowManage &&
    (!order.label_url || order.label_status === "cancelada") &&
    order.status !== "cancelado" &&
    order.shipping_carrier &&
    order.shipping_service &&
    order.dest_postal_code &&
    state.config.envia_enabled;

  const hasActiveLabel = Boolean(order.label_url && order.label_status !== "cancelada");

  return `
    <div class="order-card">
      <div class="order-card-head">
        <div>
          <span class="order-code">${esc(order.order_code)}</span>
          <span class="status-badge ${esc(order.status)}">${esc(order.status)}</span>
          ${
            isMp
              ? `<span class="payment-pill ${esc(order.payment_status || "pendiente")}">MP · ${esc(payLabel)}</span>`
              : ""
          }
          ${
            order.shipping_service_name
              ? `<span class="payment-pill">${esc(order.shipping_service_name)}${order.shipping_insured ? " · Asegurado" : ""}</span>`
              : ""
          }
        </div>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
          <strong>${fmtMXNHtml(order.total_mxn)}</strong>
          ${
            canPayMp
              ? `<button class="btn btn-gold btn-sm" data-pay-mp="${order.id}">Pagar en Mercado Pago</button>`
              : ""
          }
          ${
            allowManage && isMp && (order.mp_preference_id || order.mp_payment_id)
              ? `<button class="btn btn-outline btn-sm" data-sync-order="${esc(order.mp_preference_id || "")}" data-sync-mp="${esc(order.mp_payment_id || "")}" data-sync-code="${esc(order.order_code)}">Verificar MP</button>`
              : ""
          }
          ${
            canGenerateLabel
              ? `<button class="btn btn-gold btn-sm" data-gen-label="${order.id}" data-gen-code="${esc(order.order_code)}">Generar guía PDF</button>`
              : ""
          }
          ${
            allowManage
              ? `<select class="toolbar-input" style="width:auto;padding:6px 10px" data-order-status="${order.id}">
                  ${statusOptions.map((s) => `<option value="${esc(s)}" ${s === order.status ? "selected" : ""}>${esc(s)}</option>`).join("")}
                 </select>`
              : ""
          }
        </div>
      </div>
      <div class="order-items-mini">
        ${order.items
          .map(
            (it) => `<div class="order-item-row">
              <span>${esc(it.title)} <span class="muted">(${esc(it.dimensions)})</span></span>
              <span class="order-item-right">
                <strong>${fmtMXNHtml(it.price_mxn)}</strong>
                ${
                  allowManage && it.artwork_id
                    ? `<button type="button" class="btn btn-outline btn-xs" data-cert-art="${it.artwork_id}" data-cert-order="${order.id}" title="Descargar certificado PDF para este pedido">Certificado PDF</button>`
                    : ""
                }
              </span>
            </div>`
          )
          .join("")}
      </div>
      <div class="order-card-foot">
        <span><strong>${esc(order.customer_name)}</strong> · ${esc(order.customer_phone)} · ${esc(order.shipping_address)}</span>
        <span>${esc(order.payment_method)}${(order.mp_payment_id || order.mp_preference_id) ? ` · MP #${esc(order.mp_payment_id || order.mp_preference_id)}` : ""} · ${esc(order.created_at)}${order.delivered_at ? ` · Entregado: ${esc(order.delivered_at)} UTC` : ""}</span>
      </div>
      ${
        order.tracking_number || hasActiveLabel || order.label_status === "cancelada"
          ? `<div class="tracking-row">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                <span>📦 Guía: <strong>${esc(order.tracking_number || "Generada")}</strong></span>
                ${order.label_status === "cancelada" ? `<span class="label-cancelled-badge">Guía cancelada (saldo devuelto a Envia)</span>` : ""}
              </div>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                ${allowManage && order.tracking_number && hasActiveLabel && order.status !== "cancelado" ? `<button type="button" class="btn btn-outline btn-sm" data-sync-track="${order.id}">Sincronizar rastreo</button>` : ""}
                ${order.track_url && hasActiveLabel ? `<a class="btn btn-outline btn-sm" href="${esc(safeUrl(order.track_url))}" target="_blank" rel="noopener noreferrer">Rastrear envío</a>` : ""}
                ${allowManage && hasActiveLabel ? `<a class="btn btn-gold btn-sm" href="${esc(safeUrl(order.label_url))}" target="_blank" rel="noopener noreferrer">Descargar guía PDF</a>` : ""}
                ${allowManage && hasActiveLabel ? `<button class="btn btn-danger btn-sm" data-cancel-label="${order.id}" data-cancel-code="${esc(order.order_code)}">Cancelar guía</button>` : ""}
              </div>
             </div>`
          : ""
      }
      ${
        allowManage && order.label_error
          ? `<div class="label-error-banner">⚠ Envia.com: ${esc(order.label_error)}</div>`
          : ""
      }
      ${renderOrderClaimSection(order, allowManage)}
    </div>`;
}

export function claimStatusLabel(st) {
  return {
    en_revision: "En revisión",
    en_tramite_seguro: "En trámite con seguro",
    resuelto: "Resuelto",
    rechazado: "Rechazado",
  }[st] || st || "En revisión";
}

export function renderOrderClaimSection(order, allowManage) {
  if (order.claim) {
    const c = order.claim;
    const photosHtml = (c.photos || [])
      .map(
        (p, i) => `
        <div class="claim-photo-card">
          <a href="${esc(safeUrl(p.url))}" target="_blank" rel="noopener noreferrer" title="Abrir evidencia ${i + 1}">
            <img src="${esc(safeUrl(p.url))}" alt="Evidencia ${i + 1}" loading="lazy">
          </a>
          ${
            allowManage
              ? `<a class="btn btn-outline btn-xs" href="${esc(safeUrl(p.url))}?download=1">Descargar</a>`
              : ""
          }
        </div>`
      )
      .join("");

    const manageHtml = allowManage
      ? `<div class="claim-manage-controls">
          <select class="toolbar-input" style="width:auto;padding:6px 10px" data-claim-status="${order.id}">
            ${["en_revision", "en_tramite_seguro", "resuelto", "rechazado"]
              .map((s) => `<option value="${s}" ${s === c.status ? "selected" : ""}>${claimStatusLabel(s)}</option>`)
              .join("")}
          </select>
          <input type="text" class="toolbar-input" data-claim-notes="${order.id}" maxlength="1000" value="${esc(c.admin_notes || "")}" placeholder="Respuesta o seguimiento para el cliente…">
          <button type="button" class="btn btn-gold btn-sm" data-save-claim="${order.id}">Guardar reporte</button>
        </div>`
      : c.admin_notes
        ? `<div class="claim-admin-note"><strong>Respuesta de la galería:</strong> ${esc(c.admin_notes)}</div>`
        : "";

    return `
      <div class="claim-box">
        <div class="claim-box-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <strong>Reporte de daño en envío</strong>
            <span class="claim-status-badge ${esc(c.status)}">${esc(claimStatusLabel(c.status))}</span>
          </div>
          <span class="muted" style="font-size:11.5px">${esc(c.created_at || "")}</span>
        </div>
        <p class="claim-desc">${esc(c.description)}</p>
        <div class="claim-photos-grid">${photosHtml}</div>
        ${manageHtml}
      </div>`;
  }

  if (!allowManage && order.can_report_damage) {
    return `
      <div class="claim-action-row">
        <span class="muted" style="font-size:12px">¿Tu cuadro llegó dañado? Tienes 48h desde la entrega para reportarlo con el seguro.</span>
        <button type="button" class="btn btn-outline btn-sm" data-open-claim="${order.id}" data-claim-code="${esc(order.order_code)}">Reportar daño en envío</button>
      </div>`;
  }

  if (!allowManage && order.claim_window_expired && order.status === "entregado") {
    return `<div class="claim-action-row"><span class="muted" style="font-size:11.5px">Plazo de 48h para reporte de daño finalizado.</span></div>`;
  }

  return "";
}

export function compressClaimPhotoClient(file) {
  return new Promise((resolve) => {
    if (!file || !file.type || !file.type.startsWith("image/")) {
      resolve(file);
      return;
    }
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      const maxSide = 1400;
      let w = img.naturalWidth || img.width;
      let h = img.naturalHeight || img.height;
      if (w > maxSide || h > maxSide) {
        const ratio = maxSide / Math.max(w, h);
        w = Math.max(1, Math.round(w * ratio));
        h = Math.max(1, Math.round(h * ratio));
      }
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#141210";
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(img, 0, 0, w, h);
      canvas.toBlob(
        (blob) => {
          if (!blob) {
            resolve(file);
            return;
          }
          const cleanName = (file.name || "evidencia").replace(/\.[^.]+$/, "") + ".jpg";
          resolve(new File([blob], cleanName, { type: "image/jpeg" }));
        },
        "image/jpeg",
        0.78
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(file);
    };
    img.src = url;
  });
}

export function openDamageClaimModal(orderId, orderCode) {
  document.getElementById("damage-claim-form").reset();
  document.getElementById("dc-order-id").value = String(orderId);
  document.getElementById("dc-order-code").textContent = orderCode || `#${orderId}`;
  document.getElementById("dc-error").classList.add("hidden");
  document.getElementById("dc-upload-status").classList.add("hidden");
  const prev = document.getElementById("dc-previews");
  prev.innerHTML = "";
  prev.classList.add("hidden");
  document.getElementById("dc-submit-btn").disabled = false;
  document.getElementById("dc-cancel-btn").disabled = false;
  openModal("damage-claim-modal");
}
