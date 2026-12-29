// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Activity: every event with the full tag MAC and name; click a row for all details of that message.
import { S } from "./store.js";
import { $, clock, esc, keyed, kv } from "./util.js";

const LABELS = {
  ap: "AP", ap_name: "AP name", counter: "counter", battery_mv: "battery mV", loaded_mv: "battery mV, radio on", power_state: "battery state", temp: "temperature °C",
  rssi_up: "RSSI tag→AP", lqi_up: "LQI tag→AP", rssi_down: "RSSI AP→tag", lqi_down: "LQI AP→tag",
  image_id: "image on screen", fw: "firmware", flags: "flags (hex)",
  flag_names: "flags", ack_seq: "acknowledged command", cmd_seq_sent: "command sent in reply", carried: "fields this check-in carried",
  interval: "interval (s)", caps: "capability bits", cap_names: "capabilities", wake_reason: "wake reason", wake_button: "button",
  reset_reason: "reset reason", render_done: "render done (image)", epd_fault: "display faults", probe: "battery probe",
};
const KINDS = [["checkin", "Check-ins"], ["join", "Joins"], ["pair", "Pairing"], ["image", "Images"], ["queue", "Queue"],
               ["tag", "Tags"], ["ap", "APs"], ["oepl1", "OEPL1"], ["settings", "Settings"]];

function nameOf(e) {
  const t = e.mac && S.tags.get(e.mac);
  return (t && t.alias) || e.name || "";
}

export function evHTML(e) {
  const nm = nameOf(e);
  const who = e.mac ? `<span class="who"><b>${esc(nm || "unnamed")}</b> <span class="mono">${esc(e.mac)}</span></span>` : "";
  const det = e.details ? `<div class="more">${kv(e.details, LABELS)}</div>` : "";
  return `<div class="ev ${esc(e.level || "")}"><div class="h"${e.details ? ' data-act="toggle"' : ""}>
    <span class="t">${clock(e.t)}</span><span class="k">${esc(e.kind || "info")}</span>${who}${e.details ? '<span class="muted small">▸</span>' : ""}</div>
    <div class="tx">${esc(e.text)}</div>${det}</div>`;
}

export function filterEvents(opts) {
  const q = (opts.q || "").toLowerCase();
  let ev = S.events;
  if (!opts.checkins) ev = ev.filter(e => e.kind !== "checkin");
  if (opts.kinds && opts.kinds.size) ev = ev.filter(e => opts.kinds.has(e.kind));
  if (opts.mac) ev = ev.filter(e => e.mac === opts.mac);
  if (q) ev = ev.filter(e => (e.text + " " + (e.mac || "") + " " + nameOf(e)).toLowerCase().includes(q));
  return ev.slice(-(opts.limit || 300)).reverse();
}

export function bindToggle(el) {
  el.addEventListener("click", e => {
    const h = e.target.closest('[data-act="toggle"]');
    if (h) h.parentElement.classList.toggle("open");
  });
}

// A compact activity panel (dashboard, tags page)
export function panel(el, store = "panelCheckins") {
  const opts = { checkins: localStorage.getItem(store) !== "0", limit: 150 };
  el.innerHTML = `<header><h3>Activity</h3><span class="spacer"></span>
    <label class="check small"><input type="checkbox" data-ci ${opts.checkins ? "checked" : ""}> check-ins</label>
    <a class="small" href="#/activity">all</a></header><div class="body flush evlist"></div>`;
  const list = $(".evlist", el);
  bindToggle(list);
  const render = () => {
    const ev = filterEvents(opts);
    keyed(list, ev, e => e.id, evHTML);
    if (!ev.length) list.innerHTML = `<div class="empty">Nothing yet.</div>`;
  };
  $("[data-ci]", el).addEventListener("change", e => { opts.checkins = e.target.checked; localStorage.setItem(store, opts.checkins ? "1" : "0"); render(); });
  return render;
}

let st = null;
export function mount(el, ctx) {
  st = { checkins: true, kinds: new Set(), limit: 1000 };
  el.innerHTML = `<div class="panel"><header><h3>Activity</h3><span class="spacer"></span>
      <div class="row" id="kinds">${KINDS.map(([k, l]) => `<button class="chip" data-kind="${k}">${l}</button>`).join("")}</div>
      <label class="check small"><input type="checkbox" id="ci" checked> show check-ins</label></header>
    <div class="body flush evlist tall" id="evs"></div></div>`;
  bindToggle($("#evs", el));
  $("#kinds", el).addEventListener("click", e => {
    const b = e.target.closest("[data-kind]");
    if (!b) return;
    const k = b.dataset.kind;
    if (st.kinds.has(k)) st.kinds.delete(k); else st.kinds.add(k);
    b.classList.toggle("on", st.kinds.has(k));
    update(ctx);
  });
  $("#ci", el).addEventListener("change", e => { st.checkins = e.target.checked; update(ctx); });
}

export function update(ctx, what) {
  if (what && !["all", "events", "search", "tags"].includes(what)) return;
  const list = $("#evs");
  if (!list) return;
  const ev = filterEvents({ ...st, q: ctx.q, mac: ctx.params.get("mac"), checkins: st.checkins || st.kinds.has("checkin") });
  keyed(list, ev, e => e.id, evHTML);
  if (!ev.length) list.innerHTML = `<div class="empty">No matching activity.</div>`;
}
