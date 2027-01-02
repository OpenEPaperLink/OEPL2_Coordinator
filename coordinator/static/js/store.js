// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Live state: one snapshot from the server, kept current by the server-sent event stream (/api/events).
// Falls back to polling /api/state when the stream is down.
import { get } from "./api.js";

export const S = {
  tags: new Map(), aps: new Map(), events: [], oepl1: [], summary: null, pairing: null, quiet: null,
  coordinator: null, now: 0, live: false, user: null, loaded: false,
};
const listeners = new Set();
export function onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
let pending = new Set();
export function changed(what) {
  // coalesced per animation frame; listeners get one word, or "all" when several things changed
  if (pending.size === 0) {
    requestAnimationFrame(() => {
      const w = pending.size === 1 ? [...pending][0] : "all";
      pending = new Set();
      for (const fn of listeners) fn(w);
    });
  }
  pending.add(what);
}

function applySnapshot(s) {
  S.tags = new Map(s.tags.map(t => [t.mac, t]));
  S.aps = new Map(s.aps.map(a => [a.mac, a]));
  S.events = s.events || [];
  S.oepl1 = s.oepl1 || [];
  S.oepl1Enabled = !!s.oepl1_enabled;
  S.oepl1Compat = s.oepl1_compat !== false;
  S.summary = s.summary; S.pairing = s.pairing; S.quiet = s.quiet; S.coordinator = s.coordinator; S.now = s.now;
  S.loaded = true;
  changed("all");
}

export async function refresh() {
  try { applySnapshot(await get("/api/state?events=300")); } catch (e) { /* shown by the connection dot */ }
}

let es = null, poll = null, retry = null;
export function connect() {
  disconnect();
  es = new EventSource("/api/events");
  es.addEventListener("snapshot", e => { S.live = true; applySnapshot(JSON.parse(e.data)); });
  es.addEventListener("tag", e => { const t = JSON.parse(e.data); S.tags.set(t.mac, t); changed("tags"); });
  es.addEventListener("tag_removed", e => { S.tags.delete(JSON.parse(e.data).mac); changed("tags"); });
  es.addEventListener("ap", e => { const a = JSON.parse(e.data); if (!a.mac) return; S.aps.set(a.mac, a); changed("aps"); });
  es.addEventListener("ap_removed", e => { S.aps.delete(JSON.parse(e.data).mac); changed("aps"); });
  es.addEventListener("summary", e => { S.summary = JSON.parse(e.data); changed("summary"); });
  es.addEventListener("pairing", e => { S.pairing = JSON.parse(e.data); changed("pairing"); });
  es.addEventListener("settings", e => { S.quiet = JSON.parse(e.data).quiet; changed("settings"); });
  es.addEventListener("tag_new", () => changed("tags"));
  es.addEventListener("oepl1", e => { S.oepl1 = JSON.parse(e.data); changed("oepl1"); });
  es.addEventListener("oepl1_enabled", e => { S.oepl1Enabled = JSON.parse(e.data); changed("oepl1"); });
  es.addEventListener("oepl1_compat", e => { S.oepl1Compat = JSON.parse(e.data); changed("oepl1"); });
  es.addEventListener("activity", e => {
    const ev = JSON.parse(e.data);
    S.events.push(ev);
    if (S.events.length > 1000) S.events.splice(0, S.events.length - 1000);
    changed("events");
  });
  es.onopen = () => { S.live = true; changed("conn"); };
  es.onerror = () => {
    S.live = false; changed("conn");
    if (es.readyState === EventSource.CLOSED) { retry = setTimeout(connect, 5000); }
  };
  poll = setInterval(() => { if (!S.live) refresh(); }, 5000);
}
export function disconnect() {
  if (es) es.close();
  es = null;
  clearInterval(poll); clearTimeout(retry);
  S.live = false;
}
