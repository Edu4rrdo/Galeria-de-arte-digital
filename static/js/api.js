/** Cliente HTTP Fetch centralizado con manejo automático de JSON, cookies de sesión y cabecera X-CSRF-Token. */

import { state } from "./state.js";

export async function api(url, options = {}) {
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
