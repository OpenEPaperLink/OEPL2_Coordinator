// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Small helpers shared by the views. No dependencies.

export const $ = (s, e = document) => e.querySelector(s);
export const $$ = (s, e = document) => [...e.querySelectorAll(s)];

export function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

export function debounce(fn, ms) {
  let t = null;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export function ago(t, now = Date.now() / 1000) {
  if (!t) return "never";
  const s = Math.max(0, Math.round(now - t));
  if (s < 5) return "just now";
  if (s < 60) return s + " s ago";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  return Math.floor(s / 86400) + " d ago";
}

export function clock(t) {
  return t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "–";
}

export function when(t) {
  return t ? new Date(t * 1000).toLocaleString() : "–";
}

// A relative time that the ticker keeps fresh: the HTML itself stays the same, so keyed re-rendering doesn't churn.
export function agoSpan(t) {
  return `<span class="ago" data-t="${t || 0}"></span>`;
}

// A time to come (a tag's next check-in), kept fresh the same way: "in 24 s", "in 3 min", then "any moment now"
export function untilSpan(t) {
  return `<span class="until" data-t="${t || 0}"></span>`;
}
function until(t, now) {
  const s = Math.round(t - now);
  if (s <= 0) return "any moment now";
  if (s < 60) return "in " + s + " s";
  if (s < 3600) return "in " + Math.round(s / 60) + " min";
  return "in " + Math.round(s / 3600) + " h";
}

export function tickAgo(root = document) {
  const now = Date.now() / 1000;
  for (const el of root.querySelectorAll(".until")) {
    const s = until(+el.dataset.t, now);
    if (el.textContent !== s) el.textContent = s;
  }
  for (const el of root.querySelectorAll(".ago")) {
    const t = +el.dataset.t;
    const s = ago(t, now);
    if (el.textContent !== s) el.textContent = s;
  }
  for (const el of root.querySelectorAll(".countdown")) {
    const left = Math.max(0, Math.round(+el.dataset.until - now));
    const s = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    if (el.textContent !== s) el.textContent = s;
  }
}

export function fromHTML(html) {
  const t = document.createElement("template");
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}

// Keyed list rendering: only elements whose HTML changed are replaced, and never one holding the focus.
export function keyed(container, list, keyOf, html) {
  const old = new Map();
  for (const el of [...container.children]) {
    if (el.dataset.k !== undefined) old.set(el.dataset.k, el);
    else el.remove();
  }
  let prev = null;
  for (const item of list) {
    const k = String(keyOf(item));
    const s = html(item);
    let el = old.get(k);
    if (el) {
      old.delete(k);
      if (el._h !== s && !el.contains(document.activeElement)) {
        const n = fromHTML(s);
        n.dataset.k = k;
        n._h = s;
        el.replaceWith(n);
        el = n;
      }
    } else {
      el = fromHTML(s);
      el.dataset.k = k;
      el._h = s;
    }
    const want = prev ? prev.nextElementSibling : container.firstElementChild;
    if (el !== want) container.insertBefore(el, want);
    prev = el;
  }
  for (const el of old.values()) el.remove();
  tickAgo(container);
}

// Something being typed or picked inside el holds the update back; a focused button (after a click, or a dialog
// that handed focus back) does not, or the list would stay stale until the next click elsewhere.
const EDITING = "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), select, textarea, [contenteditable]";
export function setHTML(el, html) {
  const a = document.activeElement;
  if (el._h === html || a && el.contains(a) && a.matches(EDITING) && el._h !== undefined) return false;
  el.innerHTML = html;
  el._h = html;
  tickAgo(el);
  return true;
}

export function toast(msg, kind = "") {
  let box = document.getElementById("toasts");
  if (!box) { box = document.createElement("div"); box.id = "toasts"; document.body.appendChild(box); }
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  box.appendChild(t);
  setTimeout(() => t.remove(), kind === "error" ? 6000 : 3500);
}

// ---- pairing code: 15 random letters + a Luhn mod 24 check letter (same as the tag and coordinator/proto.py)
const ALPHA = "abcdefghijkmnpqrstuvwxyz";
export function luhnCheck(d) {
  let factor = 2, sum = 0;
  for (let i = d.length - 1; i >= 0; i--) {
    const add = factor * ALPHA.indexOf(d[i]);
    factor = factor === 2 ? 1 : 2;
    sum = (sum + Math.floor(add / 24) + add % 24) % 24;
  }
  return ALPHA[(24 - sum) % 24];
}
// segmented tags show 16 digits: 15 random ones and the usual Luhn check digit (mod 10)
export function luhnDigit(d) {
  let factor = 2, sum = 0;
  for (let i = d.length - 1; i >= 0; i--) {
    const add = factor * +d[i];
    factor = factor === 2 ? 1 : 2;
    sum += Math.floor(add / 10) + add % 10;
  }
  return String((10 - sum % 10) % 10);
}
export function codeState(text) {
  const c = text.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (c && /^[0-9]+$/.test(c)) {
    if (c.length === 16) return luhnDigit(c.slice(0, 15)) === c[15] ? "ok" : "typo";
    return c.length < 16 ? "short" : "long";
  }
  if ([...c].some(ch => !ALPHA.includes(ch))) return "bad";
  if (c.length === 16) return luhnCheck(c.slice(0, 15)) === c[15] ? "ok" : "typo";
  if (c.length === 15) return "legacy";
  return c.length < 15 ? "short" : "long";
}
export const CODE_TEXT = {
  ok: "✓ code looks right", typo: "✗ typo somewhere: the check letter doesn't match",
  legacy: "15 letters: an older tag, can't be checked in advance", bad: "✗ letters only, or digits only (no l or o)",
  long: "✗ too many letters", short: "",
};
// Typing or pasting a code: lower case, only letters and digits, a hyphen after every 4 ("chbscvak" -> "chbs-cvak"). Typing
// at the end, the hyphen comes as soon as a group is complete ("chbs" -> "chbs-"), up to the last group. The caret stays
// after the same letter; backspace over a hyphen removes the letter in front of it.
export function formatCodeInput(input, ev) {
  const v = input.value, pos = input.selectionStart ?? v.length;
  let before = v.slice(0, pos).toLowerCase().replace(/[^a-z0-9]/g, "");
  let after = v.slice(pos).toLowerCase().replace(/[^a-z0-9]/g, "");
  const old = input._codeLetters ?? (before + after).length;
  if (ev && ev.inputType === "deleteContentBackward" && before.length + after.length === old && before.length)
    before = before.slice(0, -1);  // the hyphen went: take the letter before it too
  const letters = before + after;
  const fmt = s => s.replace(/(.{4})(?=.)/g, "$1-");
  const typing = !ev || !ev.inputType || ev.inputType.startsWith("insert");
  const groupDone = typing && !after.length && letters.length && letters.length % 4 === 0 && letters.length < 16;
  const out = fmt(letters) + (groupDone ? "-" : "");
  input._codeLetters = letters.length;
  if (out === v) return;
  input.value = out;
  const caret = groupDone ? out.length
    : before.length + Math.floor(Math.max(before.length - 1, 0) / 4) + (before.length && before.length % 4 === 0 && after.length ? 1 : 0);
  if (document.activeElement === input) input.setSelectionRange(caret, caret);
}
export function showCodeState(input, stateEl, button, ev) {
  if (ev) formatCodeInput(input, ev);
  const st = codeState(input.value);
  stateEl.textContent = CODE_TEXT[st];
  stateEl.className = "codestate " + (st === "ok" ? "ok" : st === "typo" || st === "bad" || st === "long" ? "bad" : "");
  if (button) button.disabled = !(st === "ok" || st === "legacy");
  return st;
}

// ---- tag presentation
export const STATUS = {
  online: "Online", offline: "Offline", unpaired: "Wants to join", pairing: "Pairing…", transferring: "Receiving image",
  refreshing: "Refreshing", updating: "Updating firmware", fault: "Display fault", late: "Late",
};
export function badge(status, text) {
  return `<span class="badge ${esc(status)}">${esc(text || STATUS[status] || status)}</span>`;
}
// Expert mode (this browser only): diagnostic tag commands and fields, hidden by default. The API offers them either way.
export const isExpert = () => localStorage.getItem("expert") === "1";
export function setExpert(on) { localStorage.setItem("expert", on ? "1" : "0"); }

// Refresh modes (identify TLV 0F): the choices offered for a tag. Hand-picked modes only in expert mode.
export const REFRESH_LABELS = { auto: "Automatic", best: "Best quality", fastest: "Fastest", preview: "Quick preview, then full" };
export function modeLabel(m) {
  return `Mode ${m.id}${m.time_s ? ` · ${m.time_s} s` : ""}${m.cap_names.length ? " · " + m.cap_names.join(", ") : ""}`;
}
export function refreshChoices(t) {
  const r = t.refresh;
  if (!r) return [];
  const out = [["auto", REFRESH_LABELS.auto], ["best", REFRESH_LABELS.best], ["fastest", REFRESH_LABELS.fastest]];
  if (r.sequence) out.push(["preview", REFRESH_LABELS.preview]);
  for (const m of r.modes) if (isExpert() || r.choice === "mode:" + m.id) out.push(["mode:" + m.id, modeLabel(m)]);
  return out;
}
export function refreshChoiceLabel(t, c) { return (refreshChoices(t).find(x => x[0] === c) || [c, c])[1]; }

// a tag's status badge: an offline tag whose last check-in said its battery is empty (CHECKIN TLV 08 state 2) says so
export function tagBadge(t) {
  return t.status === "offline" && t.power_state && t.power_state.code === 2 ? badge("offline", "Battery empty") : badge(t.status);
}

export function sigBars(sig, withText = false) {
  if (!sig || !sig.level) return `<span class="sig" title="no signal reading"><i></i><i></i><i></i><i></i></span>`;
  const t = `round trip ${sig.worst} dBm (tag→AP ${sig.rssi_up ?? "–"}, AP→tag ${sig.rssi_down ?? "–"})`;
  let h = `<span class="sig ${sig.level}" title="${esc(t)}">`;
  for (let i = 1; i <= 4; i++) h += `<i class="${i <= sig.bars ? "on" : ""}"></i>`;
  h += "</span>";
  if (withText) h += `<span class="sigtxt">${sig.worst} dBm</span>`;
  return h;
}

export function battery(b) {
  if (!b) return "–";
  const cls = b.low ? ` style="color:var(--poor);font-weight:600"` : "";
  const title = b.kind === "level" ? "this tag only reports OK / low" : b.kind === "legacy" ? "older firmware: readings clip at 2.6 V" : "";
  return `<span${cls} title="${esc(title)}">${esc(b.text)}${b.low && b.kind !== "level" ? " (low)" : ""}</span>`;
}

export function tagName(t) { return t.alias || "Unnamed tag"; }

export function kv(obj, labels = {}) {
  const rows = Object.entries(obj || {}).filter(([, v]) => v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && !v.length));
  if (!rows.length) return `<span class="muted small">–</span>`;
  return `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(labels[k] || k.replace(/_/g, " "))}</dt><dd>${esc(fmtVal(v))}</dd>`).join("")}</dl>`;
}
function fmtVal(v) {
  if (Array.isArray(v)) return v.map(x => (typeof x === "object" ? JSON.stringify(x) : x)).join(", ");
  if (typeof v === "object") return JSON.stringify(v);
  if (typeof v === "boolean") return v ? "yes" : "no";
  return v;
}

// ---- icons (inline SVG, stroke style)
const P = {
  dash: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
  tag: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 9h6M7 13h10"/>',
  ap: '<path d="M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/><path d="M2 9a14.5 14.5 0 0 1 20 0"/>',
  act: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  cog: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
  grid: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
  alert: '<path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
  queue: '<path d="M4 6h16M4 12h10M4 18h6"/><path d="M17 15l3 3-3 3"/>',
  menu: '<path d="M3 6h18M3 12h18M3 18h18"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',
  columns: '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M9 4v16M15 4v16"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 10v7M14 10v7"/>',
  battery: '<rect x="2" y="7" width="17" height="10" rx="2"/><path d="M22 11v2M6 10v4M10 10v4"/>',
  screen: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
  bulb: '<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2V17h5v-1.1c0-.8.4-1.5 1-2A6 6 0 0 0 12 3z"/>',
  nfc: '<path d="M6 8.5a5 5 0 0 1 0 7M9.5 6a9 9 0 0 1 0 12M13 3.5a13 13 0 0 1 0 17"/>',
  pair: '<path d="M15 7h3a5 5 0 0 1 0 10h-3M9 17H6A5 5 0 0 1 6 7h3M8 12h8"/>',
};
export function icon(name) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[name] || ""}</svg>`;
}

export function hex4(n) { return n == null ? "–" : Number(n).toString(16).padStart(4, "0"); }
