/** Gestión del carrito de compras de página completa y libreta de direcciones de envío del coleccionista. */

import { closeModal, esc, fmtMXN, fmtMXNHtml, hooks, openModal, saveCart, state, toast } from "./state.js";
import { api } from "./api.js";
import { renderCatalog, renderVirtualRoom, syncOpenDetailModalButtons } from "./gallery.js";
import { quoteCheckoutShipping } from "./checkout.js";

export function getSelectedAddress() {
  if (!state.addresses.length) return null;
  if (state.selectedAddressId) {
    const found = state.addresses.find((a) => a.id === state.selectedAddressId);
    if (found) return found;
  }
  return state.addresses.find((a) => a.is_default) || state.addresses[0] || null;
}

export async function loadAddresses() {
  if (!state.user) {
    state.addresses = [];
    state.selectedAddressId = null;
    return;
  }
  try {
    const res = await api("/api/addresses");
    state.addresses = res.addresses || [];
    if (state.selectedAddressId && !state.addresses.some((a) => a.id === state.selectedAddressId)) {
      state.selectedAddressId = null;
    }
    if (!state.selectedAddressId && state.addresses.length) {
      const def = state.addresses.find((a) => a.is_default) || state.addresses[0];
      state.selectedAddressId = def.id;
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

export function renderAddressesView() {
  const banner = document.getElementById("addresses-cart-banner");
  if (banner) banner.classList.toggle("hidden", !state.selectingAddressForCart);

  const wrap = document.getElementById("addresses-list");
  if (!wrap) return;
  if (!state.addresses.length) {
    wrap.innerHTML = `<div class="empty-state" style="grid-column: 1 / -1">
      <p style="margin:0 0 12px">Aún no tienes direcciones guardadas.</p>
      <button type="button" class="btn btn-gold btn-sm" data-open-new-addr="1">+ Agregar tu primera dirección</button>
    </div>`;
    return;
  }

  const active = getSelectedAddress();
  wrap.innerHTML = state.addresses
    .map((a) => {
      const isSelected = active && active.id === a.id;
      return `
      <article class="address-card ${isSelected ? "is-selected" : ""}">
        <div class="address-card-body">
          <div class="address-badges">
            <span class="address-label-badge">${esc(a.label)}</span>
            ${a.is_default ? `<span class="address-default-badge">Principal</span>` : ""}
            ${state.selectingAddressForCart && isSelected ? `<span class="status-badge disponible">Seleccionada</span>` : ""}
          </div>
          <strong>${esc(a.recipient_name)}</strong>
          <div class="muted" style="font-size:12px">${esc(a.phone)}</div>
          <p>${esc(a.formatted_address)}</p>
          ${a.references_note ? `<p class="muted" style="font-size:12px">Ref: ${esc(a.references_note)}</p>` : ""}
        </div>
        <div class="address-actions">
          ${
            state.selectingAddressForCart
              ? `<button type="button" class="btn btn-gold btn-sm" data-use-addr="${a.id}">${isSelected ? "Usar esta dirección" : "Elegir para envío"}</button>`
              : (!a.is_default ? `<button type="button" class="btn btn-outline btn-sm" data-default-addr="${a.id}">Hacer principal</button>` : "")
          }
          <button type="button" class="btn btn-outline btn-sm" data-edit-addr="${a.id}">Editar</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-addr="${a.id}">Eliminar</button>
        </div>
      </article>`;
    })
    .join("");
}

export function openAddressForm(addr = null) {
  document.getElementById("addr-error").classList.add("hidden");
  document.getElementById("address-form").reset();
  document.getElementById("addr-district-list").innerHTML = "";
  document.getElementById("addr-id").value = addr ? addr.id : "";
  document.getElementById("addr-form-heading").textContent = addr ? "Editar dirección" : "Agregar dirección";
  document.getElementById("addr-label").value = addr ? addr.label : "Casa";
  document.getElementById("addr-recipient").value = addr ? addr.recipient_name : (state.user?.full_name || "");
  document.getElementById("addr-phone").value = addr ? addr.phone : "";
  document.getElementById("addr-cp").value = addr ? addr.postal_code : "";
  document.getElementById("addr-district").value = addr ? addr.district : "";
  document.getElementById("addr-street").value = addr ? addr.street : "";
  document.getElementById("addr-number").value = addr ? addr.number : "";
  document.getElementById("addr-city").value = addr ? addr.city : "";
  document.getElementById("addr-state").value = addr ? addr.state : "";
  document.getElementById("addr-references").value = addr ? (addr.references_note || "") : "";
  document.getElementById("addr-default").checked = addr ? Boolean(addr.is_default) : (state.addresses.length === 0);
  openModal("address-form-modal");
}

export async function lookupAddressZip(cp) {
  const clean = String(cp || "").replace(/\D/g, "");
  if (clean.length !== 5) return;
  try {
    const info = await api(`/api/shipping/zipcode/${clean}`);
    document.getElementById("addr-city").value = info.city || "";
    document.getElementById("addr-state").value = info.state_code || "";
    const dl = document.getElementById("addr-district-list");
    dl.innerHTML = (info.suburbs || []).map((s) => `<option value="${esc(s)}"></option>`).join("");
    const distInput = document.getElementById("addr-district");
    if (!distInput.value && info.suburbs && info.suburbs.length) {
      distInput.value = info.suburbs[0];
    }
  } catch {
    // ignore lookup error; user can type city/state manually
  }
}

export async function saveAddressForm(e) {
  e.preventDefault();
  const errEl = document.getElementById("addr-error");
  errEl.classList.add("hidden");

  const id = document.getElementById("addr-id").value;
  const payload = {
    label: document.getElementById("addr-label").value.trim() || "Casa",
    recipient_name: document.getElementById("addr-recipient").value.trim(),
    phone: document.getElementById("addr-phone").value.trim(),
    postal_code: document.getElementById("addr-cp").value.replace(/\D/g, "").slice(0, 5),
    district: document.getElementById("addr-district").value.trim(),
    street: document.getElementById("addr-street").value.trim(),
    number: document.getElementById("addr-number").value.trim(),
    city: document.getElementById("addr-city").value.trim(),
    state: document.getElementById("addr-state").value.trim().toUpperCase(),
    references_note: document.getElementById("addr-references").value.trim(),
    is_default: document.getElementById("addr-default").checked,
  };

  try {
    const res = id
      ? await api(`/api/addresses/${id}`, { method: "PUT", json: payload })
      : await api("/api/addresses", { method: "POST", json: payload });
    state.addresses = res.addresses || [];
    const saved = res.address;
    if (
      saved &&
      (state.activeView === "cart" ||
        state.selectingAddressForCart ||
        !state.selectedAddressId ||
        state.selectedAddressId === saved.id)
    ) {
      state.selectedAddressId = saved.id;
      state.lastQuotedKey = "";
      state.shippingRates = [];
      state.selectedRate = null;
    }
    closeModal("address-form-modal");
    toast(id ? "Dirección actualizada." : "Dirección guardada.", "success");

    if (state.activeView === "cart") {
      renderCart();
      if (state.config.envia_enabled && state.cart.length && getSelectedAddress()) {
        quoteCheckoutShipping();
      }
    } else if (state.selectingAddressForCart) {
      state.selectingAddressForCart = false;
      hooks.switchView("cart");
    } else {
      renderAddressesView();
    }
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

export function addToCart(artworkId) {
  const art = state.artworks.find((a) => a.id === artworkId);
  if (!art) {
    toast("Esta obra no está disponible.", "error");
    return;
  }
  if (art.status !== "disponible") {
    toast("Esta obra no está disponible.", "error");
    return;
  }
  if (!state.user) {
    state.postAuthAction = { type: "addToCart", artworkId };
    hooks.showAuthGate("login");
    toast("Inicia sesión para agregar obras al carrito.", "info");
    return;
  }
  if (state.cart.includes(artworkId)) {
    openCart();
    return;
  }
  state.cart.push(artworkId);
  state.lastQuotedKey = "";
  state.shippingRates = [];
  state.selectedRate = null;
  saveCart();
  window.GalanPixels?.addToCart(art);
  toast(`“${art.title}” agregada al carrito.`, "success");
  renderVirtualRoom();
  renderCatalog();
  syncOpenDetailModalButtons();
}

export function removeFromCart(artworkId) {
  state.cart = state.cart.filter((id) => id !== artworkId);
  state.lastQuotedKey = "";
  state.shippingRates = [];
  state.selectedRate = null;
  saveCart();
  renderCart();
  renderVirtualRoom();
  renderCatalog();
  syncOpenDetailModalButtons();
  if (state.cart.length && state.config.envia_enabled && getSelectedAddress()) {
    quoteCheckoutShipping();
  }
}

export function openCart() {
  if (!state.user) {
    state.postAuthAction = { type: "openCart" };
    hooks.showAuthGate("login");
    toast("Inicia sesión para ver tu carrito y comprar.", "info");
    return;
  }
  const items = state.cart.map((id) => state.artworks.find((a) => a.id === id)).filter(Boolean);
  if (items.length) {
    const total = items.reduce((s, it) => s + Number(it.price_mxn || 0), 0);
    window.GalanPixels?.initiateCheckout(items, total);
  }
  hooks.switchView("cart");
}

export function renderCart() {
  const emptyEl = document.getElementById("cart-empty");
  const layoutEl = document.getElementById("cart-layout");
  const successEl = document.getElementById("cart-success");
  const itemsEl = document.getElementById("cart-items");
  const selected = state.cart
    .map((id) => state.artworks.find((a) => a.id === id))
    .filter(Boolean);

  if (!successEl.classList.contains("hidden")) {
    emptyEl.classList.add("hidden");
    layoutEl.classList.add("hidden");
    return;
  }

  if (!selected.length) {
    emptyEl.classList.remove("hidden");
    layoutEl.classList.add("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  layoutEl.classList.remove("hidden");

  itemsEl.innerHTML = selected
    .map(
      (art) => `
      <div class="cart-item">
        <img src="${art.thumb_url}" alt="${esc(art.title)}" loading="lazy" decoding="async" width="96" height="78">
        <div>
          <h4>${esc(art.title)}</h4>
          <p>${esc(art.dimensions)} · ${esc(art.technique)}</p>
          <div class="cart-item-price">${fmtMXNHtml(art.price_mxn)}</div>
        </div>
        <button class="btn btn-ghost btn-sm" data-remove-cart="${art.id}">Quitar</button>
      </div>`
    )
    .join("");

  // Render saved address summary inside cart
  const addr = getSelectedAddress();
  const addrEmptyEl = document.getElementById("cart-address-empty");
  const addrSelEl = document.getElementById("cart-address-selected");
  if (addr) {
    addrEmptyEl.classList.add("hidden");
    addrSelEl.classList.remove("hidden");
    document.getElementById("cart-addr-badges").innerHTML =
      `<span class="address-label-badge">${esc(addr.label)}</span>` +
      (addr.is_default ? `<span class="address-default-badge">Principal</span>` : "");
    document.getElementById("cart-addr-recipient").textContent = addr.recipient_name;
    document.getElementById("cart-addr-phone").textContent = addr.phone;
    document.getElementById("cart-addr-text").textContent = addr.formatted_address;
    const refsEl = document.getElementById("cart-addr-refs");
    refsEl.textContent = addr.references_note ? `Ref: ${addr.references_note}` : "";
    refsEl.classList.toggle("hidden", !addr.references_note);
  } else {
    addrEmptyEl.classList.remove("hidden");
    addrSelEl.classList.add("hidden");
  }

  const subtotal = selected.reduce((sum, a) => sum + Number(a.price_mxn), 0);
  const quoteBox = document.getElementById("shipping-quote-box");
  if (quoteBox) {
    quoteBox.classList.toggle("hidden", !state.config.envia_enabled || !addr);
    const insCheck = document.getElementById("co-insured");
    if (insCheck && !quoteBox.dataset.inited) {
      insCheck.checked = Boolean(state.config.shipping_insured_default !== false);
      quoteBox.dataset.inited = "1";
    }
  }
  document.getElementById("cart-subtotal").innerHTML = fmtMXNHtml(subtotal);
  if (state.selectedRate && addr) {
    const activeShipping = Number(state.selectedRate.total_price);
    document.getElementById("cart-shipping").innerHTML =
      `${fmtMXNHtml(activeShipping)} (${esc(state.selectedRate.carrier_name)})`;
    document.getElementById("cart-total").innerHTML = fmtMXNHtml(subtotal + activeShipping);
  } else if (!addr) {
    document.getElementById("cart-shipping").textContent = "Por cotizar (agrega una dirección)";
    document.getElementById("cart-total").innerHTML = `${fmtMXNHtml(subtotal)} (+ envío)`;
  } else if (state.config.envia_enabled) {
    document.getElementById("cart-shipping").textContent = "Cotizando envío…";
    document.getElementById("cart-total").innerHTML = `${fmtMXNHtml(subtotal)} (+ envío)`;
  } else {
    document.getElementById("cart-shipping").textContent = "Por acordar";
    document.getElementById("cart-total").innerHTML = fmtMXNHtml(subtotal);
  }
}
