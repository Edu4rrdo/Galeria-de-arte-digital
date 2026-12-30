/** Identidad visual, sala virtual museográfica, catálogo con filtros, favoritos, escala en sala y visor con zoom. */

import { esc, fmtMXN, fmtMXNHtml, hooks, openModal, safeUrl, state, statusLabel, toast, updateCartBadge } from "./state.js";
import { api } from "./api.js";

const prefetchedUrls = new Set();
const loadedImageUrls = new Set();
let detailLoadSeq = 0;
let lightboxLoadSeq = 0;

export function prefetchArtworkHighRes(artworkId) {
  if (typeof navigator !== "undefined" && navigator.connection?.saveData) return;
  const art = state.artworks.find((a) => a.id === Number(artworkId));
  if (!art) return;
  const url = safeUrl(art.detail_url || art.image_url || "");
  if (!url || url === "#" || prefetchedUrls.has(url)) return;
  prefetchedUrls.add(url);
  const img = new Image();
  img.decoding = "async";
  img.onload = () => loadedImageUrls.add(url);
  img.onerror = () => prefetchedUrls.delete(url);
  img.src = url;
}

function attachCardPrefetchListeners(rootEl, selector) {
  if (!rootEl) return;
  rootEl.querySelectorAll(selector).forEach((el) => {
    const trigger = () => prefetchArtworkHighRes(el.dataset.artworkId);
    el.addEventListener("pointerenter", trigger, { passive: true });
    el.addEventListener("touchstart", trigger, { passive: true });
  });
}

