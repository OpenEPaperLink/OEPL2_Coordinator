// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// OEPL1 bridge in the UI (coordinator oepl1.py): the "Show OEPL1 tags" switch next to the pairing switch,
// and, while it is on, the OEPL1 tags heard with a "Migrate to OEPL2" button. Removable with oepl1.py.
import { del, post, put } from "./api.js";
import { confirmDialog } from "./dialogs.js";
import { S } from "./store.js";
import { $, agoSpan, esc, hex4, setHTML, toast } from "./util.js";

export function boxHTML() {
  return `<div class="pairbox" id="oepl1box" title="Show OEPL1 tags the access points hear, and let them be moved to OEPL2. While on, the APs answer OEPL1 tags (so they say what they are); while off they only listen.">
    <label class="switch"><input type="checkbox" id="oepl1Switch"><span class="track"></span><span class="small">Show OEPL1 tags</span></label></div>`;
}

export function bindBox(el, onChange) {
  el.addEventListener("change", async e => {
    if (!e.target.matches("#oepl1Switch")) return;
    try { const r = await put("/api/oepl1", { enabled: e.target.checked }); S.oepl1Enabled = r.enabled; }
    catch (err) { toast(err.message, "error"); }
    onChange();
  });
}

const STATE = { offered: "offered: waiting for its check-in", transferring: "receiving OEPL2", applying: "applying OEPL2, then it asks to join",
  refused: "refused the image", cancelled: "cancelled" };

function rowHTML(r) {
  const m = r.migration;
  const busy = m && ["offered", "transferring", "applying"].includes(m.state);
  const pct = m && m.blocks ? Math.round(100 * (m.blocks_done || 0) / m.blocks) : 0;
  const status = m ? `${esc(STATE[m.state] || m.state)}${m.state === "transferring" ? ` ${pct}%` : ""}${m.error ? `<br><span style="color:var(--poor)">${esc(m.error)}</span>` : ""}`
    : r.why_not ? `<span class="muted" title="${esc(r.why_not)}">${esc(r.why_short || r.why_not)}</span>` : `<span style="color:var(--ok)">ready: ${esc(r.oepl2_build)}</span>`;
  return `<tr data-mac="${esc(r.mac)}"><td data-l="MAC" class="mono">${esc(r.mac)}</td><td data-l="Board">${esc(r.hw_name || "?")}</td>
    <td data-l="Firmware" class="mono">${r.fw != null ? hex4(r.fw) : "–"}</td>
    <td data-l="Battery" title="As reported by the OEPL1 firmware, which does not use the native battery gauge: not reliable">${r.battery_mv ? "≈" + (r.battery_mv / 1000).toFixed(2) + " V" : "–"}</td>
    <td data-l="AP">${esc((S.aps.get(r.ap) || {}).name || (r.ap || "").slice(-4))} ch ${r.channel ?? "–"}, ${r.rssi ?? "–"} dBm</td>
    <td data-l="Last seen">${agoSpan(r.last_seen)} <span class="muted small">${esc(r.last_type || "")}</span></td>
    <td data-l="OEPL2">${status}${m && m.state === "transferring" ? `<div class="pbar"><i style="width:${pct}%"></i></div>` : ""}</td>
    <td>${busy ? `<button class="btn small" data-o1="cancel">Cancel</button>` : `<button class="btn small primary" data-o1="migrate" ${r.can_migrate ? "" : "disabled"}>Migrate to OEPL2</button>`}</td></tr>`;
}

export function panelHTML() {
  return `<div class="panel" id="oepl1Panel" hidden style="margin-top:16px"><header><h3>OEPL1 tags</h3>
    <span class="small muted">heard by the access points; a tag with an OEPL2 build for its board can be moved over (it keeps its MAC, then pairs as a new tag)</span></header>
    <div class="body flush" id="oepl1List"></div></div>`;
}

export function bindPanel(el) {
  el.addEventListener("click", async e => {
    const b = e.target.closest("[data-o1]");
    if (!b) return;
    const mac = b.closest("[data-mac]").dataset.mac;
    const r = (S.oepl1 || []).find(x => x.mac === mac) || {};
    try {
      if (b.dataset.o1 === "migrate") {
        if (!(await confirmDialog("Move " + mac + " to OEPL2?", `It gets OEPL2 firmware (${r.oepl2_build}) at its next check-in, ` +
          "applies it and restarts as an unpaired OEPL2 tag showing a pairing code. It no longer works with OEPL1 access points. " +
          "Keep the battery in during the update (about a minute).", "Migrate", true))) return;
        const res = await post(`/api/oepl1/${mac}/migrate`);
        if (res && res.migration) r.migration = res.migration;  // shown now; the event stream brings the rest
        toast("Offered: the tag picks it up at its next check-in.");
      } else {
        await del(`/api/oepl1/${mac}/migrate`);
        if (r.migration) r.migration = { ...r.migration, state: "cancelled" };
        toast("Cancelled.");
      }
    } catch (err) { toast(err.message, "error"); }
    render();
  });
}

export function render() {
  const sw = $("#oepl1Switch");
  if (sw) sw.checked = !!S.oepl1Enabled;
  const box = $("#oepl1box");
  if (box) box.classList.toggle("open", !!S.oepl1Enabled);
  const p = $("#oepl1Panel");
  if (!p) return;
  const list = S.oepl1Enabled ? S.oepl1 || [] : [];
  p.hidden = !S.oepl1Enabled;
  setHTML($("#oepl1List"), list.length ? `<table class="list"><thead><tr><th>MAC</th><th>Board</th><th>Firmware</th><th>Battery</th><th>Heard by</th><th>Last seen</th><th>OEPL2</th><th></th></tr></thead>
    <tbody>${list.map(rowHTML).join("")}</tbody></table>` : `<div class="empty small">No OEPL1 tags heard yet. Tags that lost their OEPL1 access point find this one at their next scan (it can take up to 10 minutes).</div>`);
}
