/** Punto de entrada ES6: autenticación, 2FA, Mi Cuenta, enrutador de vistas, eventos globales y arranque init(). */

import "./pixels.js";
import { closeModal, esc, hooks, isAdmin, isManager, openModal, state, toast, updateCartBadge } from "./state.js";
import { api } from "./api.js";
import { applyBranding, bindZoomStage, closeFullscreenZoom, fillCategorySelects, getRoomArtworks, loadArtworks, openArtworkDetail, openFullscreenZoom, renderArtistIntro, renderCatalog, renderRoomTabs, renderVirtualRoom, setDetailVisualMode, setLbZoom, setModalZoom, stepDetailModal, stepRoom, syncOpenDetailModalButtons, toggleFavorite } from "./gallery.js";
import { addToCart, getSelectedAddress, loadAddresses, lookupAddressZip, openAddressForm, openCart, removeFromCart, renderAddressesView, renderCart, saveAddressForm } from "./cart.js";
import { compressClaimPhotoClient, handleMercadoPagoReturn, loadMyOrders, openDamageClaimModal, quoteCheckoutShipping, renderShippingRates, submitCheckout, updatePaymentMethodNote } from "./checkout.js";
import { FULL_CROP_CORNERS, bindCropCanvasEvents, confirmPendingDelete, deleteArtwork, downloadCertificatePdf, handleCropFileSelected, loadManageOrders, loadManagePromos, loadManageTrash, loadManageView, openArtworkForm, openConfirmDeleteModal, openUserForm, renderCropCanvas, renderManageArtworks, renderManageCategories, renderManagePromos, renderMarketingCardPreview, renderMarketingQrList, renderMarketingStandPreview, restoreArtwork, runAutoCropDetection, saveArtworkForm, saveSettings, saveUserForm, setMarketingCardSide, submitBusinessCardPdf, submitDisplayStandPdf, submitQrSheetPdf, switchArtSubtab, switchManageTab, switchMarketingSubtab, updateArtworkFinalPricePreview } from "./admin.js";

export function showAuthGate(defaultTab = "login") {
  const gate = document.getElementById("auth-gate");
  const appShell = document.getElementById("app-shell");
  const closeBtn = document.getElementById("auth-close-btn");
  const backBtn = document.getElementById("auth-back-btn");
  const canOverlay = !state.config.require_login;

  gate.classList.remove("hidden");
  gate.classList.toggle("is-overlay", canOverlay);
  if (canOverlay) {
    appShell.classList.remove("hidden");
    closeBtn.classList.remove("hidden");
    backBtn.classList.add("hidden");
  } else {
    appShell.classList.add("hidden");
    closeBtn.classList.add("hidden");
    backBtn.classList.add("hidden");
  }

  document.getElementById("auth-eyebrow").textContent = state.config.require_login
    ? "EXPOSICIÓN PRIVADA"
    : "ACCESO DE COLECCIONISTA";
  const regNote = document.getElementById("reg-email-note");
  const regBtn = document.getElementById("register-submit-btn");
  const needsOtp = Boolean(state.config.require_email_verification);
  if (regNote && regBtn) {
    regBtn.textContent = needsOtp ? "Enviar código de verificación" : "Crear cuenta de coleccionista";
    if (!needsOtp || state.config.email_verification_enabled) {
      regNote.classList.add("hidden");
    } else {
      regNote.textContent = "El envío de códigos por correo aún no está activado en el servidor (falta configurar SMTP o RESEND_API_KEY en .env).";
      regNote.classList.remove("hidden");
    }
  }
  setAuthTab(defaultTab);
}

export function hideAuthGate() {
  const gate = document.getElementById("auth-gate");
  gate.classList.add("hidden");
  gate.classList.remove("is-overlay");
}

export async function completeAuthFlow(welcomeMessage) {
  const action = state.postAuthAction;
  state.postAuthAction = null;
  const wasFullGate = document.getElementById("app-shell").classList.contains("hidden");

  syncAuthUI();
  hideAuthGate();
  document.getElementById("app-shell").classList.remove("hidden");

  await loadArtworks();
  syncOpenDetailModalButtons();

  if (wasFullGate) {
    switchView(state.activeView || "gallery");
  }
  if (action) {
    if (action.type === "addToCart" && action.artworkId) {
      addToCart(action.artworkId);
    } else if (action.type === "openCart") {
      openCart();
    } else if (action.type === "view" && action.viewName) {
      switchView(action.viewName);
    }
  }
  if (welcomeMessage) toast(welcomeMessage, "success");
}

export function hideAuthPanels() {
  [
    "login-form",
    "register-form",
    "verify-form",
    "forgot-request-form",
    "forgot-confirm-form",
    "totp-verify-form",
    "totp-setup-form",
    "totp-recovery-panel",
  ].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
}

export function setAuthTab(mode) {
  document.querySelectorAll(".auth-tab").forEach((t) => t.classList.toggle("active", t.dataset.authTab === mode));
  hideAuthPanels();
  document.getElementById("login-form").classList.toggle("hidden", mode !== "login");
  document.getElementById("register-form").classList.toggle("hidden", mode !== "register");
}

export function showTotpVerifyStep(accountLabel) {
  document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
  hideAuthPanels();
  document.getElementById("totp-verify-label").textContent = accountLabel || "";
  document.getElementById("totp-verify-code").value = "";
  document.getElementById("totp-verify-error").classList.add("hidden");
  document.getElementById("totp-verify-form").classList.remove("hidden");
  document.getElementById("totp-verify-code").focus();
}

export function showTotpSetupStep(qrDataUri, manualSecret, accountLabel) {
  document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
  hideAuthPanels();
  document.getElementById("totp-setup-label").textContent = accountLabel || "";
  document.getElementById("totp-setup-qr").src = qrDataUri || "";
  document.getElementById("totp-setup-secret").textContent = manualSecret || "";
  document.getElementById("totp-setup-code").value = "";
  document.getElementById("totp-setup-error").classList.add("hidden");
  document.getElementById("totp-setup-form").classList.remove("hidden");
  document.getElementById("totp-setup-code").focus();
}

export function showRecoveryCodesPanel(codes) {
  document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
  hideAuthPanels();
  state.pendingRecoveryCodes = Array.isArray(codes) ? codes : [];
  const grid = document.getElementById("totp-recovery-grid");
  grid.innerHTML = state.pendingRecoveryCodes
    .map((c) => `<div class="recovery-code-item">${esc(c)}</div>`)
    .join("");
  document.getElementById("totp-recovery-panel").classList.remove("hidden");
}

export function showForgotRequest() {
  document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
  document.getElementById("login-form").classList.add("hidden");
  document.getElementById("register-form").classList.add("hidden");
  document.getElementById("verify-form").classList.add("hidden");
  document.getElementById("forgot-confirm-form").classList.add("hidden");
  document.getElementById("forgot-req-error").classList.add("hidden");
  const loginId = document.getElementById("login-identifier").value.trim();
  const forgotInp = document.getElementById("forgot-identifier");
  if (loginId && !forgotInp.value) forgotInp.value = loginId;
  document.getElementById("forgot-request-form").classList.remove("hidden");
  forgotInp.focus();
}

export function showForgotConfirm(identifier, cooldownSeconds = 60) {
  state.forgotIdentifier = identifier;
  document.getElementById("forgot-id-display").textContent = identifier;
  document.getElementById("forgot-code").value = "";
  document.getElementById("forgot-new-password").value = "";
  document.getElementById("forgot-confirm-password").value = "";
  document.getElementById("forgot-confirm-error").classList.add("hidden");
  document.getElementById("forgot-request-form").classList.add("hidden");
  document.getElementById("forgot-confirm-form").classList.remove("hidden");
  startForgotCooldown(cooldownSeconds);
  document.getElementById("forgot-code").focus();
}

export function startForgotCooldown(seconds) {
  if (state.forgotTimer) clearInterval(state.forgotTimer);
  state.forgotCountdown = Math.max(0, Number(seconds || 0));
  const btn = document.getElementById("forgot-resend-btn");
  const render = () => {
    if (state.forgotCountdown > 0) {
      btn.disabled = true;
      btn.textContent = `Reenviar (${state.forgotCountdown}s)`;
    } else {
      btn.disabled = false;
      btn.textContent = "Reenviar código";
      if (state.forgotTimer) {
        clearInterval(state.forgotTimer);
        state.forgotTimer = null;
      }
    }
  };
  render();
  if (state.forgotCountdown > 0) {
    state.forgotTimer = setInterval(() => {
      state.forgotCountdown -= 1;
      render();
    }, 1000);
  }
}

export function showVerifyStep(email, cooldownSeconds = 60) {
  state.pendingVerifyEmail = email;
  document.getElementById("verify-email-display").textContent = email;
  document.getElementById("verify-code").value = "";
  document.getElementById("verify-error").classList.add("hidden");
  document.getElementById("login-form").classList.add("hidden");
  document.getElementById("register-form").classList.add("hidden");
  document.getElementById("verify-form").classList.remove("hidden");
  startResendCooldown(cooldownSeconds);
  document.getElementById("verify-code").focus();
}

