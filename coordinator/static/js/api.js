// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Fetch wrapper: JSON in and out, the CSRF header on every request, and a hook for an expired login.
let onAuthLost = () => {};
export function setAuthLost(fn) { onAuthLost = fn; }

export async function api(path, opts = {}) {
  const headers = Object.assign({ "X-Requested-With": "oepl2" }, opts.headers || {});
  let body = opts.body;
  if (body !== undefined && !(body instanceof FormData) && !(body instanceof Blob) && typeof body !== "string") {
    body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, { method: opts.method || "GET", headers, body, credentials: "same-origin", signal: opts.signal });
  if (r.status === 401 && !path.startsWith("/api/auth/")) onAuthLost();
  if (opts.raw) {
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.error || r.statusText);
    }
    return r;
  }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText || "request failed");
  return j;
}
export const get = p => api(p);
export const post = (p, b = {}) => api(p, { method: "POST", body: b });
export const patch = (p, b = {}) => api(p, { method: "PATCH", body: b });
export const put = (p, b = {}) => api(p, { method: "PUT", body: b });
export const del = p => api(p, { method: "DELETE" });