export function applyBranding() {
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

export function renderSocialLinks() {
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

export function renderArtistIntro() {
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

export function fillCategorySelects() {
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

export async function loadArtworks() {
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

export function getRoomArtworks() {
  if (state.roomName === "Todas las Salas") return state.artworks;
  if (state.roomName === "Obras Destacadas") return state.artworks.filter((a) => a.featured);
  return state.artworks.filter((a) => a.category === state.roomName);
}

export function renderRoomTabs() {
  const tabs = ["Todas las Salas", "Obras Destacadas", ...(state.config.categories || [])];
  const container = document.getElementById("room-tabs");
  container.innerHTML = tabs
    .map(
      (t) =>
        `<button class="room-tab ${t === state.roomName ? "active" : ""}" data-room="${esc(t)}">${esc(t)}</button>`
    )
    .join("");
}

export function renderVirtualRoom() {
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
  document.getElementById("exhibit-price").innerHTML =
    art.status === "exhibicion" ? "Solo exhibición" : fmtMXNHtml(art.price_mxn);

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
      <button class="thumb-item ${idx === state.roomIndex ? "active" : ""}" data-thumb-idx="${idx}" data-artwork-id="${item.id}" title="${esc(item.title)}">
        <img src="${esc(safeUrl(item.thumb_url))}" alt="${esc(item.title)}" loading="lazy" decoding="async" width="78" height="62">
      </button>`
    )
    .join("");
  attachCardPrefetchListeners(strip, ".thumb-item[data-artwork-id]");

  const activeThumb = strip.querySelector(".thumb-item.active");
  if (activeThumb && typeof strip.scrollTo === "function") {
    const targetLeft = activeThumb.offsetLeft - (strip.clientWidth - activeThumb.clientWidth) / 2;
    strip.scrollTo({ left: Math.max(0, targetLeft), behavior: "smooth" });
  }
}

export function stepRoom(delta) {
  const list = getRoomArtworks();
  if (!list.length) return;
  state.roomIndex = (state.roomIndex + delta + list.length) % list.length;
  renderVirtualRoom();
}

export function renderCatalogHero() {
  const featured = state.artworks.find((a) => a.featured) || state.artworks[0];
  if (!featured) return;
  const heroImg = document.getElementById("hero-art-img");
  heroImg.src = safeUrl(featured.thumb_url);
  heroImg.alt = featured.title;
  document.getElementById("hero-art-title").textContent = featured.title;
  document.getElementById("hero-art-price").innerHTML =
    featured.status === "exhibicion" ? "Solo exhibición" : fmtMXNHtml(featured.price_mxn);
  document.getElementById("hero-featured-btn").onclick = () => openArtworkDetail(featured.id);
  const heroWrap = document.getElementById("catalog-hero-art");
  heroWrap.dataset.artworkId = String(featured.id);
  heroWrap.onclick = () => openArtworkDetail(featured.id);
  if (!heroWrap.dataset.prefetchBound) {
    heroWrap.dataset.prefetchBound = "1";
    const trigger = () => prefetchArtworkHighRes(heroWrap.dataset.artworkId);
    heroWrap.addEventListener("pointerenter", trigger, { passive: true });
    heroWrap.addEventListener("touchstart", trigger, { passive: true });
  }
}

export function getFilteredCatalog() {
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

export function renderCatalog() {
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
    .map((art, idx) => {
      const inCart = state.cart.includes(art.id);
      const btnLabel =
        art.status !== "disponible"
          ? art.status === "vendida"
            ? "Vendida"
            : art.status === "exhibicion"
              ? "Exhibición"
              : "Reservada"
          : inCart ? "En carrito" : "Agregar";
      const priceDisplay = art.status === "exhibicion" ? "Solo exhibición" : fmtMXNHtml(art.price_mxn);
      const imgAttrs =
        idx < 2
          ? 'decoding="async" fetchpriority="high"'
          : idx < 4
            ? 'decoding="async"'
            : 'loading="lazy" decoding="async"';
      return `
      <article class="art-card" data-artwork-id="${art.id}">
        <div class="art-card-media" data-open-art="${art.id}">
          <img src="${esc(safeUrl(art.thumb_url))}" alt="${esc(art.title)} — ${esc(art.artist)}" ${imgAttrs}>
          <div class="art-card-badges">
            <span class="status-badge ${esc(art.status)}">${esc(statusLabel(art.status))}</span>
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
  attachCardPrefetchListeners(grid, ".art-card[data-artwork-id]");
}

export const ROOM_CALIBRATION = {
  sofaWidthCm: 220,
  roomWidthCm: 410.45,
  roomHeightCm: 273.63,
  sofaCenterXPct: 50.07,
  sofaTopFromBottomCm: 100.70,
};

export function parseArtworkDimensionsCm(dimText, imgAspect = 1) {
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

export function applyRoomScale(art) {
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

export function openArtworkDetail(artworkId, preserveMode = false, navOpts = {}) {
  const art = state.artworks.find((a) => a.id === artworkId);
  if (!art) return;
  const modalEl = document.getElementById("artwork-modal");
  const wasClosed = !modalEl || modalEl.classList.contains("hidden");
  if (wasClosed && !navOpts.skipHistory) {
    state.artworkReturnView = state.activeView || "gallery";
    state.artworkReturnPath = window.location.pathname.startsWith("/obra/")
      ? (state.artworkReturnPath || "/galeria")
      : (window.location.pathname || "/galeria");
  }
  state.detailArtwork = art;

  const modalImg = document.getElementById("modal-art-img");
  const thumbSrc = safeUrl(art.thumb_url || art.detail_url || art.image_url);
  const detailSrc = safeUrl(art.detail_url || art.image_url || art.thumb_url);
  const dSeq = ++detailLoadSeq;
  modalImg.decoding = "async";
  modalImg.alt = `${art.title} — obra original de ${art.artist}`;
  if (detailSrc === thumbSrc || loadedImageUrls.has(detailSrc)) {
    modalImg.src = detailSrc;
  } else {
    modalImg.src = thumbSrc;
    const hiRes = new Image();
    hiRes.decoding = "async";
    hiRes.onload = () => {
      loadedImageUrls.add(detailSrc);
      if (dSeq === detailLoadSeq && state.detailArtwork && state.detailArtwork.id === art.id) {
        modalImg.src = detailSrc;
      }
    };
    hiRes.src = detailSrc;
  }
  const roomImg = document.getElementById("modal-room-img");
  roomImg.decoding = "async";
  roomImg.alt = `${art.title} en ambiente real`;
  roomImg.onload = () => {
    if (state.detailArtwork && state.detailArtwork.id === art.id) {
      applyRoomScale(art);
    }
  };
  roomImg.src = detailSrc;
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
  document.getElementById("modal-art-price").innerHTML =
    art.status === "exhibicion" ? "Solo exhibición" : fmtMXNHtml(art.price_mxn);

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
  const galleryName = state.config.gallery_name || "Galería Galán";
  document.title = `${art.title} — ${galleryName} · Galán Arte`;
  if (!navOpts.skipHistory) {
    hooks.syncArtworkUrl?.(art, { replace: Boolean(navOpts.replace) });
  }
  window.GalanPixels?.viewContent(art);
  const closeBtn = document.querySelector("#artwork-modal .modal-close");
  if (closeBtn) closeBtn.focus();
}

export function syncOpenDetailModalButtons() {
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

export function applyZoom(stageEl, imgEl, levelEl, scale, originX = 50, originY = 50) {
  const clamped = Math.min(3.5, Math.max(1, Math.round(scale * 10) / 10));
  imgEl.style.transformOrigin = `${originX}% ${originY}%`;
  imgEl.style.transform = clamped > 1 ? `scale(${clamped})` : "scale(1)";
  stageEl.classList.toggle("is-zoomed", clamped > 1);
  if (levelEl) levelEl.textContent = `${Math.round(clamped * 100)}%`;
  return clamped;
}

export function setModalZoom(scale, originX = 50, originY = 50) {
  const stage = document.getElementById("modal-zoom-stage");
  const img = document.getElementById("modal-art-img");
  const label = document.getElementById("zoom-level-label");
  if (!stage || !img) return;
  state.modalZoom = applyZoom(stage, img, label, scale, originX, originY);
}

export function setLbZoom(scale, originX = 50, originY = 50) {
  const stage = document.getElementById("zoom-lb-stage");
  const img = document.getElementById("zoom-lb-img");
  const label = document.getElementById("zoom-lb-level");
  if (!stage || !img) return;
  state.lbZoom = applyZoom(stage, img, label, scale, originX, originY);
}

export function openFullscreenZoom() {
  if (!state.detailArtwork) return;
  const art = state.detailArtwork;
  const lightboxEl = document.getElementById("zoom-lightbox");
  const lbImg = document.getElementById("zoom-lb-img");
  const detailSrc = safeUrl(art.detail_url || art.image_url || art.thumb_url);
  const originalSrc = safeUrl(art.original_url || art.detail_url || art.image_url);
  const lbSeq = ++lightboxLoadSeq;
  lbImg.decoding = "async";
  lbImg.alt = `${art.title} — obra original de ${art.artist}`;
  document.getElementById("zoom-lb-title").textContent = `${art.title} (${art.dimensions})`;
  setLbZoom(1);
  lightboxEl.classList.remove("hidden");
  if (loadedImageUrls.has(originalSrc) || originalSrc === detailSrc) {
    lbImg.src = originalSrc;
  } else {
    lbImg.src = detailSrc;
    const orig = new Image();
    orig.decoding = "async";
    orig.onload = () => {
      loadedImageUrls.add(originalSrc);
      if (
        lbSeq === lightboxLoadSeq &&
        state.detailArtwork &&
        state.detailArtwork.id === art.id &&
        !lightboxEl.classList.contains("hidden")
      ) {
        lbImg.src = originalSrc;
      }
    };
    orig.src = originalSrc;
  }
}

export function closeFullscreenZoom() {
  document.getElementById("zoom-lightbox").classList.add("hidden");
  setLbZoom(1);
}

export function bindZoomStage(stageId, imgId, getZoom, setZoom) {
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

export function stepDetailModal(delta) {
  if (!state.detailArtwork || !state.artworks.length) return;
  const pool = state.activeView === "gallery" ? getRoomArtworks() : getFilteredCatalog();
  const list = pool.length ? pool : state.artworks;
  const idx = list.findIndex((a) => a.id === state.detailArtwork.id);
  const nextIdx = idx === -1 ? 0 : (idx + delta + list.length) % list.length;
  openArtworkDetail(list[nextIdx].id, true, { replace: true });
}

export function setDetailVisualMode(mode) {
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

export async function toggleFavorite(artworkId) {
  if (!state.user) {
    toast("Inicia sesión para guardar obras favoritas.", "error");
    hooks.showAuthGate();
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
