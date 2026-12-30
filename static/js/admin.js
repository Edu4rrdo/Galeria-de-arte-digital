/** Panel de Gestión (métricas, obras, papelera 30 días, recorte, certificados PDF, pedidos, guías, promociones y usuarios). */

import { closeModal, esc, fmtMXN, isAdmin, openModal, safeUrl, state, statusLabel, toast } from "./state.js";
import { api } from "./api.js";
import { applyBranding, fillCategorySelects, loadArtworks, renderArtistIntro, renderRoomTabs, renderSocialLinks } from "./gallery.js";
import { renderOrderCard } from "./checkout.js";

export async function loadManageView() {
  switchManageTab(state.manageTab);
}

export async function switchManageTab(tab) {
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

export async function loadDashboardAndSettings() {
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

export async function loadManageCategories() {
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

export function renderManageCategories() {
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

export function switchArtSubtab(subtab) {
  state.manageArtSubtab = subtab === "trash" ? "trash" : "active";
  document.querySelectorAll("[data-art-subtab]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.artSubtab === state.manageArtSubtab);
  });
  const activeWrap = document.getElementById("manage-artworks-active-wrap");
  const trashWrap = document.getElementById("manage-artworks-trash-wrap");
  if (activeWrap) activeWrap.classList.toggle("hidden", state.manageArtSubtab !== "active");
  if (trashWrap) trashWrap.classList.toggle("hidden", state.manageArtSubtab !== "trash");
}

export function updateArtCounts() {
  const activeEl = document.getElementById("manage-active-count");
  const trashEl = document.getElementById("manage-trash-count");
  if (activeEl) activeEl.textContent = String(state.artworks.length);
  if (trashEl) trashEl.textContent = String(state.trashedArtworks.length);
}

export async function loadManageTrash() {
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

export function renderManageTrash() {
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
            <img class="trash-thumb" src="${esc(safeUrl(a.thumb_url))}" alt="${esc(a.title)}" loading="lazy" decoding="async" width="64" height="54">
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

export function openConfirmDeleteModal(artworkId, mode = "soft") {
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

export async function confirmPendingDelete() {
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

export async function restoreArtwork(artworkId) {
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

export async function loadManagePromos() {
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

export function renderManagePromos() {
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

export function renderManageArtworks() {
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
            <img class="table-thumb" src="${esc(safeUrl(a.thumb_url))}" alt="${esc(a.title)}" loading="lazy" decoding="async" width="52" height="44">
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
        <td><span class="status-badge ${esc(a.status)}">${esc(statusLabel(a.status))}</span></td>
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

export async function downloadCertificatePdf(artworkId, orderId, btn) {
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

export const FULL_CROP_CORNERS = [
  [0, 0],
  [1, 0],
  [1, 1],
  [0, 1],
];

export function resetCropEditor() {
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

export function renderCropCanvas() {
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

export async function runAutoCropDetection() {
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

export function handleCropFileSelected(file) {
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

export function bindCropCanvasEvents() {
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

export function calcFinalMpPrice(netPrice) {
  const base = Math.round(Number(netPrice || 0) * 100) / 100;
  if (!Number.isFinite(base) || base <= 0) return 0;
  const fee = state.config.mp_fee || { enabled: true, percent: 3.49, fixed_mxn: 4.0, iva_percent: 16 };
  if (fee.enabled === false) return base;
  const pct = Math.max(0, Math.min(35, Number(fee.percent ?? 3.49)));
  const fixed = Math.max(0, Math.min(500, Number(fee.fixed_mxn ?? 4.0)));
  const iva = Math.max(0, Math.min(30, Number(fee.iva_percent ?? 16)));
  const r = (pct / 100) * (1 + iva / 100);
  const f = fixed * (1 + iva / 100);
  if (r >= 0.9) return base;
  const exactCents = Math.ceil(((base + f) / (1 - r)) * 100 - 1e-9);
  const commercialCents = Math.floor(exactCents / 1000) * 1000 + 999;
  return Math.round(commercialCents) / 100;
}

export function updateArtworkFinalPricePreview() {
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

export function openArtworkForm(art = null) {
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

export async function saveArtworkForm(e) {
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

export async function deleteArtwork(artworkId) {
  openConfirmDeleteModal(artworkId, "soft");
}

export async function loadManageOrders() {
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

export async function saveSettings(e) {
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

export async function loadAdminUsers() {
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

export function openUserForm(user = null) {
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

export async function saveUserForm(e) {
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