export function startResendCooldown(seconds) {
  if (state.resendTimer) clearInterval(state.resendTimer);
  state.resendCountdown = Math.max(0, Number(seconds || 0));
  const btn = document.getElementById("verify-resend-btn");
  const render = () => {
    if (state.resendCountdown > 0) {
      btn.disabled = true;
      btn.textContent = `Reenviar (${state.resendCountdown}s)`;
    } else {
      btn.disabled = false;
      btn.textContent = "Reenviar código";
      if (state.resendTimer) {
        clearInterval(state.resendTimer);
        state.resendTimer = null;
      }
    }
  };
  render();
  if (state.resendCountdown > 0) {
    state.resendTimer = setInterval(() => {
      state.resendCountdown -= 1;
      render();
    }, 1000);
  }
}

export function showAppShell() {
  hideAuthGate();
  document.getElementById("app-shell").classList.remove("hidden");
}

export function syncAuthUI() {
  const userPill = document.getElementById("user-pill");
  const logoutBtn = document.getElementById("logout-btn");
  const loginOpenBtn = document.getElementById("login-open-btn");
  const registerOpenBtn = document.getElementById("register-open-btn");
  const accountOpenBtn = document.getElementById("account-open-btn");
  const manageBtn = document.getElementById("nav-manage-btn");
  const ordersBtn = document.getElementById("nav-orders-btn");
  const addressesBtn = document.getElementById("nav-addresses-btn");
  const usersTab = document.getElementById("manage-users-tab");

  if (state.user) {
    userPill.classList.remove("hidden");
    document.getElementById("user-name").textContent = state.user.full_name;
    document.getElementById("user-role-badge").textContent = state.user.role_label;
    if (accountOpenBtn) accountOpenBtn.classList.remove("hidden");
    logoutBtn.classList.remove("hidden");
    loginOpenBtn.classList.add("hidden");
    if (registerOpenBtn) registerOpenBtn.classList.add("hidden");
    ordersBtn.classList.remove("hidden");
    if (addressesBtn) addressesBtn.classList.remove("hidden");
    manageBtn.classList.toggle("hidden", !isManager());
    usersTab.classList.toggle("hidden", !isAdmin());
  } else {
    userPill.classList.add("hidden");
    if (accountOpenBtn) accountOpenBtn.classList.add("hidden");
    logoutBtn.classList.add("hidden");
    loginOpenBtn.classList.remove("hidden");
    if (registerOpenBtn) registerOpenBtn.classList.remove("hidden");
    ordersBtn.classList.add("hidden");
    if (addressesBtn) addressesBtn.classList.add("hidden");
    manageBtn.classList.add("hidden");
    usersTab.classList.add("hidden");
  }
  updateCartBadge();
}

export function renderAccountView() {
  if (!state.user) return;
  document.getElementById("account-summary-name").textContent = state.user.full_name;
  document.getElementById("account-summary-username").textContent = state.user.username;
  document.getElementById("account-summary-email").textContent = state.user.email;
  document.getElementById("account-summary-role").textContent = state.user.role_label;

  document.getElementById("acc-full-name").value = state.user.full_name;
  const accMkt = document.getElementById("acc-marketing-optin");
  if (accMkt) accMkt.checked = Boolean(state.user.marketing_opt_in);
  document.getElementById("acc-profile-error").classList.add("hidden");
  document.getElementById("acc-email-error").classList.add("hidden");
  document.getElementById("acc-email-verify-error").classList.add("hidden");
  document.getElementById("acc-password-error").classList.add("hidden");

  const showVerify = Boolean(state.pendingEmailChange);
  document.getElementById("account-email-form").classList.toggle("hidden", showVerify);
  document.getElementById("account-email-verify-form").classList.toggle("hidden", !showVerify);
  if (showVerify) {
    document.getElementById("acc-email-verify-display").textContent = state.pendingEmailChange;
  }
  loadAccount2faStatus();
}

export async function loadAccount2faStatus() {
  if (!state.user) return;
  try {
    const info = await api("/api/account/2fa");
    const badge = document.getElementById("acc-2fa-badge");
    const desc = document.getElementById("acc-2fa-desc");
    const enBox = document.getElementById("acc-2fa-enabled-box");
    const disBox = document.getElementById("acc-2fa-disabled-box");
    const disWrap = document.getElementById("acc-2fa-disable-wrap");
    const setupForm = document.getElementById("acc-2fa-setup-form");
    if (setupForm) setupForm.classList.add("hidden");

    if (info.totp_enabled) {
      badge.className = "status-badge disponible";
      badge.textContent = info.totp_required ? "Activo · Obligatorio" : "Activo";
      desc.textContent = info.totp_required
        ? "Tu cuenta de administración/dueño está protegida con Authenticator obligatorio."
        : "Tu cuenta está protegida con verificación en 2 pasos (Authenticator).";
      enBox.classList.remove("hidden");
      disBox.classList.add("hidden");
      disWrap.classList.toggle("hidden", Boolean(info.totp_required));
      document.getElementById("acc-2fa-remaining").textContent = String(info.recovery_codes_remaining || 0);
    } else {
      badge.className = "status-badge reservada";
      badge.textContent = "Desactivado";
      desc.textContent = "Protege tu cuenta con Google Authenticator, Microsoft Authenticator o Authy.";
      enBox.classList.add("hidden");
      disBox.classList.remove("hidden");
    }
  } catch {
    // ignore
  }
}

const VIEW_TO_PATH = {
  gallery: "/galeria",
  catalog: "/catalogo",
  cart: "/carrito",
  account: "/cuenta",
  orders: "/pedidos",
  addresses: "/direcciones",
  manage: "/admin",
};

const PATH_TO_VIEW = {
  "/": "gallery",
  "/galeria": "gallery",
  "/catalogo": "catalog",
  "/carrito": "cart",
  "/cuenta": "account",
  "/pedidos": "orders",
  "/direcciones": "addresses",
  "/admin": "manage",
};

function normalizePath(pathname) {
  const clean = String(pathname || "/").replace(/\/+$/, "");
  return clean || "/";
}

function parseRouteFromPath(pathname) {
  const clean = normalizePath(pathname);
  const artMatch = clean.match(/^\/obra\/([^/]+)$/);
  if (artMatch) {
    let ref = artMatch[1];
    try {
      ref = decodeURIComponent(ref);
    } catch {
      // ignore malformed percent encoding
    }
    return { type: "artwork", ref };
  }
  return { type: "view", viewName: PATH_TO_VIEW[clean] || "gallery" };
}

function findArtworkByRef(ref) {
  const raw = String(ref || "").trim();
  if (!raw) return null;
  if (/^\d+$/.test(raw)) {
    const id = Number(raw);
    const byId = state.artworks.find((a) => a.id === id);
    if (byId) return byId;
  }
  return state.artworks.find((a) => a.slug === raw) || null;
}

function artworkUrlPath(art) {
  return `/obra/${art.slug || art.id}`;
}

function restoreDefaultTitle() {
  const name = state.config.gallery_name || "Galería Galán";
  document.title = `${name} · Galán Arte | Cuadros Originales al Óleo`;
}

function navigateToPath(path, { replace = false, stateData = {} } = {}) {
  if (!window.history || typeof window.history.pushState !== "function") return;
  const target = normalizePath(path);
  const current = normalizePath(window.location.pathname);
  if (current === target && !window.location.search) {
    if (replace) {
      window.history.replaceState(stateData, "", target);
    }
    return;
  }
  if (replace) {
    window.history.replaceState(stateData, "", target);
  } else {
    window.history.pushState(stateData, "", target);
  }
}

export function syncArtworkUrl(art, { replace = false } = {}) {
  if (!art) return;
  navigateToPath(artworkUrlPath(art), {
    replace,
    stateData: { view: state.artworkReturnView || state.activeView || "gallery", artworkId: art.id },
  });
}

export function onArtworkModalClosed() {
  if (!normalizePath(window.location.pathname).startsWith("/obra/")) return;
  const targetView = state.artworkReturnView || state.activeView || "gallery";
  const retPath = state.artworkReturnPath && !normalizePath(state.artworkReturnPath).startsWith("/obra/")
    ? state.artworkReturnPath
    : (VIEW_TO_PATH[targetView] || "/galeria");
  navigateToPath(retPath, { replace: false, stateData: { view: targetView } });
  restoreDefaultTitle();
}

