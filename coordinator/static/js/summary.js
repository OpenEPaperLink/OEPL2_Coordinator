// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// The counters at the top of the dashboard, tags and AP pages.
import { S } from "./store.js";
import { esc, icon } from "./util.js";

export function summaryHTML() {
  const s = S.summary;
  if (!s) return "";
  const alerts = s.alerts.length;
  const p = S.pairing || {};
  const card = (cls, ic, num, of, lbl, go) =>
    `<button class="counter ${cls}" data-go="${go}"><span class="ic">${icon(ic)}</span><span><div class="num">${num}${of !== null ? ` <small>/ ${of}</small>` : ""}</div><div class="lbl">${esc(lbl)}</div></span></button>`;
  return [
    card(s.aps_online < s.aps_total ? "bad" : "ok", "ap", s.aps_online, s.aps_total, "access points online" + (s.aps_rf_off ? `, ${s.aps_rf_off} RF off` : ""), "aps"),
    card(s.tags_online < s.tags_total ? "warn" : "ok", "tag", s.tags_online, s.tags_total, "tags online", "tags"),
    card(alerts ? "bad" : "ok", "alert", alerts, null, alerts === 1 ? "alert" : "alerts", "dashboard"),
    card(s.queued_items ? "" : "ok", "queue", s.queued_items, null, "queued commands", "tags"),
    card(p.open ? "ok" : "", "pair", p.open ? `<span class="countdown" data-until="${p.until}"></span>` : (s.tags_unpaired || 0),
         null, p.open ? "pairing open" : (s.tags_waiting_outside ? `unpaired · ${s.tags_waiting_outside} more waiting outside` : "unpaired tags"), "tags"),
  ].join("");
}

export function bindSummary(el, go) {
  el.addEventListener("click", e => {
    const b = e.target.closest("[data-go]");
    if (b) go(b.dataset.go);
  });
}
