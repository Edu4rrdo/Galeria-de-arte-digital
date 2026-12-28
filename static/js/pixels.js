(() => {
  "use strict";

  const body = document.body;
  const metaPixelId = (body?.dataset?.metaPixel || "").trim();
  const tiktokPixelId = (body?.dataset?.tiktokPixel || "").trim();

  const hasMeta = /^\d{5,25}$/.test(metaPixelId);
  const hasTiktok = /^[A-Za-z0-9]{6,40}$/.test(tiktokPixelId);

  // ---- Meta Pixel (Facebook / Instagram) ----
  if (hasMeta) {
    if (!window.fbq) {
      const n = function () {
        n.callMethod ? n.callMethod.apply(n, arguments) : n.queue.push(arguments);
      };
      if (!window._fbq) window._fbq = n;
      n.push = n;
      n.loaded = true;
      n.version = "2.0";
      n.queue = [];
      window.fbq = n;
      const script = document.createElement("script");
      script.async = true;
      script.src = "https://connect.facebook.net/en_US/fbevents.js";
      document.head.appendChild(script);
    }
    window.fbq("init", metaPixelId);
    window.fbq("track", "PageView");
  }

  // ---- TikTok Pixel ----
  if (hasTiktok) {
    if (!window.ttq) {
      const t = [];
      const methods = [
        "page",
        "track",
        "identify",
        "instances",
        "debug",
        "on",
        "off",
        "once",
        "ready",
        "alias",
        "group",
        "enableCookie",
        "disableCookie",
        "holdConsent",
        "revokeConsent",
        "grantConsent",
      ];
      t.methods = methods;
      t.setAndDefer = (obj, name) => {
        obj[name] = function () {
          obj.push([name].concat(Array.prototype.slice.call(arguments, 0)));
        };
      };
      methods.forEach((m) => t.setAndDefer(t, m));
      t.load = (id) => {
        t._i = t._i || {};
        t._i[id] = [];
        t._i[id]._u = "https://analytics.tiktok.com/i18n/pixel/events.js";
        t._t = t._t || {};
        t._t[id] = +new Date();
        t._o = t._o || {};
        t._o[id] = {};
        const script = document.createElement("script");
        script.async = true;
        script.src = `https://analytics.tiktok.com/i18n/pixel/events.js?sdkid=${encodeURIComponent(id)}&lib=ttq`;
        document.head.appendChild(script);
      };
      window.ttq = t;
    }
    window.ttq.load(tiktokPixelId);
    window.ttq.page();
  }

  function safeFbq(eventName, payload) {
    try {
      if (hasMeta && typeof window.fbq === "function") {
        window.fbq("track", eventName, payload || {});
      }
    } catch {
      // ignore adblocker / runtime errors
    }
  }

  function safeTtq(eventName, payload) {
    try {
      if (hasTiktok && window.ttq && typeof window.ttq.track === "function") {
        window.ttq.track(eventName, payload || {});
      }
    } catch {
      // ignore adblocker / runtime errors
    }
  }

  window.GalanPixels = {
    viewContent(art) {
      if (!art) return;
      const val = art.status === "exhibicion" ? 0 : Number(art.price_mxn || 0);
      safeFbq("ViewContent", {
        content_name: art.title || "",
        content_category: art.category || "",
        content_ids: [String(art.id || "")],
        content_type: "product",
        currency: "MXN",
        value: val,
      });
      safeTtq("ViewContent", {
        content_id: String(art.id || ""),
        content_name: art.title || "",
        content_type: "product",
        currency: "MXN",
        value: val,
      });
    },
    addToCart(art) {
      if (!art) return;
      const val = Number(art.price_mxn || 0);
      safeFbq("AddToCart", {
        content_name: art.title || "",
        content_ids: [String(art.id || "")],
        content_type: "product",
        currency: "MXN",
        value: val,
      });
      safeTtq("AddToCart", {
        content_id: String(art.id || ""),
        content_name: art.title || "",
        content_type: "product",
        currency: "MXN",
        value: val,
      });
    },
    initiateCheckout(items, total) {
      const val = Number(total || 0);
      const ids = Array.isArray(items) ? items.map((x) => String(x.id || "")) : [];
      safeFbq("InitiateCheckout", {
        content_ids: ids,
        content_type: "product",
        num_items: ids.length,
        currency: "MXN",
        value: val,
      });
      safeTtq("InitiateCheckout", {
        content_type: "product",
        currency: "MXN",
        value: val,
      });
    },
    purchase(order) {
      if (!order) return;
      const val = Number(order.total_mxn || 0);
      safeFbq("Purchase", {
        content_type: "product",
        currency: "MXN",
        value: val,
        order_id: order.order_code || "",
      });
      safeTtq("CompletePayment", {
        content_type: "product",
        currency: "MXN",
        value: val,
      });
    },
    lead(source) {
      safeFbq("Lead", { content_name: source || "vip_form" });
      safeTtq("SubmitForm", { content_name: source || "vip_form" });
    },
    completeRegistration() {
      safeFbq("CompleteRegistration", { status: true });
      safeTtq("CompleteRegistration", {});
    },
  };
})();