export function applyRouteFromLocation({ fromPopstate = false, isInitial = false } = {}) {
  const route = parseRouteFromPath(window.location.pathname);
  if (route.type === "artwork") {
    if (isInitial || !document.querySelector(".view.active")) {
      switchView("gallery", { skipHistory: true });
      state.artworkReturnView = "gallery";
      state.artworkReturnPath = "/galeria";
    }
    const initSlug = (document.body.dataset.initialSlug || "").trim();
    const matched = findArtworkByRef(route.ref) || (isInitial && initSlug ? findArtworkByRef(initSlug) : null);
    if (matched) {
      openArtworkDetail(matched.id, false, { skipHistory: true });
    } else {
      closeModal("artwork-modal", { skipHistory: true });
      switchView("gallery", { skipHistory: fromPopstate, replace: true });
    }
    return;
  }

  closeFullscreenZoom();
  closeModal("artwork-modal", { skipHistory: true });
  const keepRoot = isInitial && normalizePath(window.location.pathname) === "/";
  switchView(route.viewName, {
    skipHistory: fromPopstate,
    replace: isInitial,
    preserveRoot: keepRoot,
  });
}

export function switchView(viewName, navOpts = {}) {
  if (viewName === "manage" && !isManager()) {
    if (!state.user) {
      if (!document.querySelector(".view.active")) {
        document.getElementById("view-gallery").classList.add("active");
        renderVirtualRoom();
      }
      state.postAuthAction = { type: "view", viewName: "manage" };
      showAuthGate("login");
      return;
    }
    viewName = "gallery";
  }
  if (["orders", "addresses", "account", "cart"].includes(viewName) && !state.user) {
    if (!document.querySelector(".view.active")) {
      document.getElementById("view-gallery").classList.add("active");
      renderVirtualRoom();
    }
    state.postAuthAction = viewName === "cart" ? { type: "openCart" } : { type: "view", viewName };
    showAuthGate("login");
    return;
  }
  const artModal = document.getElementById("artwork-modal");
  if (artModal && !artModal.classList.contains("hidden")) {
    closeModal("artwork-modal", { skipHistory: true });
  }
  if (viewName !== "addresses") {
    state.selectingAddressForCart = false;
  }
  state.activeView = viewName;
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  document.getElementById(`view-${viewName}`).classList.add("active");
  document.querySelectorAll(".topbar-nav .nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.nav === viewName);
  });
  const cartOpenBtn = document.getElementById("cart-open-btn");
  if (cartOpenBtn) cartOpenBtn.classList.toggle("active", viewName === "cart");
  const accountOpenBtn = document.getElementById("account-open-btn");
  if (accountOpenBtn) accountOpenBtn.classList.toggle("active", viewName === "account");

  if (!navOpts.skipHistory) {
    const keepRoot = Boolean(navOpts.preserveRoot && normalizePath(window.location.pathname) === "/");
    const targetPath = keepRoot ? "/" : (VIEW_TO_PATH[viewName] || "/galeria");
    navigateToPath(targetPath, { replace: Boolean(navOpts.replace), stateData: { view: viewName } });
    restoreDefaultTitle();
  }

  if (viewName === "gallery") renderVirtualRoom();
  if (viewName === "catalog") renderCatalog();
  if (viewName === "orders") loadMyOrders();
  if (viewName === "addresses") {
    const banner = document.getElementById("addresses-cart-banner");
    if (banner) banner.classList.toggle("hidden", !state.selectingAddressForCart);
    loadAddresses().then(renderAddressesView).catch(() => {});
  }
  if (viewName === "cart") {
    document.getElementById("cart-success").classList.add("hidden");
    document.getElementById("cart-success-mp-btn").classList.add("hidden");
    document.getElementById("checkout-error").classList.add("hidden");
    updatePaymentMethodNote();
    renderCart();
    loadAddresses().then(() => {
      renderCart();
      if (state.config.envia_enabled && state.cart.length && getSelectedAddress()) {
        quoteCheckoutShipping();
      }
    }).catch(() => {});
  }
  if (viewName === "manage") loadManageView();
  if (viewName === "account") renderAccountView();
  if (typeof window.scrollTo === "function" && window.scrollY > 0) {
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

export function bindEvents() {
  // Auth tabs & back to public gallery
  document.querySelectorAll(".auth-tab").forEach((tab) => {
    tab.addEventListener("click", () => setAuthTab(tab.dataset.authTab));
  });
  document.getElementById("auth-back-btn").addEventListener("click", async () => {
    state.postAuthAction = null;
    if (!state.artworks.length) {
      await loadArtworks().catch(() => {});
    }
    hideAuthGate();
    document.getElementById("app-shell").classList.remove("hidden");
  });
  document.getElementById("auth-close-btn").addEventListener("click", () => {
    if (state.config.require_login) return;
    state.postAuthAction = null;
    hideAuthGate();
  });
  document.getElementById("auth-gate").addEventListener("click", (e) => {
    if (e.target.id === "auth-gate" && !state.config.require_login) {
      state.postAuthAction = null;
      hideAuthGate();
    }
  });

  // Login
  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("login-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        json: {
          identifier: document.getElementById("login-identifier").value.trim(),
          password: document.getElementById("login-password").value,
        },
      });
      if (res.totp_required) {
        showTotpVerifyStep(res.account_label);
        return;
      }
      if (res.totp_setup_required) {
        showTotpSetupStep(res.qr_data_uri, res.manual_secret, res.account_label);
        return;
      }
      state.user = res.user;
      await completeAuthFlow(`Bienvenido, ${state.user.full_name}.`);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  // 2FA TOTP login verify
  document.getElementById("totp-verify-back-btn").addEventListener("click", () => setAuthTab("login"));
  document.getElementById("totp-setup-back-btn").addEventListener("click", () => setAuthTab("login"));
  document.getElementById("totp-setup-code").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6);
  });
  document.getElementById("acc-2fa-enable-code").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6);
  });
  document.getElementById("totp-copy-secret-btn").addEventListener("click", async () => {
    const secret = document.getElementById("totp-setup-secret").textContent.trim();
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret.replace(/\s+/g, ""));
      toast("Clave manual copiada.", "success");
    } catch {
      toast("Copia la clave manualmente.", "info");
    }
  });
  document.getElementById("totp-copy-recovery-btn").addEventListener("click", async () => {
    if (!state.pendingRecoveryCodes.length) return;
    try {
      await navigator.clipboard.writeText(state.pendingRecoveryCodes.join("\n"));
      toast("Códigos de respaldo copiados.", "success");
    } catch {
      toast("Copia los códigos manualmente.", "info");
    }
  });
  document.getElementById("totp-recovery-done-btn").addEventListener("click", async () => {
    const u = state.pendingTotpUser;
    state.pendingTotpUser = null;
    state.pendingRecoveryCodes = [];
    if (u) {
      state.user = u;
      await completeAuthFlow(`2FA activado. ¡Bienvenido, ${u.full_name}!`);
    } else {
      setAuthTab("login");
    }
  });
  document.getElementById("totp-verify-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("totp-verify-error");
    const btn = document.getElementById("totp-verify-btn");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Verificando…";
    try {
      const res = await api("/api/auth/2fa/verify", {
        method: "POST",
        json: { code: document.getElementById("totp-verify-code").value.trim() },
      });
      state.user = res.user;
      const msg = res.used_recovery_code
        ? `Sesión iniciada con código de respaldo. Bienvenido, ${state.user.full_name}.`
        : `Bienvenido, ${state.user.full_name}.`;
      await completeAuthFlow(msg);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Verificar y entrar";
    }
  });
  document.getElementById("totp-setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("totp-setup-error");
    const btn = document.getElementById("totp-setup-btn");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Activando…";
    try {
      const res = await api("/api/auth/2fa/setup-confirm", {
        method: "POST",
        json: { code: document.getElementById("totp-setup-code").value.trim() },
      });
      state.pendingTotpUser = res.user;
      toast("2FA activado. Guarda tus códigos de respaldo.", "success");
      showRecoveryCodesPanel(res.recovery_codes || []);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Activar 2FA y entrar";
    }
  });

  // Mi Cuenta 2FA management
  document.getElementById("acc-2fa-start-btn").addEventListener("click", async () => {
    try {
      const res = await api("/api/account/2fa/setup", { method: "POST" });
      document.getElementById("acc-2fa-qr").src = res.qr_data_uri || "";
      document.getElementById("acc-2fa-secret").textContent = res.manual_secret || "";
      document.getElementById("acc-2fa-enable-error").classList.add("hidden");
      document.getElementById("acc-2fa-setup-form").classList.remove("hidden");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("acc-2fa-setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-2fa-enable-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/account/2fa/enable", {
        method: "POST",
        json: {
          current_password: document.getElementById("acc-2fa-enable-pw").value,
          code: document.getElementById("acc-2fa-enable-code").value.trim(),
        },
      });
      state.user = res.user;
      document.getElementById("acc-2fa-setup-form").reset();
      await loadAccount2faStatus();
      const codes = res.recovery_codes || [];
      const grid = document.getElementById("acc-2fa-codes-grid");
      grid.innerHTML = codes.map((c) => `<div class="recovery-code-item">${esc(c)}</div>`).join("");
      grid.dataset.raw = codes.join("\n");
      document.getElementById("acc-2fa-new-codes-box").classList.remove("hidden");
      toast("2FA activado en tu cuenta.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });
  document.getElementById("acc-2fa-regen-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-2fa-regen-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/account/2fa/recovery", {
        method: "POST",
        json: { current_password: document.getElementById("acc-2fa-regen-pw").value },
      });
      document.getElementById("acc-2fa-regen-form").reset();
      const codes = res.recovery_codes || [];
      const grid = document.getElementById("acc-2fa-codes-grid");
      grid.innerHTML = codes.map((c) => `<div class="recovery-code-item">${esc(c)}</div>`).join("");
      grid.dataset.raw = codes.join("\n");
      document.getElementById("acc-2fa-new-codes-box").classList.remove("hidden");
      document.getElementById("acc-2fa-remaining").textContent = String(codes.length);
      toast("Nuevos códigos de respaldo generados.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });
  document.getElementById("acc-2fa-copy-codes-btn").addEventListener("click", async () => {
    const raw = document.getElementById("acc-2fa-codes-grid").dataset.raw || "";
    if (!raw) return;
    try {
      await navigator.clipboard.writeText(raw);
      toast("Códigos copiados.", "success");
    } catch {
      toast("Copia los códigos manualmente.", "info");
    }
  });
  document.getElementById("acc-2fa-disable-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-2fa-dis-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/account/2fa/disable", {
        method: "POST",
        json: {
          current_password: document.getElementById("acc-2fa-dis-pw").value,
          code: document.getElementById("acc-2fa-dis-code").value.trim(),
        },
      });
      state.user = res.user;
      document.getElementById("acc-2fa-disable-form").reset();
      document.getElementById("acc-2fa-new-codes-box").classList.add("hidden");
      await loadAccount2faStatus();
      toast("2FA desactivado.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  // Register Step 1: send verification code by email
  document.getElementById("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("register-error");
    const btn = document.getElementById("register-submit-btn");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Enviando código…";
    try {
      const email = document.getElementById("reg-email").value.trim();
      const res = await api("/api/auth/register", {
        method: "POST",
        json: {
          full_name: document.getElementById("reg-name").value.trim(),
          username: document.getElementById("reg-username").value.trim(),
          email,
          password: document.getElementById("reg-password").value,
          accept_terms: Boolean(document.getElementById("reg-accept-terms").checked),
          marketing_opt_in: Boolean(document.getElementById("reg-marketing-optin").checked),
        },
      });
      if (res.verification_required) {
        toast("Te enviamos un código de 6 dígitos a tu correo.", "success");
        showVerifyStep(res.email || email, res.cooldown_seconds || 60);
      } else if (res.authenticated && res.user) {
        state.user = res.user;
        window.GalanPixels?.completeRegistration();
        await completeAuthFlow("¡Cuenta creada correctamente!");
      }
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = state.config.require_email_verification
        ? "Enviar código de verificación"
        : "Crear cuenta de coleccionista";
    }
  });

  // Register Step 2: verify 6-digit OTP code
  document.getElementById("verify-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("verify-error");
    const btn = document.getElementById("verify-submit-btn");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Verificando…";
    try {
      const res = await api("/api/auth/register/verify", {
        method: "POST",
        json: {
          email: state.pendingVerifyEmail,
          code: document.getElementById("verify-code").value.trim(),
        },
      });
      state.user = res.user;
      state.pendingVerifyEmail = "";
      window.GalanPixels?.completeRegistration();
      await completeAuthFlow("¡Correo verificado! Tu cuenta está activa.");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Verificar y crear cuenta";
    }
  });

  document.getElementById("verify-resend-btn").addEventListener("click", async () => {
    const errEl = document.getElementById("verify-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/auth/register/resend", {
        method: "POST",
        json: { email: state.pendingVerifyEmail },
      });
      startResendCooldown(res.cooldown_seconds || 60);
      toast("Enviamos un nuevo código a tu correo.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
      if (err.status === 429) {
        startResendCooldown(30);
      }
    }
  });

  document.getElementById("verify-change-btn").addEventListener("click", () => {
    setAuthTab("register");
  });

  // Only digits inside OTP field
  document.getElementById("verify-code").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6);
  });
  document.getElementById("forgot-code").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6);
  });
  document.getElementById("acc-email-code").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 6);
  });

  // Forgot password flow
  document.getElementById("forgot-open-btn").addEventListener("click", showForgotRequest);
  document.getElementById("forgot-back-login-btn").addEventListener("click", () => setAuthTab("login"));
  document.getElementById("forgot-change-id-btn").addEventListener("click", showForgotRequest);

  document.getElementById("forgot-request-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("forgot-req-error");
    const btn = document.getElementById("forgot-req-btn");
    errEl.classList.add("hidden");
    const identifier = document.getElementById("forgot-identifier").value.trim();
    btn.disabled = true;
    btn.textContent = "Enviando código…";
    try {
      const res = await api("/api/auth/password-reset/request", {
        method: "POST",
        json: { identifier },
      });
      toast(res.message || "Revisa tu correo para el código de recuperación.", "success");
      showForgotConfirm(identifier, res.cooldown_seconds || 60);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Enviar código de recuperación";
    }
  });

  document.getElementById("forgot-resend-btn").addEventListener("click", async () => {
    const errEl = document.getElementById("forgot-confirm-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/auth/password-reset/request", {
        method: "POST",
        json: { identifier: state.forgotIdentifier },
      });
      startForgotCooldown(res.cooldown_seconds || 60);
      toast("Enviamos un nuevo código si existe una cuenta asociada.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
      if (err.status === 429) startForgotCooldown(30);
    }
  });

  document.getElementById("forgot-confirm-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("forgot-confirm-error");
    const btn = document.getElementById("forgot-confirm-btn");
    errEl.classList.add("hidden");
    const code = document.getElementById("forgot-code").value.trim();
    const newPassword = document.getElementById("forgot-new-password").value;
    const confirmPassword = document.getElementById("forgot-confirm-password").value;
    if (newPassword !== confirmPassword) {
      errEl.textContent = "Las contraseñas no coinciden.";
      errEl.classList.remove("hidden");
      return;
    }
    btn.disabled = true;
    btn.textContent = "Actualizando…";
    try {
      const res = await api("/api/auth/password-reset/confirm", {
        method: "POST",
        json: {
          identifier: state.forgotIdentifier,
          code,
          new_password: newPassword,
        },
      });
      state.forgotIdentifier = "";
      if (res.totp_required) {
        toast("Contraseña actualizada. Ingresa tu código de verificación 2FA.", "success");
        showTotpVerifyStep(res.account_label);
        return;
      }
      if (res.totp_setup_required) {
        toast("Contraseña actualizada. Configura tu verificación en 2 pasos.", "success");
        showTotpSetupStep(res.qr_data_uri, res.manual_secret, res.account_label);
        return;
      }
      state.user = res.user;
      await completeAuthFlow("Contraseña actualizada. ¡Bienvenido de nuevo!");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Restablecer contraseña";
    }
  });

  // Mi Cuenta forms
  document.getElementById("account-open-btn").addEventListener("click", () => {
    if (state.user) {
      switchView("account");
    } else {
      state.postAuthAction = { type: "view", viewName: "account" };
      showAuthGate("login");
    }
  });
  document.getElementById("user-pill").addEventListener("click", () => {
    if (state.user) switchView("account");
  });
  document.getElementById("acc-marketing-optin")?.addEventListener("change", async (e) => {
    if (!state.user) return;
    const checkbox = e.target;
    const desired = Boolean(checkbox.checked);
    checkbox.disabled = true;
    try {
      const res = await api("/api/account/profile", {
        method: "PATCH",
        json: { marketing_opt_in: desired },
      });
      state.user = res.user;
      toast(
        desired
          ? "Suscripción a promociones activada."
          : "Suscripción a promociones desactivada.",
        "success"
      );
    } catch (err) {
      checkbox.checked = !desired;
      toast(err.message, "error");
    } finally {
      checkbox.disabled = false;
    }
  });

  document.getElementById("account-profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-profile-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/account/profile", {
        method: "PATCH",
        json: {
          full_name: document.getElementById("acc-full-name").value.trim(),
          marketing_opt_in: Boolean(document.getElementById("acc-marketing-optin")?.checked),
        },
      });
      state.user = res.user;
      syncAuthUI();
      renderAccountView();
      toast("Perfil y preferencias actualizados.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("account-email-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-email-error");
    const btn = document.getElementById("acc-email-btn");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Enviando código…";
    try {
      const newEmail = document.getElementById("acc-new-email").value.trim();
      const res = await api("/api/account/email/request", {
        method: "POST",
        json: {
          new_email: newEmail,
          current_password: document.getElementById("acc-email-password").value,
        },
      });
      if (res.verification_required) {
        state.pendingEmailChange = res.new_email || newEmail;
        document.getElementById("acc-email-code").value = "";
        document.getElementById("acc-email-password").value = "";
        renderAccountView();
        toast("Te enviamos un código de 6 dígitos al nuevo correo.", "success");
        document.getElementById("acc-email-code").focus();
      } else if (res.user) {
        state.user = res.user;
        document.getElementById("account-email-form").reset();
        renderAccountView();
        toast("Correo actualizado correctamente.", "success");
      }
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Enviar código al nuevo correo";
    }
  });

  document.getElementById("account-email-verify-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-email-verify-error");
    errEl.classList.add("hidden");
    try {
      const res = await api("/api/account/email/confirm", {
        method: "POST",
        json: { code: document.getElementById("acc-email-code").value.trim() },
      });
      state.user = res.user;
      state.pendingEmailChange = "";
      document.getElementById("account-email-form").reset();
      renderAccountView();
      toast("Correo electrónico actualizado y verificado.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("acc-email-cancel-btn").addEventListener("click", () => {
    state.pendingEmailChange = "";
    document.getElementById("acc-email-code").value = "";
    renderAccountView();
  });

  document.getElementById("account-password-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("acc-password-error");
    errEl.classList.add("hidden");
    try {
      await api("/api/account/password", {
        method: "POST",
        json: {
          current_password: document.getElementById("acc-cur-password").value,
          new_password: document.getElementById("acc-new-password").value,
          confirm_password: document.getElementById("acc-confirm-password").value,
        },
      });
      document.getElementById("account-password-form").reset();
      toast("Contraseña actualizada correctamente.", "success");
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  // Logout & Login button
  document.getElementById("logout-btn").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    state.user = null;
    state.addresses = [];
    state.selectedAddressId = null;
    state.selectingAddressForCart = false;
    state.shippingRates = [];
    state.selectedRate = null;
    state.lastQuotedKey = "";
    state.pendingEmailChange = "";
    state.forgotIdentifier = "";
    syncAuthUI();
    if (state.config.require_login) {
      state.artworks = [];
      showAuthGate("login");
    } else {
      switchView("gallery");
    }
    toast("Sesión cerrada.");
  });
  document.getElementById("login-open-btn").addEventListener("click", () => showAuthGate("login"));
  document.getElementById("register-open-btn")?.addEventListener("click", () => showAuthGate("register"));

  // Navigation
  document.addEventListener("click", (e) => {
    const navBtn = e.target.closest("[data-nav]");
    if (navBtn) {
      switchView(navBtn.dataset.nav);
      return;
    }
    const closeBtn = e.target.closest("[data-close-modal]");
    if (closeBtn) {
      closeModal(closeBtn.dataset.closeModal);
      return;
    }
    const roomTab = e.target.closest("[data-room]");
    if (roomTab) {
      state.roomName = roomTab.dataset.room;
      state.roomIndex = 0;
      renderRoomTabs();
      renderVirtualRoom();
      return;
    }
    const thumb = e.target.closest("[data-thumb-idx]");
    if (thumb) {
      state.roomIndex = Number(thumb.dataset.thumbIdx);
      renderVirtualRoom();
      return;
    }
    const favBtn = e.target.closest("[data-fav-art]");
    if (favBtn) {
      e.stopPropagation();
      toggleFavorite(Number(favBtn.dataset.favArt));
      return;
    }
    const openArt = e.target.closest("[data-open-art]");
    if (openArt) {
      openArtworkDetail(Number(openArt.dataset.openArt));
      return;
    }
    const addBtn = e.target.closest("[data-add-cart]");
    if (addBtn) {
      addToCart(Number(addBtn.dataset.addCart));
      return;
    }
    const remBtn = e.target.closest("[data-remove-cart]");
    if (remBtn) {
      removeFromCart(Number(remBtn.dataset.removeCart));
      return;
    }
    const certArt = e.target.closest("[data-cert-art]");
    if (certArt) {
      downloadCertificatePdf(
        Number(certArt.dataset.certArt),
        certArt.dataset.certOrder ? Number(certArt.dataset.certOrder) : null,
        certArt
      );
      return;
    }
    const editArt = e.target.closest("[data-edit-art]");
    if (editArt) {
      const art = state.artworks.find((a) => a.id === Number(editArt.dataset.editArt));
      if (art) openArtworkForm(art);
      return;
    }
    const artSubtab = e.target.closest("[data-art-subtab]");
    if (artSubtab) {
      switchArtSubtab(artSubtab.dataset.artSubtab);
      if (artSubtab.dataset.artSubtab === "trash") loadManageTrash();
      return;
    }
    const delArt = e.target.closest("[data-del-art]");
    if (delArt) {
      deleteArtwork(Number(delArt.dataset.delArt));
      return;
    }
    const restoreArtBtn = e.target.closest("[data-restore-art]");
    if (restoreArtBtn) {
      restoreArtwork(Number(restoreArtBtn.dataset.restoreArt));
      return;
    }
    const permDelBtn = e.target.closest("[data-perm-del-art]");
    if (permDelBtn) {
      openConfirmDeleteModal(Number(permDelBtn.dataset.permDelArt), "permanent");
      return;
    }
    const openNewAddr = e.target.closest("[data-open-new-addr]");
    if (openNewAddr) {
      openAddressForm(null);
      return;
    }
    const useAddr = e.target.closest("[data-use-addr]");
    if (useAddr) {
      state.selectedAddressId = Number(useAddr.dataset.useAddr);
      state.lastQuotedKey = "";
      state.shippingRates = [];
      state.selectedRate = null;
      state.selectingAddressForCart = false;
      switchView("cart");
      return;
    }
    const defAddr = e.target.closest("[data-default-addr]");
    if (defAddr) {
      api(`/api/addresses/${defAddr.dataset.defaultAddr}/default`, { method: "POST" })
        .then((res) => {
          state.addresses = res.addresses || [];
          state.selectedAddressId = Number(defAddr.dataset.defaultAddr);
          renderAddressesView();
          toast("Dirección principal actualizada.", "success");
        })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const editAddr = e.target.closest("[data-edit-addr]");
    if (editAddr) {
      const a = state.addresses.find((x) => x.id === Number(editAddr.dataset.editAddr));
      if (a) openAddressForm(a);
      return;
    }
    const delAddr = e.target.closest("[data-del-addr]");
    if (delAddr) {
      const aid = Number(delAddr.dataset.delAddr);
      if (!confirm("¿Seguro que deseas eliminar esta dirección?")) return;
      api(`/api/addresses/${aid}`, { method: "DELETE" })
        .then((res) => {
          state.addresses = res.addresses || [];
          if (state.selectedAddressId === aid) {
            const def = state.addresses.find((x) => x.is_default) || state.addresses[0] || null;
            state.selectedAddressId = def ? def.id : null;
            state.lastQuotedKey = "";
            state.shippingRates = [];
            state.selectedRate = null;
          }
          renderAddressesView();
          toast("Dirección eliminada.", "success");
        })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const editUser = e.target.closest("[data-edit-user]");
    if (editUser) {
      const u = state.manageUsers.find((x) => x.id === Number(editUser.dataset.editUser));
      if (u) openUserForm(u);
      return;
    }
    const payMpBtn = e.target.closest("[data-pay-mp]");
    if (payMpBtn) {
      api(`/api/orders/${payMpBtn.dataset.payMp}/mercadopago/checkout`, { method: "POST" })
        .then((res) => {
          if (res.checkout_url) {
            window.location.href = res.checkout_url;
          }
        })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const syncMpBtn = e.target.closest("[data-sync-code]");
    if (syncMpBtn) {
      api("/api/payments/mercadopago/sync", {
        method: "POST",
        json: {
          mp_order_id: syncMpBtn.dataset.syncOrder || "",
          payment_id: syncMpBtn.dataset.syncMp || "",
          order_code: syncMpBtn.dataset.syncCode || "",
        },
      })
        .then(async (res) => {
          toast(`Estado verificado en Mercado Pago: ${res.mp_status}`, "success");
          await loadArtworks();
          await loadManageOrders();
        })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const cancelLabelBtn = e.target.closest("[data-cancel-label]");
    if (cancelLabelBtn) {
      const oid = cancelLabelBtn.dataset.cancelLabel;
      const code = cancelLabelBtn.dataset.cancelCode;
      if (!confirm(`¿Cancelar la guía de Envia.com del pedido ${code}? Solo funciona si el paquete aún no ha sido escaneado por la paquetería.`)) {
        return;
      }
      cancelLabelBtn.disabled = true;
      cancelLabelBtn.textContent = "Cancelando…";
      api(`/api/manage/orders/${oid}/cancel-label`, { method: "POST" })
        .then(async () => {
          toast("Guía cancelada en Envia.com (saldo devuelto a tu cuenta).", "success");
          await loadManageOrders();
        })
        .catch(async (err) => {
          toast(err.message, "error");
          await loadManageOrders();
        });
      return;
    }
    const delCatBtn = e.target.closest("[data-del-cat]");
    if (delCatBtn) {
      const cid = delCatBtn.dataset.delCat;
      const cname = delCatBtn.dataset.delCatName;
      if (!confirm(`¿Eliminar la categoría “${cname}”?`)) return;
      api(`/api/manage/categories/${cid}`, { method: "DELETE" })
        .then(async (res) => {
          state.manageCategories = res.categories || [];
          state.config.categories = state.manageCategories.map((c) => c.name);
          fillCategorySelects();
          renderRoomTabs();
          renderManageCategories();
          toast(`Categoría “${cname}” eliminada.`, "success");
        })
        .catch((err) => toast(err.message, "error"));
      return;
    }
    const genLabelBtn = e.target.closest("[data-gen-label]");
    if (genLabelBtn) {
      const oid = genLabelBtn.dataset.genLabel;
      const code = genLabelBtn.dataset.genCode;
      if (!confirm(`¿Generar guía PDF real en Envia.com para el pedido ${code}? Esto usará saldo de tu cuenta de Envia.com.`)) {
        return;
      }
      genLabelBtn.disabled = true;
      genLabelBtn.textContent = "Generando…";
      api(`/api/manage/orders/${oid}/generate-label`, { method: "POST" })
        .then(async (res) => {
          toast(`Guía generada: ${res.order.tracking_number}`, "success");
          await loadArtworks();
          await loadManageOrders();
        })
        .catch((err) => {
          toast(err.message, "error");
          genLabelBtn.disabled = false;
          genLabelBtn.textContent = "Generar guía PDF";
        });
      return;
    }
  });

  // Wall finish switcher
  document.querySelectorAll(".wall-swatch").forEach((sw) => {
    sw.addEventListener("click", () => {
      state.wall = sw.dataset.wall;
      document.getElementById("virtual-room").dataset.wall = state.wall;
      document.querySelectorAll(".wall-swatch").forEach((x) => x.classList.toggle("active", x === sw));
    });
  });

  // Virtual room arrows & actions
  document.getElementById("room-prev").addEventListener("click", () => stepRoom(-1));
  document.getElementById("room-next").addEventListener("click", () => stepRoom(1));
  document.getElementById("exhibit-frame").addEventListener("click", () => {
    const art = getRoomArtworks()[state.roomIndex];
    if (art) openArtworkDetail(art.id);
  });
  document.getElementById("exhibit-inspect-btn").addEventListener("click", () => {
    const art = getRoomArtworks()[state.roomIndex];
    if (art) openArtworkDetail(art.id);
  });
  document.getElementById("exhibit-add-btn").addEventListener("click", () => {
    const art = getRoomArtworks()[state.roomIndex];
    if (art) addToCart(art.id);
  });
  document.getElementById("exhibit-fav-btn").addEventListener("click", () => {
    const art = getRoomArtworks()[state.roomIndex];
    if (art) toggleFavorite(art.id);
  });

  // Keyboard navigation in virtual gallery & artwork lightbox
  document.addEventListener("keydown", (e) => {
    const lbOpen = !document.getElementById("zoom-lightbox").classList.contains("hidden");
    const detailOpen = !document.getElementById("artwork-modal").classList.contains("hidden");
    const anyOtherModalOpen =
      !document.getElementById("artwork-form-modal").classList.contains("hidden") ||
      !document.getElementById("user-form-modal").classList.contains("hidden") ||
      !document.getElementById("address-form-modal").classList.contains("hidden");
    if (e.key === "Escape") {
      if (lbOpen) {
        closeFullscreenZoom();
        return;
      }
      const authGateEl = document.getElementById("auth-gate");
      if (authGateEl.classList.contains("is-overlay") && !authGateEl.classList.contains("hidden")) {
        state.postAuthAction = null;
        hideAuthGate();
        return;
      }
      closeModal("artwork-modal");
      closeModal("artwork-form-modal");
      closeModal("user-form-modal");
      closeModal("address-form-modal");
      return;
    }
    if (lbOpen) return;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (detailOpen) {
      if (e.key === "ArrowLeft") stepDetailModal(-1);
      if (e.key === "ArrowRight") stepDetailModal(1);
      return;
    }
    if (anyOtherModalOpen || state.activeView !== "gallery") return;
    if (e.key === "ArrowLeft") stepRoom(-1);
    if (e.key === "ArrowRight") stepRoom(1);
  });

  // Catalog filters
  ["catalog-search", "catalog-category", "catalog-status", "catalog-sort"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderCatalog);
    document.getElementById(id).addEventListener("change", renderCatalog);
  });

  // Detail modal visual modes & actions
  document.querySelectorAll(".mode-tab").forEach((t) => {
    t.addEventListener("click", () => setDetailVisualMode(t.dataset.visualMode));
  });
  document.getElementById("modal-art-add-btn").addEventListener("click", () => {
    if (!state.detailArtwork) return;
    const alreadyInCart = Boolean(state.user && state.cart.includes(state.detailArtwork.id));
    addToCart(state.detailArtwork.id);
    if (alreadyInCart) closeModal("artwork-modal", { skipHistory: true });
  });
  document.getElementById("modal-art-fav-btn").addEventListener("click", () => {
    if (state.detailArtwork) toggleFavorite(state.detailArtwork.id);
  });
  document.getElementById("modal-art-prev").addEventListener("click", () => stepDetailModal(-1));
  document.getElementById("modal-art-next").addEventListener("click", () => stepDetailModal(1));
  document.getElementById("modal-room-prev").addEventListener("click", () => stepDetailModal(-1));
  document.getElementById("modal-room-next").addEventListener("click", () => stepDetailModal(1));
  document.getElementById("modal-art-share-btn").addEventListener("click", async () => {
    if (!state.detailArtwork) return;
    const shareUrl = state.detailArtwork.slug
      ? `${window.location.origin}/obra/${state.detailArtwork.slug}`
      : window.location.href;
    try {
      await navigator.clipboard.writeText(shareUrl);
      toast("Enlace de la obra copiado para compartir.", "success");
    } catch {
      toast(shareUrl, "info");
    }
  });

  // Floating topbar elevated shadow on scroll
  const topbarEl = document.querySelector(".topbar");
  window.addEventListener(
    "scroll",
    () => {
      if (topbarEl) topbarEl.classList.toggle("scrolled", window.scrollY > 12);
    },
    { passive: true }
  );

  // Interactive artwork zoom (modal + fullscreen lightbox)
  bindZoomStage("modal-zoom-stage", "modal-art-img", () => state.modalZoom, setModalZoom);
  bindZoomStage("zoom-lb-stage", "zoom-lb-img", () => state.lbZoom, setLbZoom);
  document.getElementById("zoom-in-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    setModalZoom(state.modalZoom + 0.6);
  });
  document.getElementById("zoom-out-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    setModalZoom(state.modalZoom - 0.6);
  });
  document.getElementById("zoom-fullscreen-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    openFullscreenZoom();
  });
  document.getElementById("zoom-lb-close").addEventListener("click", closeFullscreenZoom);
  document.getElementById("zoom-lb-in").addEventListener("click", () => setLbZoom(state.lbZoom + 0.6));
  document.getElementById("zoom-lb-out").addEventListener("click", () => setLbZoom(state.lbZoom - 0.6));
  document.getElementById("zoom-lb-reset").addEventListener("click", () => setLbZoom(1));
  document.getElementById("cdm-confirm-btn").addEventListener("click", confirmPendingDelete);
  document.getElementById("open-terms-btn")?.addEventListener("click", () => openModal("terms-modal"));
  document.getElementById("footer-terms-btn")?.addEventListener("click", () => openModal("terms-modal"));
  document.getElementById("co-open-terms-btn")?.addEventListener("click", () => openModal("terms-modal"));
  document.getElementById("dc-photos")?.addEventListener("change", (e) => {
    const prev = document.getElementById("dc-previews");
    const files = Array.from(e.target.files || []).slice(0, 4);
    if ((e.target.files || []).length > 4) {
      toast("Máximo 4 fotos de evidencia. Se usarán las primeras 4.", "info");
    }
    prev.innerHTML = "";
    if (!files.length) {
      prev.classList.add("hidden");
      return;
    }
    files.forEach((f) => {
      const img = document.createElement("img");
      img.src = URL.createObjectURL(f);
      img.alt = f.name || "Evidencia";
      img.onload = () => URL.revokeObjectURL(img.src);
      prev.appendChild(img);
    });
    prev.classList.remove("hidden");
  });
  document.getElementById("damage-claim-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("dc-error");
    const statusBox = document.getElementById("dc-upload-status");
    const submitBtn = document.getElementById("dc-submit-btn");
    const cancelBtn = document.getElementById("dc-cancel-btn");
    errEl.classList.add("hidden");

    const orderId = document.getElementById("dc-order-id").value;
    const desc = document.getElementById("dc-description").value.trim();
    const rawFiles = Array.from(document.getElementById("dc-photos").files || []).slice(0, 4);
    if (desc.length < 15) {
      errEl.textContent = "Describe el daño con al menos 15 caracteres.";
      errEl.classList.remove("hidden");
      return;
    }
    if (!rawFiles.length) {
      errEl.textContent = "Adjunta al menos 1 foto de evidencia.";
      errEl.classList.remove("hidden");
      return;
    }

    submitBtn.disabled = true;
    cancelBtn.disabled = true;
    statusBox.classList.remove("hidden");
    try {
      const compressed = await Promise.all(rawFiles.map((f) => compressClaimPhotoClient(f)));
      const fd = new FormData();
      fd.append("description", desc);
      compressed.forEach((cf) => fd.append("photos", cf, cf.name));
      await api(`/api/orders/${orderId}/claim`, { method: "POST", body: fd });
      closeModal("damage-claim-modal");
      toast("Reporte enviado. Lo revisaremos para gestionar el seguro.", "success");
      await loadMyOrders();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      statusBox.classList.add("hidden");
      submitBtn.disabled = false;
      cancelBtn.disabled = false;
    }
  });
  document.addEventListener("click", async (e) => {
    const openClaimBtn = e.target.closest("[data-open-claim]");
    if (openClaimBtn) {
      openDamageClaimModal(openClaimBtn.dataset.openClaim, openClaimBtn.dataset.claimCode);
      return;
    }
    const syncTrackBtn = e.target.closest("[data-sync-track]");
    if (syncTrackBtn) {
      const oid = syncTrackBtn.dataset.syncTrack;
      const prev = syncTrackBtn.textContent;
      syncTrackBtn.disabled = true;
      syncTrackBtn.textContent = "Sincronizando…";
      try {
        const res = await api(`/api/manage/orders/${oid}/sync-tracking`, { method: "POST" });
        const stText = res.tracking?.status_raw || res.order?.status || "Sin cambios";
        toast(`Rastreo consultado: ${stText}`, "success");
        await loadManageOrders();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        syncTrackBtn.disabled = false;
        syncTrackBtn.textContent = prev;
      }
      return;
    }
    const saveClaimBtn = e.target.closest("[data-save-claim]");
    if (saveClaimBtn) {
      const oid = saveClaimBtn.dataset.saveClaim;
      const stEl = document.querySelector(`[data-claim-status="${oid}"]`);
      const noteEl = document.querySelector(`[data-claim-notes="${oid}"]`);
      saveClaimBtn.disabled = true;
      try {
        await api(`/api/manage/orders/${oid}/claim`, {
          method: "PATCH",
          json: {
            status: stEl ? stEl.value : "en_revision",
            admin_notes: noteEl ? noteEl.value.trim() : "",
          },
        });
        toast("Reporte actualizado.", "success");
        await loadManageOrders();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        saveClaimBtn.disabled = false;
      }
    }
  });
  document.getElementById("manage-promos-search")?.addEventListener("input", renderManagePromos);

  // Marketing Studio events
  document.querySelectorAll("[data-mk-subtab]").forEach((btn) => {
    btn.addEventListener("click", () => switchMarketingSubtab(btn.dataset.mkSubtab));
  });
  document.querySelectorAll("[data-mk-card-side]").forEach((btn) => {
    btn.addEventListener("click", () => setMarketingCardSide(btn.dataset.mkCardSide));
  });
  [
    "mk-card-preset", "mk-card-theme", "mk-card-w", "mk-card-h", "mk-card-layout",
    "mk-card-gallery", "mk-card-person", "mk-card-role", "mk-card-tagline",
    "mk-card-phone", "mk-card-email", "mk-card-location", "mk-card-inc-fb",
    "mk-card-inc-tt", "mk-card-inc-yt", "mk-card-qr-target", "mk-card-qr-caption",
    "mk-card-artwork",
  ].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", renderMarketingCardPreview);
    el.addEventListener("change", renderMarketingCardPreview);
  });
  document.getElementById("mk-card-preview-pdf-btn")?.addEventListener("click", (e) => submitBusinessCardPdf(true, e.currentTarget));
  document.getElementById("mk-card-download-btn")?.addEventListener("click", (e) => submitBusinessCardPdf(false, e.currentTarget));

  [
    "mk-stand-preset", "mk-stand-orientation", "mk-stand-w", "mk-stand-h", "mk-stand-mode",
    "mk-stand-theme", "mk-stand-paper", "mk-stand-eyebrow", "mk-stand-headline",
    "mk-stand-message", "mk-stand-qr-target", "mk-stand-artwork", "mk-stand-show-price",
    "mk-stand-show-contact", "mk-stand-qr-caption",
  ].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", renderMarketingStandPreview);
    el.addEventListener("change", renderMarketingStandPreview);
  });
  document.getElementById("mk-stand-preview-pdf-btn")?.addEventListener("click", (e) => submitDisplayStandPdf(true, e.currentTarget));
  document.getElementById("mk-stand-download-btn")?.addEventListener("click", (e) => submitDisplayStandPdf(false, e.currentTarget));

  ["mk-qr-preset", "mk-qr-theme", "mk-qr-w", "mk-qr-h", "mk-qr-show-price", "mk-qr-show-thumb", "mk-qr-show-cta", "mk-qr-inc-catalog", "mk-qr-search"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", renderMarketingQrList);
    el.addEventListener("change", renderMarketingQrList);
  });
  document.getElementById("mk-qr-select-avail-btn")?.addEventListener("click", () => {
    state.marketingSelectedQrIds = state.artworks.filter((a) => a.status === "disponible").map((a) => a.id);
    renderMarketingQrList();
  });
  document.getElementById("mk-qr-clear-btn")?.addEventListener("click", () => {
    state.marketingSelectedQrIds = [];
    const catChk = document.getElementById("mk-qr-inc-catalog");
    if (catChk) catChk.checked = false;
    renderMarketingQrList();
  });
  document.getElementById("mk-qr-preview-sheet-btn")?.addEventListener("click", (e) => submitQrSheetPdf(true, null, e.currentTarget));
  document.getElementById("mk-qr-download-sheet-btn")?.addEventListener("click", (e) => submitQrSheetPdf(false, null, e.currentTarget));
  document.getElementById("mk-qr-list")?.addEventListener("change", (e) => {
    const chk = e.target.closest("[data-mk-qr-check]");
    if (!chk) return;
    const aid = Number(chk.dataset.mkQrCheck);
    if (chk.checked) {
      if (!state.marketingSelectedQrIds.includes(aid)) state.marketingSelectedQrIds.push(aid);
    } else {
      state.marketingSelectedQrIds = state.marketingSelectedQrIds.filter((x) => x !== aid);
    }
    const countEl = document.getElementById("mk-qr-sel-count");
    const incCat = Boolean(document.getElementById("mk-qr-inc-catalog")?.checked);
    if (countEl) countEl.textContent = String(state.marketingSelectedQrIds.length + (incCat ? 1 : 0));
  });
  document.getElementById("mk-qr-list")?.addEventListener("click", async (e) => {
    const copyBtn = e.target.closest("[data-mk-copy-url]");
    if (copyBtn) {
      const url = copyBtn.dataset.mkCopyUrl || "";
      try {
        await navigator.clipboard.writeText(url);
        toast("Enlace copiado.", "success");
      } catch {
        toast(url, "info");
      }
      return;
    }
    const singleBtn = e.target.closest("[data-mk-single-cedule]");
    if (singleBtn) {
      await submitQrSheetPdf(false, Number(singleBtn.dataset.mkSingleCedule), singleBtn);
    }
  });
  document.getElementById("promos-notify-send-btn")?.addEventListener("click", async () => {
    const artId = Number(document.getElementById("promos-notify-artwork")?.value || 0);
    if (!artId) return;
    if (!confirm("¿Enviar aviso de nueva obra/promoción a todos los suscriptores activos?")) return;
    const btn = document.getElementById("promos-notify-send-btn");
    btn.disabled = true;
    try {
      const res = await api(`/api/manage/promotions/notify-artwork/${artId}`, { method: "POST" });
      toast(`Aviso en envío para ${res.queued} suscriptor(es).`, "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  document.getElementById("manage-promos-tbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-del-promo]");
    if (!btn) return;
    if (!confirm("¿Eliminar este suscriptor de promociones?")) return;
    try {
      await api(`/api/manage/promotions/${btn.dataset.delPromo}`, { method: "DELETE" });
      toast("Suscriptor eliminado.", "success");
      await loadManagePromos();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("af-image").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    handleCropFileSelected(file || null);
  });
  document.getElementById("af-auto-crop").addEventListener("change", (e) => {
    if (!state.cropImage) return;
    const statusEl = document.getElementById("af-crop-status");
    if (e.target.checked) {
      runAutoCropDetection();
    } else {
      state.cropDetectSeq += 1;
      state.cropCorners = FULL_CROP_CORNERS.map((p) => [...p]);
      renderCropCanvas();
      if (statusEl) statusEl.textContent = "Sin recorte automático";
    }
  });
  document.getElementById("af-crop-redetect").addEventListener("click", () => {
    if (!state.cropFile) return;
    document.getElementById("af-auto-crop").checked = true;
    runAutoCropDetection();
  });
  document.getElementById("af-crop-full").addEventListener("click", () => {
    if (!state.cropImage) return;
    state.cropDetectSeq += 1;
    document.getElementById("af-auto-crop").checked = false;
    state.cropCorners = FULL_CROP_CORNERS.map((p) => [...p]);
    renderCropCanvas();
    const statusEl = document.getElementById("af-crop-status");
    if (statusEl) statusEl.textContent = "Sin recorte — se guardará la foto completa";
  });
  bindCropCanvasEvents();

  // Full-page Cart & Saved Addresses
  document.getElementById("cart-open-btn").addEventListener("click", openCart);
  document.getElementById("cart-add-address-btn").addEventListener("click", () => {
    openAddressForm(null);
  });
  document.getElementById("cart-change-address-btn").addEventListener("click", () => {
    state.selectingAddressForCart = true;
    switchView("addresses");
  });
  document.getElementById("addresses-back-cart-btn").addEventListener("click", () => {
    state.selectingAddressForCart = false;
    switchView("cart");
  });
  document.getElementById("new-address-btn").addEventListener("click", () => openAddressForm(null));
  document.getElementById("address-form").addEventListener("submit", saveAddressForm);
  document.getElementById("addr-cp").addEventListener("input", (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 5);
    if (e.target.value.length === 5) lookupAddressZip(e.target.value);
  });
  document.getElementById("checkout-form").addEventListener("submit", submitCheckout);
  document.getElementById("co-payment").addEventListener("change", updatePaymentMethodNote);
  document.getElementById("co-quote-btn").addEventListener("click", () => {
    state.lastQuotedKey = "";
    quoteCheckoutShipping();
  });
  document.getElementById("co-insured").addEventListener("change", () => {
    state.lastQuotedKey = "";
    quoteCheckoutShipping();
  });
  document.getElementById("shipping-rates-list").addEventListener("change", (e) => {
    const radio = e.target.closest("input[name='shipping_rate']");
    if (!radio) return;
    const idx = Number(radio.value);
    state.selectedRate = state.shippingRates[idx] || null;
    renderShippingRates();
    renderCart();
  });
  document.getElementById("set-origin-cp").addEventListener("input", async (e) => {
    e.target.value = e.target.value.replace(/\D/g, "").slice(0, 5);
    if (e.target.value.length === 5) {
      try {
        const info = await api(`/api/shipping/zipcode/${e.target.value}`);
        document.getElementById("set-origin-city").value = info.city || "";
        document.getElementById("set-origin-state").value = info.state_code || "";
        if (!document.getElementById("set-origin-district").value && info.suburbs?.length) {
          document.getElementById("set-origin-district").value = info.suburbs[0];
        }
      } catch {
        // ignore
      }
    }
  });
  document.getElementById("cart-success-orders-btn").addEventListener("click", () => {
    switchView("orders");
  });

  // Orders & management
  document.getElementById("refresh-my-orders").addEventListener("click", loadMyOrders);
  document.getElementById("refresh-manage-orders").addEventListener("click", loadManageOrders);
  document.querySelectorAll(".manage-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchManageTab(btn.dataset.manageTab));
  });
  document.getElementById("manage-art-search").addEventListener("input", renderManageArtworks);
  document.getElementById("new-artwork-btn").addEventListener("click", () => openArtworkForm(null));
  document.getElementById("artwork-form").addEventListener("submit", saveArtworkForm);
  document.getElementById("af-status").addEventListener("change", (e) => {
    document.getElementById("af-price").required = e.target.value !== "exhibicion";
    updateArtworkFinalPricePreview();
  });
  document.getElementById("af-price")?.addEventListener("input", updateArtworkFinalPricePreview);
  document.getElementById("af-category").addEventListener("change", (e) => {
    const inp = document.getElementById("af-category-new");
    const isNew = e.target.value === "__new__";
    inp.classList.toggle("hidden", !isNew);
    inp.required = isNew;
    if (isNew) inp.focus();
    else inp.value = "";
  });
  document.getElementById("add-category-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("new-category-input");
    const name = inp.value.trim();
    if (!name) return;
    try {
      const res = await api("/api/manage/categories", { method: "POST", json: { name } });
      inp.value = "";
      state.manageCategories = res.categories || [];
      state.config.categories = state.manageCategories.map((c) => c.name);
      fillCategorySelects();
      renderRoomTabs();
      renderManageCategories();
      toast(`Categoría “${res.category?.name || name}” agregada.`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("settings-form").addEventListener("submit", saveSettings);
  document.getElementById("scroll-to-room-btn").addEventListener("click", () => {
    document.getElementById("virtual-room-anchor").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  const bioToggleBtn = document.getElementById("artist-bio-toggle");
  if (bioToggleBtn) {
    bioToggleBtn.addEventListener("click", () => {
      const bioEl = document.getElementById("artist-bio");
      const expanded = bioToggleBtn.dataset.expanded === "1";
      bioToggleBtn.dataset.expanded = expanded ? "0" : "1";
      bioEl.classList.toggle("is-clamped", expanded);
      bioToggleBtn.textContent = expanded ? "Leer biografía completa" : "Mostrar menos";
    });
  }
  const virtualRoomEl = document.getElementById("virtual-room");
  if (virtualRoomEl) {
    let touchStartX = 0;
    let touchStartY = 0;
    virtualRoomEl.addEventListener(
      "touchstart",
      (e) => {
        if (!e.touches || !e.touches[0]) return;
        touchStartX = e.touches[0].clientX;
        touchStartY = e.touches[0].clientY;
      },
      { passive: true }
    );
    virtualRoomEl.addEventListener(
      "touchend",
      (e) => {
        if (!e.changedTouches || !e.changedTouches[0]) return;
        const dx = e.changedTouches[0].clientX - touchStartX;
        const dy = e.changedTouches[0].clientY - touchStartY;
        if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
          stepRoom(dx < 0 ? 1 : -1);
        }
      },
      { passive: true }
    );
  }
  document.getElementById("upload-artist-photo-btn").addEventListener("click", async () => {
    const inp = document.getElementById("set-artist-photo-input");
    if (!inp.files || !inp.files[0]) {
      toast("Primero selecciona una imagen.", "error");
      return;
    }
    const fd = new FormData();
    fd.append("photo", inp.files[0]);
    try {
      const res = await api("/api/manage/artist-photo", { method: "POST", body: fd });
      state.config.artist = res.artist;
      renderArtistIntro();
      inp.value = "";
      toast("Fotografía del artista actualizada.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  document.getElementById("new-user-btn").addEventListener("click", () => openUserForm(null));
  document.getElementById("user-form").addEventListener("submit", saveUserForm);

  // Browser History API navigation (Atrás / Adelante)
  window.addEventListener("popstate", () => {
    if (!state.user && state.config.require_login) return;
    applyRouteFromLocation({ fromPopstate: true });
  });

  // Order status change
  document.addEventListener("change", async (e) => {
    const sel = e.target.closest("[data-order-status]");
    if (!sel) return;
    try {
      const res = await api(`/api/manage/orders/${sel.dataset.orderStatus}`, {
        method: "PATCH",
        json: { status: sel.value },
      });
      if (res.label_cancel_warning) {
        toast(`Pedido cancelado, pero no se pudo anular la guía: ${res.label_cancel_warning}`, "error");
      } else if (res.label_cancelled) {
        toast("Pedido cancelado y guía anulada en Envia.com.", "success");
      } else {
        toast("Estado del pedido actualizado.", "success");
      }
      await loadArtworks();
      await loadManageOrders();
    } catch (err) {
      toast(err.message, "error");
      await loadManageOrders();
    }
  });
}

export async function init() {
  bindEvents();
  try {
    state.config = await api("/api/public-config");
  } catch {
    // Keep defaults
  }
  applyBranding();

  try {
    const me = await api("/api/auth/me");
    state.user = me.authenticated ? me.user : null;
  } catch {
    state.user = null;
  }

  syncAuthUI();

  if (state.user || !state.config.require_login) {
    await loadArtworks();
    showAppShell();
    const handledReturn = await handleMercadoPagoReturn();
    if (!handledReturn) {
      applyRouteFromLocation({ isInitial: true });
      const currentRoute = parseRouteFromPath(window.location.pathname);
      if (currentRoute.type !== "artwork" && !window.location.hash && window.scrollY > 0) {
        window.scrollTo({ top: 0, behavior: "auto" });
      }
    }
  } else {
    showAuthGate();
  }
}

hooks.setModalZoom = setModalZoom;
hooks.showAuthGate = showAuthGate;
hooks.switchView = switchView;
hooks.syncArtworkUrl = syncArtworkUrl;
hooks.onArtworkModalClosed = onArtworkModalClosed;

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => init(), { once: true });
} else {
  init();
}
