(() => {
  "use strict";

  const MP_METHOD = "Mercado Pago (Tarjeta / SPEI / MSI / OXXO)";

  const state = {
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
    csrfToken: "",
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
    activeView: "gallery",
    manageTab: "overview",
    manageArtSubtab: "active",
    trashedArtworks: [],
    pendingDelete: null,
    manageUsers: [],
    manageOrders: [],
    manageCategories: [],
    managePromos: [],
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

  function loadCart() {
    try {
      const raw = localStorage.getItem("galan_cart");
      const parsed = JSON.parse(raw || "[]");
      return Array.isArray(parsed) ? parsed.filter((x) => Number.isInteger(x)) : [];
    } catch {
      return [];
    }
  }

  function saveCart() {
    localStorage.setItem("galan_cart", JSON.stringify(state.cart));
    updateCartBadge();
  }

  function fmtMXN(value) {
    return new Intl.NumberFormat("es-MX", {
      style: "currency",
      currency: "MXN",
      maximumFractionDigits: 0,
    }).format(Number(value || 0));
  }

  function statusLabel(status) {
    return {
      disponible: "Disponible",
      reservada: "Reservada",
      vendida: "Vendida",
      exhibicion: "Solo exhibición",
    }[status] || status;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(message, type = "info") {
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

  async function api(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = options.headers ? { ...options.headers } : {};
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
      headers["X-Requested-With"] = "XMLHttpRequest";
      if (state.csrfToken && !headers["X-CSRF-Token"]) {
        headers["X-CSRF-Token"] = state.csrfToken;
      }
    }
    if (options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.json);
      delete options.json;
    }
    const res = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    const data = await res.json().catch(() => ({}));
    if (data && typeof data.csrf_token === "string" && data.csrf_token) {
      state.csrfToken = data.csrf_token;
    }
    if (!res.ok) {
      const err = new Error(data.error || `Error HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function isManager() {
    return state.user && (state.user.role === "admin" || state.user.role === "owner");
  }

  function isAdmin() {
    return state.user && state.user.role === "admin";
  }

  // ---- Bootstrap ----
  async function init() {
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
        switchView(state.activeView);
        const initSlug = (document.body.dataset.initialSlug || "").trim();
        if (initSlug) {
          const matched = state.artworks.find((a) => a.slug === initSlug);
          if (matched) openArtworkDetail(matched.id);
        } else if (!window.location.hash && window.scrollY > 0) {
          window.scrollTo({ top: 0, behavior: "auto" });
        }
      }
    } else {
      showAuthGate();
    }
  }

  async function handleMercadoPagoReturn() {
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
      switchView("orders");
    }
    return true;
  }

  function updatePaymentMethodNote() {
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

  function applyBranding() {
    const name = state.config.gallery_name || "Galería Galán";
    const artistName = state.config.artist?.name || "Humberto Batista Galán";
    if (!(document.body.dataset.initialSlug || "").trim()) {
      document.title = `${name} · Galán Arte | Cuadros Originales al Óleo`;
    }
    document.getElementById("auth-gallery-name").textContent = name;
    document.getElementById("auth-gallery-tagline").textContent = state.config.gallery_tagline || "";
    document.getElementById("nav-gallery-name").textContent = name;
    fillCategorySelects();
    renderArtistIntro();
    renderSocialLinks();
  }

  function renderSocialLinks() {
    const social = state.config.social || {};
    const fbUrl = (social.facebook || "").trim();
    const ttUrl = (social.tiktok || "").trim();
    const ytUrl = (social.youtube || "").trim();
    const hasAny = Boolean(fbUrl || ttUrl || ytUrl);

    const row = document.getElementById("artist-social-row");
    if (row) row.classList.toggle("hidden", !hasAny);

    [
      ["artist-social-fb", fbUrl],
      ["footer-social-fb", fbUrl],
      ["artist-social-tt", ttUrl],
      ["footer-social-tt", ttUrl],
      ["artist-social-yt", ytUrl],
      ["footer-social-yt", ytUrl],
    ].forEach(([id, url]) => {
      const el = document.getElementById(id);
      if (!el) return;
      if (url && /^https?:\/\//i.test(url)) {
        el.href = url;
        el.classList.remove("hidden");
      } else {
        el.classList.add("hidden");
      }
    });

    const footerBrand = document.getElementById("footer-brand");
    const footerArtist = document.getElementById("footer-artist");
    if (footerBrand) footerBrand.textContent = `${state.config.gallery_name || "Galería Galán"} · Galán Arte`;
    if (footerArtist) {
      footerArtist.textContent = `Colección curada por ${state.config.artist?.name || "Humberto Batista Galán"}`;
    }
  }

  function renderArtistIntro() {
    const artist = state.config.artist || {};
    const nameEl = document.getElementById("artist-name");
    if (!nameEl) return;

    nameEl.textContent = artist.name || "Humberto Batista Galán";
    const sub = artist.subtitle || "";
    const loc = artist.location || "";
    document.getElementById("artist-subtitle").textContent = sub;
    document.getElementById("artist-location").textContent = loc;
    document.getElementById("artist-location-sep").classList.toggle("hidden", !(sub && loc));

    const quoteEl = document.getElementById("artist-quote");
    quoteEl.textContent = artist.quote || "";
    quoteEl.classList.toggle("hidden", !artist.quote);

    const bioEl = document.getElementById("artist-bio");
    bioEl.textContent = artist.bio || "";
    bioEl.classList.toggle("hidden", !artist.bio);
    const bioToggle = document.getElementById("artist-bio-toggle");
    if (bioToggle) {
      const longBio = (artist.bio || "").trim().length > 140;
      bioToggle.classList.toggle("hidden", !longBio);
      bioEl.classList.toggle("is-clamped", longBio && bioToggle.dataset.expanded !== "1");
      bioToggle.textContent = bioToggle.dataset.expanded === "1" ? "Mostrar menos" : "Leer biografía completa";
    }

    const imgEl = document.getElementById("artist-photo-img");
    const phEl = document.getElementById("artist-photo-placeholder");
    if (artist.photo_url) {
      imgEl.src = artist.photo_url;
      imgEl.alt = `Retrato de ${artist.name || "Humberto Batista Galán"}`;
      imgEl.classList.remove("hidden");
      phEl.classList.add("hidden");
    } else {
      imgEl.removeAttribute("src");
      imgEl.classList.add("hidden");
      phEl.classList.remove("hidden");
    }

    const workCount = document.getElementById("artist-work-count");
    if (workCount && state.artworks.length) {
      workCount.textContent = String(state.artworks.length);
    }

    // Sincroniza vista previa en Panel de Gestión
    const prevImg = document.getElementById("set-artist-photo-preview");
    const prevEmpty = document.getElementById("set-artist-photo-empty");
    if (prevImg && prevEmpty) {
      if (artist.photo_url) {
        prevImg.src = artist.photo_url;
        prevImg.classList.remove("hidden");
        prevEmpty.classList.add("hidden");
      } else {
        prevImg.classList.add("hidden");
        prevEmpty.classList.remove("hidden");
      }
    }
  }

  function fillCategorySelects() {
    const cats = state.config.categories || [];
    const filterSel = document.getElementById("catalog-category");
    const prevFilter = filterSel.value;
    filterSel.innerHTML = `<option value="Todas">Todas las categorías</option>` +
      cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    if (cats.includes(prevFilter)) filterSel.value = prevFilter;

    const formSel = document.getElementById("af-category");
    const prevForm = formSel.value;
    formSel.innerHTML =
      cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("") +
      `<option value="__new__">+ Nueva categoría…</option>`;
    if (prevForm && (cats.includes(prevForm) || prevForm === "__new__")) {
      formSel.value = prevForm;
    }
  }

  function showAuthGate(defaultTab = "login") {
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

  function hideAuthGate() {
    const gate = document.getElementById("auth-gate");
    gate.classList.add("hidden");
    gate.classList.remove("is-overlay");
  }

  function syncOpenDetailModalButtons() {
    if (!state.detailArtwork) return;
    const modal = document.getElementById("artwork-modal");
    if (!modal || modal.classList.contains("hidden")) return;
    const refreshed = state.artworks.find((a) => a.id === state.detailArtwork.id);
    if (!refreshed) return;
    state.detailArtwork = refreshed;

    const addBtn = document.getElementById("modal-art-add-btn");
    if (refreshed.status !== "disponible") {
      addBtn.disabled = true;
      addBtn.textContent =
        refreshed.status === "vendida"
          ? "Obra vendida"
          : refreshed.status === "exhibicion"
            ? "Solo exhibición — No en venta"
            : "Obra reservada";
    } else if (state.cart.includes(refreshed.id)) {
      addBtn.disabled = false;
      addBtn.textContent = "Ver carrito";
    } else {
      addBtn.disabled = false;
      addBtn.textContent = "Agregar al carrito";
    }
    document.getElementById("modal-art-fav-btn").textContent =
      refreshed.is_favorite ? "Quitar de favoritos" : "Guardar favorito";
  }

  async function completeAuthFlow(welcomeMessage) {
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

  function hideAuthPanels() {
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

  function setAuthTab(mode) {
    document.querySelectorAll(".auth-tab").forEach((t) => t.classList.toggle("active", t.dataset.authTab === mode));
    hideAuthPanels();
    document.getElementById("login-form").classList.toggle("hidden", mode !== "login");
    document.getElementById("register-form").classList.toggle("hidden", mode !== "register");
  }

  function showTotpVerifyStep(accountLabel) {
    document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
    hideAuthPanels();
    document.getElementById("totp-verify-label").textContent = accountLabel || "";
    document.getElementById("totp-verify-code").value = "";
    document.getElementById("totp-verify-error").classList.add("hidden");
    document.getElementById("totp-verify-form").classList.remove("hidden");
    document.getElementById("totp-verify-code").focus();
  }

  function showTotpSetupStep(qrDataUri, manualSecret, accountLabel) {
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

  function showRecoveryCodesPanel(codes) {
    document.querySelectorAll(".auth-tab").forEach((t) => t.classList.remove("active"));
    hideAuthPanels();
    state.pendingRecoveryCodes = Array.isArray(codes) ? codes : [];
    const grid = document.getElementById("totp-recovery-grid");
    grid.innerHTML = state.pendingRecoveryCodes
      .map((c) => `<div class="recovery-code-item">${esc(c)}</div>`)
      .join("");
    document.getElementById("totp-recovery-panel").classList.remove("hidden");
  }

  function showForgotRequest() {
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

  function showForgotConfirm(identifier, cooldownSeconds = 60) {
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

  function startForgotCooldown(seconds) {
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

  function showVerifyStep(email, cooldownSeconds = 60) {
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

  function startResendCooldown(seconds) {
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

  function showAppShell() {
    hideAuthGate();
    document.getElementById("app-shell").classList.remove("hidden");
  }

  function syncAuthUI() {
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

  function updateCartBadge() {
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

  // ---- Navigation ----
  function switchView(viewName) {
    if (viewName === "manage" && !isManager()) viewName = "gallery";
    if (["orders", "addresses", "account", "cart"].includes(viewName) && !state.user) {
      state.postAuthAction = viewName === "cart" ? { type: "openCart" } : { type: "view", viewName };
      showAuthGate("login");
      return;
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

  // ---- Data Loading ----
  async function loadArtworks() {
    const data = await api("/api/artworks?sort=curated");
    state.artworks = data.artworks || [];
    if (data.categories) {
      state.config.categories = data.categories;
      fillCategorySelects();
    }
    updateCartBadge();
    renderArtistIntro();
    renderRoomTabs();
    renderVirtualRoom();
    renderCatalogHero();
    renderCatalog();
  }

  // ---- Virtual Gallery Room ----
  function getRoomArtworks() {
    if (state.roomName === "Todas las Salas") return state.artworks;
    if (state.roomName === "Obras Destacadas") return state.artworks.filter((a) => a.featured);
    return state.artworks.filter((a) => a.category === state.roomName);
  }

  function renderRoomTabs() {
    const tabs = ["Todas las Salas", "Obras Destacadas", ...(state.config.categories || [])];
    const container = document.getElementById("room-tabs");
    container.innerHTML = tabs
      .map(
        (t) =>
          `<button class="room-tab ${t === state.roomName ? "active" : ""}" data-room="${esc(t)}">${esc(t)}</button>`
      )
      .join("");
  }

  function renderVirtualRoom() {
    const list = getRoomArtworks();
    const imgEl = document.getElementById("exhibit-img");
    const strip = document.getElementById("thumb-strip");

    if (!list.length) {
      document.getElementById("exhibit-title").textContent = "Sala sin obras";
      document.getElementById("exhibit-desc").textContent = "No hay piezas asignadas a esta sala todavía.";
      document.getElementById("exhibit-counter").textContent = "00 / 00";
      imgEl.removeAttribute("src");
      strip.innerHTML = "";
      return;
    }

    if (state.roomIndex >= list.length) state.roomIndex = 0;
    if (state.roomIndex < 0) state.roomIndex = list.length - 1;

    const art = list[state.roomIndex];
    imgEl.src = art.detail_url || art.thumb_url;
    imgEl.decoding = "async";
    imgEl.alt = `${art.title} — obra original de ${art.artist}`;

    document.getElementById("exhibit-counter").textContent =
      `${String(state.roomIndex + 1).padStart(2, "0")} / ${String(list.length).padStart(2, "0")}`;
    const statusEl = document.getElementById("exhibit-status");
    statusEl.className = `status-badge ${art.status}`;
    statusEl.textContent = statusLabel(art.status);
    document.getElementById("exhibit-category").textContent = art.category;
    document.getElementById("exhibit-title").textContent = art.title;
    document.getElementById("exhibit-meta").textContent = [
      art.dimensions,
      art.technique,
      art.creation_year,
    ]
      .filter(Boolean)
      .join(" · ");
    document.getElementById("exhibit-desc").textContent = art.description;
    document.getElementById("exhibit-price").textContent =
      art.status === "exhibicion" ? "Solo exhibición" : fmtMXN(art.price_mxn);

    const favBtn = document.getElementById("exhibit-fav-btn");
    favBtn.classList.toggle("active", Boolean(art.is_favorite));

    const addBtn = document.getElementById("exhibit-add-btn");
    const inCart = state.cart.includes(art.id);
    if (art.status !== "disponible") {
      addBtn.disabled = true;
      addBtn.textContent =
        art.status === "vendida"
          ? "Obra vendida"
          : art.status === "exhibicion"
            ? "Solo exhibición"
            : "Obra reservada";
    } else if (inCart) {
      addBtn.disabled = false;
      addBtn.textContent = "En el carrito";
    } else {
      addBtn.disabled = false;
      addBtn.textContent = "Agregar al carrito";
    }

    strip.innerHTML = list
      .map(
        (item, idx) => `
        <button class="thumb-item ${idx === state.roomIndex ? "active" : ""}" data-thumb-idx="${idx}" title="${esc(item.title)}">
          <img src="${item.thumb_url}" alt="${esc(item.title)}" loading="lazy" decoding="async" width="78" height="62">
        </button>`
      )
      .join("");

    const activeThumb = strip.querySelector(".thumb-item.active");
    if (activeThumb && typeof strip.scrollTo === "function") {
      const targetLeft = activeThumb.offsetLeft - (strip.clientWidth - activeThumb.clientWidth) / 2;
      strip.scrollTo({ left: Math.max(0, targetLeft), behavior: "smooth" });
    }
  }

  function stepRoom(delta) {
    const list = getRoomArtworks();
    if (!list.length) return;
    state.roomIndex = (state.roomIndex + delta + list.length) % list.length;
    renderVirtualRoom();
  }

  // ---- Catalog & E-Commerce ----
  function renderCatalogHero() {
    const featured = state.artworks.find((a) => a.featured) || state.artworks[0];
    if (!featured) return;
    document.getElementById("hero-art-img").src = featured.thumb_url;
    document.getElementById("hero-art-img").alt = featured.title;
    document.getElementById("hero-art-title").textContent = featured.title;
    document.getElementById("hero-art-price").textContent =
      featured.status === "exhibicion" ? "Solo exhibición" : fmtMXN(featured.price_mxn);
    document.getElementById("hero-featured-btn").onclick = () => openArtworkDetail(featured.id);
    document.getElementById("catalog-hero-art").onclick = () => openArtworkDetail(featured.id);
  }

  function getFilteredCatalog() {
    const q = document.getElementById("catalog-search").value.trim().toLowerCase();
    const cat = document.getElementById("catalog-category").value;
    const st = document.getElementById("catalog-status").value;
    const sort = document.getElementById("catalog-sort").value;

    let items = state.artworks.filter((a) => {
      if (cat && cat !== "Todas" && a.category !== cat) return false;
      if (st && a.status !== st) return false;
      if (q) {
        const hay = `${a.title} ${a.dimensions} ${a.technique} ${a.category} ${a.description}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    items = [...items];
    if (sort === "price_asc") items.sort((a, b) => a.price_mxn - b.price_mxn);
    else if (sort === "price_desc") items.sort((a, b) => b.price_mxn - a.price_mxn);
    else if (sort === "title_asc") items.sort((a, b) => a.title.localeCompare(b.title, "es"));
    else if (sort === "newest") items.sort((a, b) => (b.created_at || "").localeCompare(a.created_at || "") || b.id - a.id);
    else items.sort((a, b) => (b.featured - a.featured) || (a.display_order - b.display_order) || (a.id - b.id));

    return items;
  }

  function renderCatalog() {
    const items = getFilteredCatalog();
    const availableCount = items.filter((i) => i.status === "disponible").length;
    document.getElementById("catalog-count-label").textContent =
      `Mostrando ${items.length} obra${items.length === 1 ? "" : "s"} (${availableCount} disponible${availableCount === 1 ? "" : "s"})`;

    const grid = document.getElementById("catalog-grid");
    if (!items.length) {
      grid.innerHTML = `<div class="empty-state" style="grid-column: 1 / -1">No se encontraron obras con esos filtros.</div>`;
      return;
    }

    grid.innerHTML = items
      .map((art) => {
        const inCart = state.cart.includes(art.id);
        const btnLabel =
          art.status !== "disponible"
            ? art.status === "vendida"
              ? "Vendida"
              : art.status === "exhibicion"
                ? "Exhibición"
                : "Reservada"
            : inCart ? "En carrito" : "Agregar";
        const priceDisplay = art.status === "exhibicion" ? "Solo exhibición" : fmtMXN(art.price_mxn);
        return `
        <article class="art-card">
          <div class="art-card-media" data-open-art="${art.id}">
            <img src="${art.thumb_url}" alt="${esc(art.title)} — ${esc(art.artist)}" loading="lazy" decoding="async">
            <div class="art-card-badges">
              <span class="status-badge ${art.status}">${statusLabel(art.status)}</span>
              <button class="icon-btn fav-btn ${art.is_favorite ? "active" : ""}" data-fav-art="${art.id}" title="Favorito" aria-label="Favorito">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"></path></svg>
              </button>
            </div>
          </div>
          <div class="art-card-body">
            <p class="art-card-cat">${esc(art.category)}</p>
            <h3 class="art-card-title" data-open-art="${art.id}">${esc(art.title)}</h3>
            <p class="art-card-meta">${esc(art.dimensions)} · ${esc(art.technique)}${art.creation_year ? ` · ${esc(art.creation_year)}` : ""}</p>
            <div class="art-card-footer">
              <span class="art-card-price">${priceDisplay}</span>
              <button class="btn ${art.status === "disponible" ? "btn-gold" : "btn-ghost"} btn-sm"
                data-add-cart="${art.id}" ${art.status !== "disponible" ? "disabled" : ""}>
                ${btnLabel}
              </button>
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  // ---- Real-scale living room preview ("Ver en ambiente") ----
  // Calibración medida en static/room-bg.jpg (1500x1000, sofá 3 plazas = 220 cm).
  const ROOM_CALIBRATION = {
    sofaWidthCm: 220,
    roomWidthCm: 410.45,
    roomHeightCm: 273.63,
    sofaCenterXPct: 50.07,
    sofaTopFromBottomCm: 100.70,
  };

  function parseArtworkDimensionsCm(dimText, imgAspect = 1) {
    const raw = String(dimText || "").toLowerCase().replace(/,/g, ".");
    const ar = imgAspect > 0 && Number.isFinite(imgAspect) ? imgAspect : 1;

    // 1. Trípticos / múltiples piezas (ej. "2 pzas 20 × 50 cm y centro 40 × 50 cm")
    const hasPieces = /\b(pzas?|piezas?|tr[ií]ptico|d[ií]ptico)\b/.test(raw);
    if (hasPieces) {
      const pieceRe = /(?:(\d+)\s*(?:pzas?|piezas?)\s*(?:[a-z\s]{0,24})?)?(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(cm|m)?/gi;
      let totalW = 0;
      let maxH = 0;
      let totalPieces = 0;
      let m;
      while ((m = pieceRe.exec(raw)) !== null) {
        const count = m[1] ? Math.max(1, parseInt(m[1], 10)) : 1;
        let a = parseFloat(m[2]);
        let b = parseFloat(m[3]);
        const unit = m[4] || "";
        const isMeters = unit === "m" || (!unit && raw.includes(" m") && a <= 4 && b <= 4);
        if (isMeters) {
          a *= 100;
          b *= 100;
        }
        if (a > 0 && b > 0) {
          const pw = Math.min(a, b);
          const ph = Math.max(a, b);
          totalW += pw * count;
          maxH = Math.max(maxH, ph);
          totalPieces += count;
        }
      }
      if (totalW > 0 && maxH > 0) {
        const gapCm = totalPieces > 1 ? (totalPieces - 1) * 3 : 0;
        const wCm = totalW + gapCm;
        return {
          widthCm: wCm,
          heightCm: maxH,
          estimated: false,
          label: `${Math.round(wCm)} × ${Math.round(maxH)} cm (conjunto)`,
        };
      }
    }

    // 2. Dimensiones estándar (ej. "78 × 88 cm", "1.00 × 1.50 m", "0.70 × 1.50 m")
    const std = raw.match(/(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(cm|m)?/i);
    if (std) {
      let a = parseFloat(std[1]);
      let b = parseFloat(std[2]);
      const unit = (std[3] || "").toLowerCase();
      const assumeMeters = unit === "m" || (!unit && a <= 4 && b <= 4 && (std[1].includes(".") || std[2].includes(".")));
      if (assumeMeters) {
        a *= 100;
        b *= 100;
      }
      if (a > 0 && b > 0) {
        const shortSide = Math.min(a, b);
        const longSide = Math.max(a, b);
        let widthCm;
        let heightCm;
        if (Math.abs(ar - 1) < 0.04) {
          widthCm = a;
          heightCm = b;
        } else if (ar > 1) {
          widthCm = longSide;
          heightCm = shortSide;
        } else {
          widthCm = shortSide;
          heightCm = longSide;
        }
        return {
          widthCm,
          heightCm,
          estimated: false,
          label: `${Math.round(widthCm)} × ${Math.round(heightCm)} cm`,
        };
      }
    }

    // 3. Fallback sin medidas numéricas (ej. "Formato galería")
    const maxSide = 65;
    const widthCm = ar >= 1 ? maxSide : maxSide * ar;
    const heightCm = ar >= 1 ? maxSide / ar : maxSide;
    return {
      widthCm,
      heightCm,
      estimated: true,
      label: `~${Math.round(widthCm)} × ${Math.round(heightCm)} cm`,
    };
  }

  function applyRoomScale(art) {
    const hangEl = document.getElementById("room-art-hang");
    const imgEl = document.getElementById("modal-room-img");
    const wTag = document.getElementById("room-dim-w");
    const hTag = document.getElementById("room-dim-h");
    const captionEl = document.getElementById("room-scale-caption");
    if (!hangEl || !imgEl || !art) return;

    const { roomWidthCm, roomHeightCm, sofaCenterXPct, sofaTopFromBottomCm } = ROOM_CALIBRATION;
    const imgAspect =
      imgEl.naturalWidth > 0 && imgEl.naturalHeight > 0
        ? imgEl.naturalWidth / imgEl.naturalHeight
        : 0.8;

    const dims = parseArtworkDimensionsCm(art.dimensions, imgAspect);

    // Preserva el área física real sin deformar ni recortar la foto.
    let renderH = Math.sqrt((dims.widthCm * dims.heightCm) / imgAspect);
    let renderW = renderH * imgAspect;

    const maxRenderH = roomHeightCm - sofaTopFromBottomCm - 20;
    const maxRenderW = roomWidthCm * 0.86;
    let clamped = false;
    if (renderH > maxRenderH) {
      const k = maxRenderH / renderH;
      renderH *= k;
      renderW *= k;
      clamped = true;
    }
    if (renderW > maxRenderW) {
      const k = maxRenderW / renderW;
      renderH *= k;
      renderW *= k;
      clamped = true;
    }

    const widthPct = (renderW / roomWidthCm) * 100;
    const heightPct = (renderH / roomHeightCm) * 100;

    // Altura de galería sobre el sofá: centrada en la zona útil con margen mínimo 14 cm arriba del respaldo.
    const wallSpanCm = roomHeightCm - sofaTopFromBottomCm;
    let centerYCm = sofaTopFromBottomCm + wallSpanCm * 0.48;
    let bottomCm = centerYCm - renderH / 2;
    const minBottomCm = sofaTopFromBottomCm + 14;
    const maxBottomCm = roomHeightCm - renderH - 10;
    if (bottomCm < minBottomCm) bottomCm = minBottomCm;
    if (bottomCm > maxBottomCm) bottomCm = Math.max(sofaTopFromBottomCm + 6, maxBottomCm);
    const bottomPct = (bottomCm / roomHeightCm) * 100;

    hangEl.style.left = `${sofaCenterXPct.toFixed(2)}%`;
    hangEl.style.bottom = `${bottomPct.toFixed(2)}%`;
    hangEl.style.width = `${widthPct.toFixed(2)}%`;
    hangEl.style.height = `${heightPct.toFixed(2)}%`;

    if (wTag) {
      wTag.textContent = `${dims.estimated ? "~" : ""}${Math.round(dims.widthCm)} cm`;
      wTag.classList.remove("hidden");
    }
    if (hTag) {
      hTag.textContent = `${dims.estimated ? "~" : ""}${Math.round(dims.heightCm)} cm`;
      hTag.classList.remove("hidden");
    }
    if (captionEl) {
      if (dims.estimated) {
        captionEl.textContent = `Proporción orientativa (${dims.label}) · Sofá de referencia: 2.20 m.`;
      } else if (clamped) {
        captionEl.textContent = `Obra ${dims.label} ajustada al encuadre · Sofá de referencia: 2.20 m.`;
      } else {
        captionEl.textContent = `Escala real · Obra ${dims.label} · Sofá de referencia: 2.20 m.`;
      }
    }
  }

  // ---- Artwork Detail Modal ----
  function openArtworkDetail(artworkId, preserveMode = false) {
    const art = state.artworks.find((a) => a.id === artworkId);
    if (!art) return;
    state.detailArtwork = art;

    document.getElementById("modal-art-img").src = art.detail_url || art.image_url;
    document.getElementById("modal-art-img").decoding = "async";
    document.getElementById("modal-art-img").alt = `${art.title} — obra original de ${art.artist}`;
    const roomImg = document.getElementById("modal-room-img");
    roomImg.decoding = "async";
    roomImg.alt = `${art.title} en ambiente real`;
    roomImg.onload = () => {
      if (state.detailArtwork && state.detailArtwork.id === art.id) {
        applyRoomScale(art);
      }
    };
    roomImg.src = art.detail_url || art.thumb_url;
    if (roomImg.complete && roomImg.naturalWidth > 0) {
      applyRoomScale(art);
    }
    document.getElementById("modal-art-category").textContent = art.category;
    const st = document.getElementById("modal-art-status");
    st.className = `status-badge ${art.status}`;
    st.textContent = statusLabel(art.status);
    document.getElementById("modal-art-title").textContent = art.title;
    document.getElementById("modal-art-artist").textContent = `Obra original de ${art.artist}`;
    document.getElementById("modal-art-desc").textContent = art.description;
    document.getElementById("modal-art-dimensions").textContent = art.dimensions;
    document.getElementById("modal-art-technique").textContent = art.technique;
    const yearRow = document.getElementById("modal-art-year-row");
    const yearVal = document.getElementById("modal-art-year");
    const artYear = (art.creation_year || "").trim();
    if (yearVal) yearVal.textContent = artYear;
    if (yearRow) yearRow.classList.toggle("hidden", !artYear);
    document.getElementById("modal-art-shipping").textContent =
      art.status === "exhibicion"
        ? "No disponible para envío"
        : "Empaque asegurado (se cotiza por CP)";
    document.getElementById("modal-art-price").textContent =
      art.status === "exhibicion" ? "Solo exhibición" : fmtMXN(art.price_mxn);

    const addBtn = document.getElementById("modal-art-add-btn");
    if (art.status !== "disponible") {
      addBtn.disabled = true;
      addBtn.textContent =
        art.status === "vendida"
          ? "Obra vendida"
          : art.status === "exhibicion"
            ? "Solo exhibición — No en venta"
            : "Obra reservada";
    } else if (state.cart.includes(art.id)) {
      addBtn.disabled = false;
      addBtn.textContent = "Ver carrito";
    } else {
      addBtn.disabled = false;
      addBtn.textContent = "Agregar al carrito";
    }

    document.getElementById("modal-art-fav-btn").textContent =
      art.is_favorite ? "Quitar de favoritos" : "Guardar favorito";

    setDetailVisualMode(preserveMode ? (state.detailVisualMode || "original") : "original");
    setModalZoom(1);
    openModal("artwork-modal");
    window.GalanPixels?.viewContent(art);
    const closeBtn = document.querySelector("#artwork-modal .modal-close");
    if (closeBtn) closeBtn.focus();
  }

  function applyZoom(stageEl, imgEl, levelEl, scale, originX = 50, originY = 50) {
    const clamped = Math.min(3.5, Math.max(1, Math.round(scale * 10) / 10));
    imgEl.style.transformOrigin = `${originX}% ${originY}%`;
    imgEl.style.transform = clamped > 1 ? `scale(${clamped})` : "scale(1)";
    stageEl.classList.toggle("is-zoomed", clamped > 1);
    if (levelEl) levelEl.textContent = `${Math.round(clamped * 100)}%`;
    return clamped;
  }

  function setModalZoom(scale, originX = 50, originY = 50) {
    const stage = document.getElementById("modal-zoom-stage");
    const img = document.getElementById("modal-art-img");
    const label = document.getElementById("zoom-level-label");
    if (!stage || !img) return;
    state.modalZoom = applyZoom(stage, img, label, scale, originX, originY);
  }

  function setLbZoom(scale, originX = 50, originY = 50) {
    const stage = document.getElementById("zoom-lb-stage");
    const img = document.getElementById("zoom-lb-img");
    const label = document.getElementById("zoom-lb-level");
    if (!stage || !img) return;
    state.lbZoom = applyZoom(stage, img, label, scale, originX, originY);
  }

  function openFullscreenZoom() {
    if (!state.detailArtwork) return;
    const art = state.detailArtwork;
    const lbImg = document.getElementById("zoom-lb-img");
    lbImg.src = art.detail_url || art.image_url;
    lbImg.alt = `${art.title} — obra original de ${art.artist}`;
    document.getElementById("zoom-lb-title").textContent = `${art.title} (${art.dimensions})`;
    setLbZoom(1);
    document.getElementById("zoom-lightbox").classList.remove("hidden");
  }

  function closeFullscreenZoom() {
    document.getElementById("zoom-lightbox").classList.add("hidden");
    setLbZoom(1);
  }

  function bindZoomStage(stageId, imgId, getZoom, setZoom) {
    const stage = document.getElementById(stageId);
    const img = document.getElementById(imgId);
    if (!stage || !img) return;

    const getOrigin = (clientX, clientY) => {
      const rect = stage.getBoundingClientRect();
      const ox = Math.min(100, Math.max(0, ((clientX - rect.left) / rect.width) * 100));
      const oy = Math.min(100, Math.max(0, ((clientY - rect.top) / rect.height) * 100));
      return [ox, oy];
    };

    stage.addEventListener("click", (e) => {
      const [ox, oy] = getOrigin(e.clientX, e.clientY);
      if (getZoom() > 1) {
        setZoom(1, 50, 50);
      } else {
        setZoom(2.4, ox, oy);
      }
    });

    stage.addEventListener("mousemove", (e) => {
      if (getZoom() <= 1) return;
      stage.classList.add("is-panning");
      const [ox, oy] = getOrigin(e.clientX, e.clientY);
      img.style.transformOrigin = `${ox}% ${oy}%`;
    });

    stage.addEventListener("mouseleave", () => {
      stage.classList.remove("is-panning");
    });

    stage.addEventListener(
      "touchmove",
      (e) => {
        if (getZoom() <= 1 || !e.touches[0]) return;
        e.preventDefault();
        stage.classList.add("is-panning");
        const [ox, oy] = getOrigin(e.touches[0].clientX, e.touches[0].clientY);
        img.style.transformOrigin = `${ox}% ${oy}%`;
      },
      { passive: false }
    );

    stage.addEventListener("touchend", () => {
      stage.classList.remove("is-panning");
    });

    stage.addEventListener(
      "wheel",
      (e) => {
        if (getZoom() <= 1 && e.deltaY >= 0) return;
        e.preventDefault();
        const [ox, oy] = getOrigin(e.clientX, e.clientY);
        const step = e.deltaY < 0 ? 0.35 : -0.35;
        setZoom(getZoom() + step, ox, oy);
      },
      { passive: false }
    );
  }

  function stepDetailModal(delta) {
    if (!state.detailArtwork || !state.artworks.length) return;
    const pool = state.activeView === "gallery" ? getRoomArtworks() : getFilteredCatalog();
    const list = pool.length ? pool : state.artworks;
    const idx = list.findIndex((a) => a.id === state.detailArtwork.id);
    const nextIdx = idx === -1 ? 0 : (idx + delta + list.length) % list.length;
    openArtworkDetail(list[nextIdx].id, true);
  }

  function setDetailVisualMode(mode) {
    state.detailVisualMode = mode === "room" ? "room" : "original";
    if (mode !== "original") setModalZoom(1);
    document.querySelectorAll(".mode-tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.visualMode === mode);
    });
    document.getElementById("detail-view-original").classList.toggle("hidden", mode !== "original");
    const zoomHint = document.getElementById("modal-zoom-hint");
    if (zoomHint) zoomHint.classList.toggle("hidden", mode !== "original");
    document.getElementById("detail-view-room").classList.toggle("hidden", mode !== "room");
    if (mode === "room" && state.detailArtwork) {
      applyRoomScale(state.detailArtwork);
    }
  }

  // ---- Favorites ----
  async function toggleFavorite(artworkId) {
    if (!state.user) {
      toast("Inicia sesión para guardar obras favoritas.", "error");
      showAuthGate();
      return;
    }
    try {
      const res = await api(`/api/favorites/${artworkId}`, { method: "POST" });
      const art = state.artworks.find((a) => a.id === artworkId);
      if (art) art.is_favorite = res.is_favorite;
      toast(res.is_favorite ? "Obra guardada en favoritos." : "Obra removida de favoritos.", "success");
      renderVirtualRoom();
      renderCatalog();
      if (state.detailArtwork && state.detailArtwork.id === artworkId) {
        document.getElementById("modal-art-fav-btn").textContent =
          res.is_favorite ? "Quitar de favoritos" : "Guardar favorito";
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ---- Mi Cuenta ----
  function renderAccountView() {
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

  async function loadAccount2faStatus() {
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

  // ---- Saved Addresses ----
  function getSelectedAddress() {
    if (!state.addresses.length) return null;
    if (state.selectedAddressId) {
      const found = state.addresses.find((a) => a.id === state.selectedAddressId);
      if (found) return found;
    }
    return state.addresses.find((a) => a.is_default) || state.addresses[0] || null;
  }

  async function loadAddresses() {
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

  function renderAddressesView() {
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

  function openAddressForm(addr = null) {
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

  async function lookupAddressZip(cp) {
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

  async function saveAddressForm(e) {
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
        switchView("cart");
      } else {
        renderAddressesView();
      }
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  }

  // ---- Cart & Checkout ----
  function addToCart(artworkId) {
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
      showAuthGate("login");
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

  function removeFromCart(artworkId) {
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

  function openCart() {
    if (!state.user) {
      state.postAuthAction = { type: "openCart" };
      showAuthGate("login");
      toast("Inicia sesión para ver tu carrito y comprar.", "info");
      return;
    }
    const items = state.cart.map((id) => state.artworks.find((a) => a.id === id)).filter(Boolean);
    if (items.length) {
      const total = items.reduce((s, it) => s + Number(it.price_mxn || 0), 0);
      window.GalanPixels?.initiateCheckout(items, total);
    }
    switchView("cart");
  }

  function renderCart() {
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
            <div class="cart-item-price">${fmtMXN(art.price_mxn)}</div>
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
    document.getElementById("cart-subtotal").textContent = fmtMXN(subtotal);
    if (state.selectedRate && addr) {
      const activeShipping = Number(state.selectedRate.total_price);
      document.getElementById("cart-shipping").textContent =
        `${fmtMXN(activeShipping)} (${state.selectedRate.carrier_name})`;
      document.getElementById("cart-total").textContent = fmtMXN(subtotal + activeShipping);
    } else if (!addr) {
      document.getElementById("cart-shipping").textContent = "Por cotizar (agrega una dirección)";
      document.getElementById("cart-total").textContent = `${fmtMXN(subtotal)} (+ envío)`;
    } else if (state.config.envia_enabled) {
      document.getElementById("cart-shipping").textContent = "Cotizando envío…";
      document.getElementById("cart-total").textContent = `${fmtMXN(subtotal)} (+ envío)`;
    } else {
      document.getElementById("cart-shipping").textContent = "Por acordar";
      document.getElementById("cart-total").textContent = fmtMXN(subtotal);
    }
  }

  function renderShippingRates() {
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
          <div class="rate-price">${fmtMXN(q.total_price)}</div>
        </label>`;
      })
      .join("");
    msgEl.textContent = "Tarifas reales cotizadas en Envia.com según medidas y valor de tus obras.";
  }

  async function quoteCheckoutShipping() {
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

  async function submitCheckout(e) {
    e.preventDefault();
    const errEl = document.getElementById("checkout-error");
    errEl.classList.add("hidden");

    if (!state.user) {
      state.postAuthAction = { type: "openCart" };
      showAuthGate("login");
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
      document.getElementById("success-order-total").textContent = fmtMXN(res.order.total_mxn);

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

  // ---- My Orders ----
  async function loadMyOrders() {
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

  function renderOrderCard(order, allowManage) {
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
            <span class="status-badge ${order.status}">${order.status}</span>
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
            <strong>${fmtMXN(order.total_mxn)}</strong>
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
                    ${statusOptions.map((s) => `<option value="${s}" ${s === order.status ? "selected" : ""}>${s}</option>`).join("")}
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
                  <strong>${fmtMXN(it.price_mxn)}</strong>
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
                  ${order.track_url && hasActiveLabel ? `<a class="btn btn-outline btn-sm" href="${esc(order.track_url)}" target="_blank" rel="noopener noreferrer">Rastrear envío</a>` : ""}
                  ${allowManage && hasActiveLabel ? `<a class="btn btn-gold btn-sm" href="${esc(order.label_url)}" target="_blank" rel="noopener noreferrer">Descargar guía PDF</a>` : ""}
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

  function claimStatusLabel(st) {
    return {
      en_revision: "En revisión",
      en_tramite_seguro: "En trámite con seguro",
      resuelto: "Resuelto",
      rechazado: "Rechazado",
    }[st] || st || "En revisión";
  }

  function renderOrderClaimSection(order, allowManage) {
    if (order.claim) {
      const c = order.claim;
      const photosHtml = (c.photos || [])
        .map(
          (p, i) => `
          <div class="claim-photo-card">
            <a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="Abrir evidencia ${i + 1}">
              <img src="${esc(p.url)}" alt="Evidencia ${i + 1}" loading="lazy">
            </a>
            ${
              allowManage
                ? `<a class="btn btn-outline btn-xs" href="${esc(p.url)}?download=1">Descargar</a>`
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

  function compressClaimPhotoClient(file) {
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

  function openDamageClaimModal(orderId, orderCode) {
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

  // ---- Management Panel ----
  async function loadManageView() {
    switchManageTab(state.manageTab);
  }

  async function switchManageTab(tab) {
    if (tab === "users" && !isAdmin()) tab = "overview";
    state.manageTab = tab;
    document.querySelectorAll(".manage-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.manageTab === tab);
    });
    document.querySelectorAll(".manage-pane").forEach((p) => {
      p.classList.toggle("active", p.id === `manage-pane-${tab}`);
    });

    if (tab === "overview" || tab === "settings") await loadDashboardAndSettings();
    if (tab === "artworks") {
      switchArtSubtab(state.manageArtSubtab || "active");
      renderManageArtworks();
      await Promise.all([loadManageCategories(), loadManageTrash()]);
    }
    if (tab === "orders") await loadManageOrders();
    if (tab === "promos") await loadManagePromos();
    if (tab === "users" && isAdmin()) await loadAdminUsers();
  }

  async function loadDashboardAndSettings() {
    try {
      const data = await api("/api/manage/dashboard");
      const m = data.metrics;
      document.getElementById("kpi-grid").innerHTML = `
        <div class="kpi-card">
          <div class="kpi-label">Obras en catálogo</div>
          <div class="kpi-value">${m.total_artworks}</div>
          <div class="kpi-sub">${m.available_count} disp. · ${m.reserved_count} res. · ${m.sold_count} vend. · ${m.exhibition_count || 0} exhib.</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Valor disponible</div>
          <div class="kpi-value">${fmtMXN(m.available_value)}</div>
          <div class="kpi-sub">Total colección: ${fmtMXN(m.catalog_value)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Pedidos</div>
          <div class="kpi-value">${m.total_orders}</div>
          <div class="kpi-sub">${m.pending_orders} pendientes de confirmar</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Ingresos confirmados</div>
          <div class="kpi-value">${fmtMXN(m.confirmed_revenue)}</div>
          <div class="kpi-sub">Pedidos confirmados, enviados y entregados</div>
        </div>`;

      const s = data.settings;
      document.getElementById("set-name").value = s.gallery_name;
      document.getElementById("set-tagline").value = s.gallery_tagline;
      document.getElementById("set-shipping").value = s.shipping_flat_mxn;
      document.getElementById("set-email").value = s.contact_email;
      document.getElementById("set-require-login").checked = Boolean(s.require_login);
      document.getElementById("set-require-email-otp").checked = Boolean(s.require_email_verification);
      const art = s.artist || {};
      document.getElementById("set-artist-name").value = art.name || "";
      document.getElementById("set-artist-location").value = art.location || "";
      document.getElementById("set-artist-subtitle").value = art.subtitle || "";
      document.getElementById("set-artist-quote").value = art.quote || "";
      document.getElementById("set-artist-bio").value = art.bio || "";
      state.config.artist = art;
      const social = s.social || {};
      document.getElementById("set-social-facebook").value = social.facebook || "";
      document.getElementById("set-social-tiktok").value = social.tiktok || "";
      document.getElementById("set-social-youtube").value = social.youtube || "";
      state.config.social = social;
      renderArtistIntro();
      renderSocialLinks();
      const orig = s.origin || {};
      document.getElementById("set-origin-name").value = orig.name || "";
      document.getElementById("set-origin-phone").value = orig.phone || "";
      document.getElementById("set-origin-cp").value = orig.postal_code || "";
      document.getElementById("set-origin-district").value = orig.district || "";
      document.getElementById("set-origin-street").value = orig.street || "";
      document.getElementById("set-origin-number").value = orig.number || "";
      document.getElementById("set-origin-city").value = orig.city || "";
      document.getElementById("set-origin-state").value = orig.state || "";
      document.getElementById("set-shipping-insured-default").checked =
        Boolean(s.shipping_insured_default !== false);
      document.getElementById("set-auto-generate-label").checked =
        Boolean(s.auto_generate_label !== false);
      const mpFee = s.mp_fee || {};
      const mpFeeEn = document.getElementById("set-mp-fee-enabled");
      const mpFeePct = document.getElementById("set-mp-fee-pct");
      const mpFeeFix = document.getElementById("set-mp-fee-fixed");
      const mpFeeIva = document.getElementById("set-mp-fee-iva");
      if (mpFeeEn) mpFeeEn.checked = Boolean(mpFee.enabled !== false);
      if (mpFeePct) mpFeePct.value = mpFee.percent != null ? mpFee.percent : 3.49;
      if (mpFeeFix) mpFeeFix.value = mpFee.fixed_mxn != null ? mpFee.fixed_mxn : 4.00;
      if (mpFeeIva) mpFeeIva.value = mpFee.iva_percent != null ? mpFee.iva_percent : 16;
      const metaEl = document.getElementById("set-meta-pixel");
      const ttEl = document.getElementById("set-tiktok-pixel");
      if (metaEl) metaEl.value = s.meta_pixel_id || "";
      if (ttEl) ttEl.value = s.tiktok_pixel_id || "";
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function loadManageCategories() {
    try {
      const res = await api("/api/manage/categories");
      state.manageCategories = res.categories || [];
      state.config.categories = state.manageCategories.map((c) => c.name);
      fillCategorySelects();
      renderRoomTabs();
      renderManageCategories();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderManageCategories() {
    const wrap = document.getElementById("manage-categories-list");
    if (!wrap) return;
    if (!state.manageCategories.length) {
      wrap.innerHTML = `<span class="muted">Sin categorías registradas.</span>`;
      return;
    }
    wrap.innerHTML = state.manageCategories
      .map(
        (c) => `
        <span class="category-chip">
          <span>${esc(c.name)}</span>
          <span class="category-chip-count">(${c.artwork_count})</span>
          <button type="button" class="category-chip-del" data-del-cat="${c.id}" data-del-cat-name="${esc(c.name)}" title="Eliminar categoría" aria-label="Eliminar ${esc(c.name)}">&times;</button>
        </span>`
      )
      .join("");
  }

  function switchArtSubtab(subtab) {
    state.manageArtSubtab = subtab === "trash" ? "trash" : "active";
    document.querySelectorAll("[data-art-subtab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.artSubtab === state.manageArtSubtab);
    });
    const activeWrap = document.getElementById("manage-artworks-active-wrap");
    const trashWrap = document.getElementById("manage-artworks-trash-wrap");
    if (activeWrap) activeWrap.classList.toggle("hidden", state.manageArtSubtab !== "active");
    if (trashWrap) trashWrap.classList.toggle("hidden", state.manageArtSubtab !== "trash");
  }

  function updateArtCounts() {
    const activeEl = document.getElementById("manage-active-count");
    const trashEl = document.getElementById("manage-trash-count");
    if (activeEl) activeEl.textContent = String(state.artworks.length);
    if (trashEl) trashEl.textContent = String(state.trashedArtworks.length);
  }

  async function loadManageTrash() {
    try {
      const res = await api("/api/manage/artworks/trash");
      state.trashedArtworks = res.artworks || [];
      updateArtCounts();
      renderManageTrash();
    } catch (err) {
      const listEl = document.getElementById("manage-trash-list");
      if (listEl) listEl.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
    }
  }

  function renderManageTrash() {
    const wrap = document.getElementById("manage-trash-list");
    if (!wrap) return;
    if (!state.trashedArtworks.length) {
      wrap.innerHTML = `<div class="empty-state">La papelera está vacía. Las obras eliminadas aparecerán aquí durante 30 días.</div>`;
      return;
    }
    wrap.innerHTML = state.trashedArtworks
      .map((a) => {
        const d = Number(a.days_remaining || 30);
        const dayText = d === 1 ? "1 día" : `${d} días`;
        return `
          <div class="trash-card">
            <div class="trash-card-info">
              <img class="trash-thumb" src="${a.thumb_url}" alt="${esc(a.title)}" loading="lazy" decoding="async" width="64" height="54">
              <div>
                <strong>${esc(a.title)}</strong>
                <div class="muted" style="font-size:12px">${esc(a.category)} · ${esc(a.dimensions)}</div>
                <div class="trash-meta">
                  <span>Eliminada: ${esc(a.deleted_at || "")}</span>
                  <span class="trash-days-pill ${d <= 5 ? "urgent" : ""}">Se borra en ${dayText}</span>
                </div>
              </div>
            </div>
            <div class="trash-card-actions">
              <button type="button" class="btn btn-gold btn-sm" data-restore-art="${a.id}">Restaurar</button>
              <button type="button" class="btn btn-danger btn-sm" data-perm-del-art="${a.id}">Eliminar definitivamente</button>
            </div>
          </div>`;
      })
      .join("");
  }

  function openConfirmDeleteModal(artworkId, mode = "soft") {
    const art =
      mode === "permanent"
        ? state.trashedArtworks.find((a) => a.id === artworkId)
        : state.artworks.find((a) => a.id === artworkId);
    if (!art) return;
    state.pendingDelete = { id: artworkId, mode };
    const heading = document.getElementById("cdm-heading");
    const msg = document.getElementById("cdm-message");
    const confirmBtn = document.getElementById("cdm-confirm-btn");
    const thumb = document.getElementById("cdm-thumb");
    thumb.src = art.thumb_url;
    thumb.alt = art.title;
    document.getElementById("cdm-title").textContent = art.title;
    document.getElementById("cdm-meta").textContent = `${art.category} · ${art.dimensions}`;

    if (mode === "permanent") {
      heading.textContent = "¿Eliminar definitivamente esta obra?";
      msg.textContent =
        "Esta acción es permanente y no podrás restaurar la obra después.";
      confirmBtn.textContent = "Eliminar para siempre";
    } else {
      heading.textContent = "¿Seguro que quieres eliminarlo?";
      msg.textContent =
        "La obra se moverá a la Papelera durante 30 días por si necesitas restaurarla; pasado ese plazo se borrará permanentemente.";
      confirmBtn.textContent = "Sí, eliminar";
    }
    openModal("confirm-delete-modal");
  }

  async function confirmPendingDelete() {
    if (!state.pendingDelete) return;
    const { id, mode } = state.pendingDelete;
    const btn = document.getElementById("cdm-confirm-btn");
    btn.disabled = true;
    try {
      if (mode === "permanent") {
        await api(`/api/manage/artworks/${id}/permanent`, { method: "DELETE" });
        toast("Obra eliminada definitivamente.", "success");
      } else {
        await api(`/api/manage/artworks/${id}`, { method: "DELETE" });
        toast("Obra movida a la Papelera (se guardará 30 días).", "success");
      }
      state.pendingDelete = null;
      closeModal("confirm-delete-modal");
      await loadArtworks();
      renderManageArtworks();
      await Promise.all([loadManageTrash(), loadManageCategories()]);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function restoreArtwork(artworkId) {
    try {
      await api(`/api/manage/artworks/${artworkId}/restore`, { method: "POST" });
      toast("Obra restaurada al catálogo.", "success");
      await loadArtworks();
      renderManageArtworks();
      await Promise.all([loadManageTrash(), loadManageCategories()]);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function loadManagePromos() {
    try {
      const res = await api("/api/manage/promotions");
      state.managePromos = res.subscribers || [];
      const kpi = document.getElementById("promos-kpi-grid");
      if (kpi) {
        kpi.innerHTML = `
          <div class="kpi-card">
            <div class="kpi-label">Suscriptores activos</div>
            <div class="kpi-value">${res.active_count || 0}</div>
            <div class="kpi-sub">Con avisos de promociones activados</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Total registrados</div>
            <div class="kpi-value">${res.total_count || 0}</div>
            <div class="kpi-sub">Histórico de suscriptores</div>
          </div>`;
      }
      const sel = document.getElementById("promos-notify-artwork");
      if (sel) {
        sel.innerHTML = state.artworks
          .map((a) => `<option value="${a.id}">${esc(a.title)}</option>`)
          .join("");
      }
      renderManagePromos();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderManagePromos() {
    const tbody = document.getElementById("manage-promos-tbody");
    if (!tbody) return;
    const q = (document.getElementById("manage-promos-search")?.value || "").trim().toLowerCase();
    const list = state.managePromos.filter((s) => {
      if (!q) return true;
      return `${s.email} ${s.full_name} ${s.source}`.toLowerCase().includes(q);
    });
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center;padding:22px">Sin suscriptores de promociones todavía.</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map(
        (s) => `
        <tr>
          <td><strong>${esc(s.email)}</strong></td>
          <td>${esc(s.full_name || "—")}</td>
          <td>${esc(s.source)}</td>
          <td><span class="status-badge ${s.is_active ? "disponible" : "cancelado"}">${s.is_active ? "Activo" : "Baja"}</span></td>
          <td class="muted" style="font-size:12px">${esc(s.created_at)}</td>
          <td><button type="button" class="btn btn-danger btn-sm" data-del-promo="${s.id}">Eliminar</button></td>
        </tr>`
      )
      .join("");
  }

  function renderManageArtworks() {
    updateArtCounts();
    const q = document.getElementById("manage-art-search").value.trim().toLowerCase();
    const list = state.artworks.filter((a) => {
      if (!q) return true;
      return `${a.title} ${a.category} ${a.dimensions} ${a.status} ${a.creation_year || ""} ${a.certificate_folio || ""}`
        .toLowerCase()
        .includes(q);
    });
    const tbody = document.getElementById("manage-artworks-tbody");
    tbody.innerHTML = list
      .map(
        (a) => `
        <tr>
          <td>
            <div class="table-art-cell">
              <img class="table-thumb" src="${a.thumb_url}" alt="${esc(a.title)}" loading="lazy" decoding="async" width="52" height="44">
              <div>
                <strong>${esc(a.title)}</strong>
                <div class="muted" style="font-size:11px">${esc(a.technique)}${a.creation_year ? ` · ${esc(a.creation_year)}` : ""}</div>
                ${a.certificate_folio ? `<div class="muted" style="font-size:10.5px;font-family:monospace">Folio: ${esc(a.certificate_folio)}</div>` : ""}
              </div>
            </div>
          </td>
          <td>${esc(a.category)}</td>
          <td>${esc(a.dimensions)}</td>
          <td>
            <strong>${a.status === "exhibicion" ? "—" : fmtMXN(a.price_mxn)}</strong>
            ${a.status !== "exhibicion" && a.base_price_mxn != null && Math.abs(a.price_mxn - a.base_price_mxn) >= 1
              ? `<div class="muted" style="font-size:11px">Neto: ${fmtMXN(a.base_price_mxn)}</div>`
              : ""}
          </td>
          <td><span class="status-badge ${a.status}">${statusLabel(a.status)}</span></td>
          <td>${a.featured ? "Sí" : "No"}</td>
          <td>
            <div class="table-actions">
              <button type="button" class="btn btn-gold-outline btn-sm" data-cert-art="${a.id}" title="Descargar certificado de autenticidad y ficha técnica en PDF">Certificado PDF</button>
              <button class="btn btn-outline btn-sm" data-edit-art="${a.id}">Editar</button>
              <button class="btn btn-danger btn-sm" data-del-art="${a.id}">Eliminar</button>
            </div>
          </td>
        </tr>`
      )
      .join("");
  }

  async function downloadCertificatePdf(artworkId, orderId, btn) {
    const prevText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Generando…";
    }
    try {
      const qs = orderId ? `?order_id=${encodeURIComponent(orderId)}` : "";
      const res = await fetch(`/api/manage/artworks/${artworkId}/certificate.pdf${qs}`, {
        credentials: "same-origin",
      });
      if (!res.ok) {
        let msg = "No se pudo generar el certificado PDF.";
        try {
          const data = await res.json();
          if (data && data.error) msg = data.error;
        } catch (_) {}
        toast(msg, "error");
        return;
      }
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition") || "";
      const match = cd.match(/filename="?([^";]+)"?/i);
      const filename = match ? match[1] : `Certificado-obra-${artworkId}.pdf`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      toast("Certificado PDF descargado.", "success");
    } catch (err) {
      toast(err.message || "Error al descargar el certificado PDF.", "error");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = prevText;
      }
    }
  }

  const FULL_CROP_CORNERS = [
    [0, 0],
    [1, 0],
    [1, 1],
    [0, 1],
  ];

  function resetCropEditor() {
    state.cropDetectSeq += 1;
    state.cropFile = null;
    state.cropImage = null;
    state.cropCorners = null;
    state.cropDragIdx = -1;
    if (state.cropObjectUrl) {
      URL.revokeObjectURL(state.cropObjectUrl);
      state.cropObjectUrl = "";
    }
    const wrap = document.getElementById("af-crop-preview-wrap");
    if (wrap) wrap.classList.add("hidden");
    const chk = document.getElementById("af-auto-crop");
    if (chk) chk.checked = true;
  }

  function renderCropCanvas() {
    const canvas = document.getElementById("af-crop-canvas");
    const img = state.cropImage;
    if (!canvas || !img) return;
    const maxW = 460;
    const maxH = 300;
    const scale = Math.min(maxW / Math.max(1, img.naturalWidth), maxH / Math.max(1, img.naturalHeight), 1);
    const cw = Math.max(120, Math.round(img.naturalWidth * scale));
    const ch = Math.max(90, Math.round(img.naturalHeight * scale));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, cw, ch);
    ctx.drawImage(img, 0, 0, cw, ch);

    const corners = state.cropCorners || FULL_CROP_CORNERS;
    const pts = corners.map(([x, y]) => [x * cw, y * ch]);

    // Máscara oscura fuera del polígono seleccionado
    ctx.save();
    ctx.fillStyle = "rgba(10, 9, 8, 0.58)";
    ctx.beginPath();
    ctx.rect(0, 0, cw, ch);
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < 4; i++) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.closePath();
    ctx.fill("evenodd");
    ctx.restore();

    // Contorno dorado nítido
    ctx.save();
    ctx.strokeStyle = "#e5c890";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < 4; i++) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.closePath();
    ctx.stroke();

    // Esquinas arrastrables
    pts.forEach(([px, py], idx) => {
      const active = state.cropDragIdx === idx;
      ctx.beginPath();
      ctx.arc(px, py, active ? 11 : 9, 0, Math.PI * 2);
      ctx.fillStyle = active ? "#fff2d1" : "#c9a66b";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#161411";
      ctx.stroke();
    });
    ctx.restore();
  }

  async function runAutoCropDetection() {
    if (!state.cropFile) return;
    const statusEl = document.getElementById("af-crop-status");
    const seq = ++state.cropDetectSeq;
    if (statusEl) statusEl.textContent = "Detectando bordes de la obra…";
    try {
      const fd = new FormData();
      fd.append("image", state.cropFile);
      const res = await api("/api/manage/artworks/detect-crop", { method: "POST", body: fd });
      if (seq !== state.cropDetectSeq) return;
      if (res && Array.isArray(res.corners) && res.corners.length === 4) {
        state.cropCorners = res.corners.map((p) => [Number(p[0]), Number(p[1])]);
        renderCropCanvas();
        if (statusEl) {
          statusEl.textContent = res.detected
            ? "Bordes detectados — arrastra las esquinas si quieres ajustar"
            : "No se detectó pared — arrastra las esquinas si deseas recortar";
        }
      }
    } catch (err) {
      if (seq !== state.cropDetectSeq) return;
      state.cropCorners = FULL_CROP_CORNERS.map((p) => [...p]);
      renderCropCanvas();
      if (statusEl) statusEl.textContent = err.message || "Ajusta las esquinas manualmente";
    }
  }

  function handleCropFileSelected(file) {
    resetCropEditor();
    if (!file) return;
    state.cropFile = file;
    const wrap = document.getElementById("af-crop-preview-wrap");
    const statusEl = document.getElementById("af-crop-status");
    const objUrl = URL.createObjectURL(file);
    state.cropObjectUrl = objUrl;
    const img = new Image();
    img.onload = () => {
      if (state.cropObjectUrl !== objUrl) return;
      state.cropImage = img;
      state.cropCorners = FULL_CROP_CORNERS.map((p) => [...p]);
      if (wrap) wrap.classList.remove("hidden");
      renderCropCanvas();
      const autoChk = document.getElementById("af-auto-crop");
      if (autoChk && autoChk.checked) {
        runAutoCropDetection();
      } else if (statusEl) {
        statusEl.textContent = "Sin recorte automático";
      }
    };
    img.onerror = () => {
      resetCropEditor();
    };
    img.src = objUrl;
  }

  function bindCropCanvasEvents() {
    const canvas = document.getElementById("af-crop-canvas");
    if (!canvas) return;
    const getNormPos = (ev) => {
      const rect = canvas.getBoundingClientRect();
      return [
        Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width))),
        Math.max(0, Math.min(1, (ev.clientY - rect.top) / Math.max(1, rect.height))),
      ];
    };
    canvas.addEventListener("pointerdown", (ev) => {
      if (!state.cropImage || !state.cropCorners) return;
      const rect = canvas.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      const py = ev.clientY - rect.top;
      let bestIdx = -1;
      let bestDist = 28;
      state.cropCorners.forEach(([nx, ny], idx) => {
        const d = Math.hypot(nx * rect.width - px, ny * rect.height - py);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = idx;
        }
      });
      if (bestIdx !== -1) {
        ev.preventDefault();
        state.cropDragIdx = bestIdx;
        canvas.setPointerCapture(ev.pointerId);
        renderCropCanvas();
      }
    });
    canvas.addEventListener("pointermove", (ev) => {
      if (state.cropDragIdx === -1 || !state.cropCorners) return;
      ev.preventDefault();
      state.cropCorners[state.cropDragIdx] = getNormPos(ev);
      const autoChk = document.getElementById("af-auto-crop");
      if (autoChk && !autoChk.checked) autoChk.checked = true;
      renderCropCanvas();
    });
    const endDrag = () => {
      if (state.cropDragIdx === -1) return;
      state.cropDragIdx = -1;
      renderCropCanvas();
    };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);
  }

  function calcFinalMpPrice(netPrice) {
    const base = Number(netPrice || 0);
    if (!Number.isFinite(base) || base <= 0) return 0;
    const fee = state.config.mp_fee || { enabled: true, percent: 3.49, fixed_mxn: 4.0, iva_percent: 16 };
    if (fee.enabled === false) return Math.round(base * 100) / 100;
    const pct = Math.max(0, Math.min(35, Number(fee.percent ?? 3.49)));
    const fixed = Math.max(0, Math.min(500, Number(fee.fixed_mxn ?? 4.0)));
    const iva = Math.max(0, Math.min(30, Number(fee.iva_percent ?? 16)));
    const r = (pct / 100) * (1 + iva / 100);
    const f = fixed * (1 + iva / 100);
    if (r >= 0.9) return base;
    return Math.ceil((base + f) / (1 - r));
  }

  function updateArtworkFinalPricePreview() {
    const el = document.getElementById("af-price-final-preview");
    if (!el) return;
    const status = document.getElementById("af-status")?.value || "disponible";
    if (status === "exhibicion") {
      el.textContent = "Solo exhibición (no se publica precio).";
      return;
    }
    const raw = parseFloat(document.getElementById("af-price")?.value || "");
    if (!Number.isFinite(raw) || raw <= 0) {
      el.textContent = "";
      return;
    }
    const fee = state.config.mp_fee || { enabled: true };
    if (fee.enabled === false) {
      el.textContent = `Precio público final: ${fmtMXN(raw)} MXN (comisión MP desactivada).`;
      return;
    }
    const finalPrice = calcFinalMpPrice(raw);
    el.textContent = `Precio público final (con comisión MP): ${fmtMXN(finalPrice)} MXN`;
  }

  function openArtworkForm(art = null) {
    document.getElementById("af-error").classList.add("hidden");
    document.getElementById("artwork-form").reset();
    resetCropEditor();
    document.getElementById("af-id").value = art ? art.id : "";
    document.getElementById("art-form-heading").textContent = art ? "Editar obra" : "Nueva obra";
    document.getElementById("af-title").value = art ? art.title : "";
    document.getElementById("af-dimensions").value = art ? art.dimensions : "";
    document.getElementById("af-price").value = art
      ? (art.base_price_mxn != null ? art.base_price_mxn : art.price_mxn)
      : "";
    document.getElementById("af-category").value = art ? art.category : (state.config.categories[0] || "");
    const newCatInp = document.getElementById("af-category-new");
    if (newCatInp) {
      newCatInp.value = "";
      newCatInp.classList.add("hidden");
      newCatInp.required = false;
    }
    document.getElementById("af-status").value = art ? art.status : "disponible";
    document.getElementById("af-price").required = (art ? art.status : "disponible") !== "exhibicion";
    document.getElementById("af-technique").value = art ? art.technique : "Óleo sobre lienzo";
    document.getElementById("af-year").value = art ? (art.creation_year || "") : "";
    document.getElementById("af-artist").value = art
      ? art.artist
      : (state.config.artist?.name || "Humberto Batista Galán");
    document.getElementById("af-description").value = art ? art.description : "";
    document.getElementById("af-featured").checked = Boolean(art && art.featured);
    const statusBox = document.getElementById("af-upload-status");
    if (statusBox) statusBox.classList.add("hidden");
    const submitBtn = document.getElementById("af-submit-btn");
    const cancelBtn = document.getElementById("af-cancel-btn");
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Guardar obra";
    }
    if (cancelBtn) cancelBtn.disabled = false;
    updateArtworkFinalPricePreview();
    openModal("artwork-form-modal");
  }

  async function saveArtworkForm(e) {
    e.preventDefault();
    const submitBtn = document.getElementById("af-submit-btn");
    const cancelBtn = document.getElementById("af-cancel-btn");
    const statusBox = document.getElementById("af-upload-status");
    const statusText = document.getElementById("af-upload-status-text");
    if (submitBtn && submitBtn.disabled) return;

    const errEl = document.getElementById("af-error");
    errEl.classList.add("hidden");

    const id = document.getElementById("af-id").value;
    const catSelVal = document.getElementById("af-category").value;
    const catNewInput = document.getElementById("af-category-new");
    const finalCategory = catSelVal === "__new__" ? catNewInput.value.trim() : catSelVal;
    if (catSelVal === "__new__" && finalCategory.length < 2) {
      errEl.textContent = "Escribe el nombre de la nueva categoría (mínimo 2 caracteres).";
      errEl.classList.remove("hidden");
      return;
    }

    const fd = new FormData();
    fd.append("title", document.getElementById("af-title").value.trim());
    fd.append("dimensions", document.getElementById("af-dimensions").value.trim());
    fd.append("price_mxn", document.getElementById("af-price").value);
    fd.append("category", finalCategory);
    fd.append("status", document.getElementById("af-status").value);
    fd.append("technique", document.getElementById("af-technique").value.trim());
    fd.append("creation_year", document.getElementById("af-year").value.trim());
    fd.append("artist", document.getElementById("af-artist").value.trim());
    fd.append("description", document.getElementById("af-description").value.trim());
    fd.append("featured", document.getElementById("af-featured").checked ? "true" : "false");

    const fileInput = document.getElementById("af-image");
    const hasNewImage = Boolean(fileInput.files && fileInput.files[0]);
    if (hasNewImage) {
      fd.append("image", fileInput.files[0]);
      const autoCrop = document.getElementById("af-auto-crop")?.checked !== false;
      fd.append("auto_crop", autoCrop ? "true" : "false");
      if (autoCrop && Array.isArray(state.cropCorners) && state.cropCorners.length === 4) {
        fd.append("crop_corners", JSON.stringify(state.cropCorners));
      }
    } else if (!id) {
      errEl.textContent = "Debes seleccionar una imagen para la nueva obra.";
      errEl.classList.remove("hidden");
      return;
    }

    const progressLabel = hasNewImage
      ? "Subiendo y procesando imagen en máxima calidad…"
      : "Guardando cambios…";
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = hasNewImage ? "Subiendo imagen…" : "Guardando…";
    }
    if (cancelBtn) cancelBtn.disabled = true;
    if (statusText) statusText.textContent = progressLabel;
    if (statusBox) statusBox.classList.remove("hidden");

    try {
      if (id) {
        await api(`/api/manage/artworks/${id}`, { method: "PUT", body: fd });
        toast("Obra actualizada.", "success");
      } else {
        await api("/api/manage/artworks", { method: "POST", body: fd });
        toast("Obra agregada al catálogo.", "success");
      }
      closeModal("artwork-form-modal");
      await loadArtworks();
      renderManageArtworks();
      await loadManageCategories();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      if (statusBox) statusBox.classList.add("hidden");
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Guardar obra";
      }
      if (cancelBtn) cancelBtn.disabled = false;
    }
  }

  async function deleteArtwork(artworkId) {
    openConfirmDeleteModal(artworkId, "soft");
  }

  async function loadManageOrders() {
    const wrap = document.getElementById("manage-orders-list");
    try {
      const res = await api("/api/manage/orders");
      state.manageOrders = res.orders || [];
      if (!state.manageOrders.length) {
        wrap.innerHTML = `<div class="empty-state">Todavía no hay pedidos registrados.</div>`;
        return;
      }
      wrap.innerHTML = state.manageOrders.map((o) => renderOrderCard(o, true)).join("");
    } catch (err) {
      wrap.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
    }
  }

  async function saveSettings(e) {
    e.preventDefault();
    try {
      const res = await api("/api/manage/settings", {
        method: "PUT",
        json: {
          gallery_name: document.getElementById("set-name").value.trim(),
          gallery_tagline: document.getElementById("set-tagline").value.trim(),
          shipping_flat_mxn: 0,
          contact_email: document.getElementById("set-email").value.trim(),
          require_login: document.getElementById("set-require-login").checked,
          require_email_verification: document.getElementById("set-require-email-otp").checked,
          artist_name: document.getElementById("set-artist-name").value.trim(),
          artist_location: document.getElementById("set-artist-location").value.trim(),
          artist_subtitle: document.getElementById("set-artist-subtitle").value.trim(),
          artist_quote: document.getElementById("set-artist-quote").value.trim(),
          artist_bio: document.getElementById("set-artist-bio").value.trim(),
          social_facebook: document.getElementById("set-social-facebook").value.trim(),
          social_tiktok: document.getElementById("set-social-tiktok").value.trim(),
          social_youtube: document.getElementById("set-social-youtube").value.trim(),
          origin_name: document.getElementById("set-origin-name").value.trim(),
          origin_phone: document.getElementById("set-origin-phone").value.trim(),
          origin_postal_code: document.getElementById("set-origin-cp").value.replace(/\D/g, ""),
          origin_district: document.getElementById("set-origin-district").value.trim(),
          origin_street: document.getElementById("set-origin-street").value.trim(),
          origin_number: document.getElementById("set-origin-number").value.trim(),
          origin_city: document.getElementById("set-origin-city").value.trim(),
          origin_state: document.getElementById("set-origin-state").value.trim().toUpperCase(),
          shipping_insured_default: document.getElementById("set-shipping-insured-default").checked,
          auto_generate_label: document.getElementById("set-auto-generate-label").checked,
          mp_fee_pass_through: document.getElementById("set-mp-fee-enabled")?.checked !== false,
          mp_fee_percent: parseFloat(document.getElementById("set-mp-fee-pct")?.value || "3.49"),
          mp_fee_fixed_mxn: parseFloat(document.getElementById("set-mp-fee-fixed")?.value || "4.00"),
          mp_fee_iva_percent: parseFloat(document.getElementById("set-mp-fee-iva")?.value || "16"),
          meta_pixel_id: (document.getElementById("set-meta-pixel")?.value || "").trim(),
          tiktok_pixel_id: (document.getElementById("set-tiktok-pixel")?.value || "").trim(),
        },
      });
      state.config = { ...state.config, ...res.settings };
      applyBranding();
      state.lastQuotedKey = "";
      state.shippingRates = [];
      state.selectedRate = null;
      await loadArtworks();
      renderManageArtworks();
      toast("Configuración guardada.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ---- Admin Users ----
  async function loadAdminUsers() {
    try {
      const res = await api("/api/admin/users");
      state.manageUsers = res.users || [];
      const tbody = document.getElementById("manage-users-tbody");
      tbody.innerHTML = state.manageUsers
        .map(
          (u) => `
          <tr>
            <td><strong>${esc(u.full_name)}</strong></td>
            <td>${esc(u.username)}</td>
            <td>${esc(u.email)}</td>
            <td><span class="role-badge">${esc(u.role_label)}</span></td>
            <td><span class="status-badge ${u.is_active ? "disponible" : "cancelado"}">${u.is_active ? "Activa" : "Inactiva"}</span></td>
            <td><button class="btn btn-outline btn-sm" data-edit-user="${u.id}">Editar</button></td>
          </tr>`
        )
        .join("");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function openUserForm(user = null) {
    state.editingUserId = user ? user.id : null;
    document.getElementById("uf-error").classList.add("hidden");
    document.getElementById("user-form").reset();
    document.getElementById("uf-id").value = user ? user.id : "";
    document.getElementById("user-form-heading").textContent = user ? "Editar usuario" : "Nuevo usuario";
    document.getElementById("uf-name").value = user ? user.full_name : "";
    document.getElementById("uf-username").value = user ? user.username : "";
    document.getElementById("uf-email").value = user ? user.email : "";
    document.getElementById("uf-role").value = user ? user.role : "cliente";
    document.getElementById("uf-active").checked = user ? Boolean(user.is_active) : true;
    document.getElementById("uf-ident-row").classList.toggle("hidden", Boolean(user));
    document.getElementById("uf-username").required = !user;
    document.getElementById("uf-email").required = !user;
    document.getElementById("uf-password").required = !user;
    document.getElementById("uf-password-label").textContent = user
      ? "Nueva contraseña (opcional)"
      : "Contraseña (mín. 8 caracteres)";
    document.getElementById("uf-active-row").classList.toggle("hidden", !user);
    openModal("user-form-modal");
  }

  async function saveUserForm(e) {
    e.preventDefault();
    const errEl = document.getElementById("uf-error");
    errEl.classList.add("hidden");

    const id = document.getElementById("uf-id").value;
    const payload = {
      full_name: document.getElementById("uf-name").value.trim(),
      role: document.getElementById("uf-role").value,
    };
    const pw = document.getElementById("uf-password").value;
    if (pw) payload.password = pw;

    try {
      if (id) {
        payload.is_active = document.getElementById("uf-active").checked;
        await api(`/api/admin/users/${id}`, { method: "PATCH", json: payload });
        toast("Usuario actualizado.", "success");
      } else {
        payload.username = document.getElementById("uf-username").value.trim();
        payload.email = document.getElementById("uf-email").value.trim();
        await api("/api/admin/users", { method: "POST", json: payload });
        toast("Usuario creado.", "success");
      }
      closeModal("user-form-modal");
      await loadAdminUsers();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  }

  // ---- Modal Helpers ----
  function openModal(id) {
    document.getElementById(id).classList.remove("hidden");
  }

  function closeModal(id) {
    document.getElementById(id).classList.add("hidden");
    if (id === "artwork-modal") setModalZoom(1);
  }

  // ---- Event Wiring ----
  function bindEvents() {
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
        state.user = res.user;
        state.forgotIdentifier = "";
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
      if (alreadyInCart) closeModal("artwork-modal");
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

  init();
})();
