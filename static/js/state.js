/** Estado reactivo central de la aplicación, persistencia local del carrito y utilidades de formato/UI. */

export const hooks = {
  setModalZoom: null,
  showAuthGate: null,
  switchView: null,
  syncArtworkUrl: null,
  onArtworkModalClosed: null,
};

export const MP_METHOD = "Mercado Pago (Tarjeta / SPEI / MSI / OXXO)";

export const state = {
  config: {
    gallery_name: "Galería Galán",
    gallery_tagline: "Cuadros Originales, Pinturas al Óleo y Colección en Línea",
    require_login: false,
    shipping_flat_mxn: 0,
    shipping_insured_default: true,
    auto_generate_label: true,
    categories: [],
    mercadopago_enabled: false,
    mercadopago_sandbox: true,
    email_verification_enabled: false,
    require_email_verification: false,
    envia_enabled: false,
    artist: {
      name: "Humberto Batista Galán",
      subtitle: "",
      location: "",
      quote: "",
      bio: "",
      photo_url: "",
    },
    social: {
      facebook: "https://www.facebook.com/profile.php?id=100058661873718",
      tiktok: "https://www.tiktok.com/@galan.arte",
      youtube: "https://www.youtube.com/@galanarte",
    },
  },
  shippingRates: [],
  selectedRate: null,
  lastQuotedKey: "",
  csrfToken: typeof document !== "undefined" ? (document.body?.dataset?.csrfToken || "") : "",
  pendingVerifyEmail: "",
  resendTimer: null,
  resendCountdown: 0,
  forgotIdentifier: "",
  forgotTimer: null,
  forgotCountdown: 0,
  pendingEmailChange: "",
  pendingRecoveryCodes: [],
  pendingTotpUser: null,
  postAuthAction: null,
  modalZoom: 1,
  lbZoom: 1,
  user: null,
  artworks: [],
  roomName: "Todas las Salas",
  roomIndex: 0,
  wall: "obsidian",
  cart: loadCart(),
  detailArtwork: null,
  detailVisualMode: "original",
  artworkReturnView: "gallery",
  artworkReturnPath: "/galeria",
  activeView: "gallery",
  manageTab: "overview",
  manageArtSubtab: "active",
  trashedArtworks: [],
  pendingDelete: null,
  manageUsers: [],
  manageOrders: [],
  manageCategories: [],
  managePromos: [],
  marketingSubtab: "cards",
  marketingCardSide: "front",
  marketingSelectedQrIds: [],
  marketingInitialized: false,
  cropFile: null,
  cropImage: null,
  cropObjectUrl: "",
  cropCorners: null,
  cropDragIdx: -1,
  cropDetectSeq: 0,
  addresses: [],
  selectedAddressId: null,
  selectingAddressForCart: false,
  editingUserId: null,
};

export function loadCart() {
  try {
    const raw = localStorage.getItem("galan_cart");
    const parsed = JSON.parse(raw || "[]");
    return Array.isArray(parsed) ? parsed.filter((x) => Number.isInteger(x)) : [];
  } catch {
    return [];
  }
}

export function saveCart() {
  localStorage.setItem("galan_cart", JSON.stringify(state.cart));
  updateCartBadge();
}

export function updateCartBadge() {
  const validIds = state.artworks.length
    ? state.cart.filter((id) => state.artworks.some((a) => a.id === id && a.status === "disponible"))
    : state.cart;
  if (state.artworks.length && validIds.length !== state.cart.length) {
    state.cart = validIds;
    localStorage.setItem("galan_cart", JSON.stringify(state.cart));
  }
  const badge = document.getElementById("cart-count");
  badge.textContent = String(state.cart.length);
  badge.classList.toggle("hidden", state.cart.length === 0);
}

export function fmtMXN(value) {
  return new Intl.NumberFormat("es-MX", {
    style: "currency",
    currency: "MXN",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Number(value || 0));
}

export function fmtMXNHtml(value) {
  const formatted = fmtMXN(value);
  const dotIdx = formatted.lastIndexOf(".");
  if (dotIdx === -1) return esc(formatted);
  const whole = formatted.slice(0, dotIdx);
  const cents = formatted.slice(dotIdx + 1);
  return `${esc(whole)}<sup class="price-cents">${esc(cents)}</sup>`;
}

export function statusLabel(status) {
  return {
    disponible: "Disponible",
    reservada: "Reservada",
    vendida: "Vendida",
    exhibicion: "Solo exhibición",
  }[status] || status;
}

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function safeUrl(raw) {
  const val = String(raw ?? "").trim();
  if (!val) return "#";
  if (val.startsWith("/") && !val.startsWith("//")) return val;
  try {
    const parsed = new URL(val);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
  } catch {
    return "#";
  }
  return "#";
}

export function toast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s ease";
    setTimeout(() => el.remove(), 260);
  }, 3200);
}

export function isManager() {
  return state.user && (state.user.role === "admin" || state.user.role === "owner");
}

export function isAdmin() {
  return state.user && state.user.role === "admin";
}

export function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

export function closeModal(id, opts = {}) {
  const el = document.getElementById(id);
  if (!el) return;
  const wasOpen = !el.classList.contains("hidden");
  el.classList.add("hidden");
  if (id === "artwork-modal" && wasOpen) {
    hooks.setModalZoom?.(1);
    state.detailArtwork = null;
    if (!opts.skipHistory) {
      hooks.onArtworkModalClosed?.();
    }
  }
}
