// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Dashboard: counters, alerts, access points at a glance, recent activity.
import { S } from "./store.js";
import { $, agoSpan, badge, esc, setHTML, sigBars, tagBadge, tagName } from "./util.js";
import { bindSummary, summaryHTML } from "./summary.js";
import { openTag } from "./tagdetail.js";
import { panel } from "./view-activity.js";

let renderPanel = null;

export function mount(el, ctx) {
  el.innerHTML = `<div class="summary" id="sum"></div>
    <div class="two">
      <div class="stack" style="gap:18px">
        <div class="panel"><header><h3>Alerts</h3></header><div class="body flush" id="alerts"></div></div>
        <div class="panel"><header><h3>Access points</h3><span class="spacer"></span><a class="small" href="#/aps">manage</a></header><div class="body flush" id="dashAps"></div></div>
        <div class="panel"><header><h3>Recently seen tags</h3><span class="spacer"></span><a class="small" href="#/tags">all tags</a></header><div class="body flush" id="dashTags"></div></div>
      </div>
      <div class="panel" id="dashAct"></div>
    </div>`;
  bindSummary($("#sum", el), ctx.go);
  renderPanel = panel($("#dashAct", el), "dashCheckins");
  el.addEventListener("click", e => {
    const r = e.target.closest("[data-mac]");
    if (r) openTag(r.dataset.mac);
    const a = e.target.closest("[data-ap]");
    if (a) ctx.go("tags", { ap: a.dataset.ap, view: "list" });
  });
}

export function update(ctx, what) {
  if (!$("#alerts")) return;
  setHTML($("#sum"), summaryHTML());
  if (what === "all" || what === "events" || what === "tags") renderPanel();
  if (what === "events") return;
  const s = S.summary;
  setHTML($("#alerts"), !s ? "" : s.alerts.length ? `<table class="list"><tbody>${s.alerts.map(a => `<tr class="${a.mac ? "click" : ""}" ${a.mac ? `data-mac="${esc(a.mac)}"` : ""}>
      <td style="width:90px">${badge(a.level === "error" ? "offline" : a.level === "warn" ? "unpaired" : "transferring", a.level)}</td><td>${esc(a.text)}</td></tr>`).join("")}</tbody></table>`
    : `<div class="empty">All good: no alerts.</div>`);
  const aps = [...S.aps.values()];
  setHTML($("#dashAps"), aps.length ? `<table class="list"><thead><tr><th>Name</th><th>Status</th><th>Channel</th><th>Clients</th><th>Link</th></tr></thead><tbody>${aps.map(a => `<tr>
      <td data-l="Name" class="nm">${esc(a.name)}</td>
      <td data-l="Status">${a.up ? (a.rf_enabled ? badge("online", "online") : badge("rfoff", "RF off")) : badge("offline", "offline")}</td>
      <td data-l="Channel">${a.channel ?? "–"}</td>
      <td data-l="Clients"><button class="linkish" data-ap="${esc(a.mac)}">${a.clients}</button></td>
      <td data-l="Link" class="mono small">${esc(a.link === "tcp" ? a.path : (a.path || "").split("/").pop())}</td></tr>`).join("")}</tbody></table>`
    : `<div class="empty">No access points yet. <a href="#/aps">Add one</a>.</div>`);
  const tags = [...S.tags.values()].filter(t => t.state === "paired").sort((a, b) => (b.last_seen || 0) - (a.last_seen || 0)).slice(0, 8);
  setHTML($("#dashTags"), tags.length ? `<table class="list"><tbody>${tags.map(t => `<tr class="click" data-mac="${esc(t.mac)}">
      <td data-l="Name" class="nm">${esc(tagName(t))}<div class="mono small muted">${esc(t.mac)}</div></td>
      <td data-l="Status">${tagBadge(t)}</td><td data-l="Signal">${sigBars(t.signal, true)}</td>
      <td data-l="Last seen">${agoSpan(t.last_seen)}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">No paired tags yet.</div>`);
}
