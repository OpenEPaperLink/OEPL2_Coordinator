// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// OEPL1 bridge in the UI (coordinator oepl1.py): the "Show OEPL1 tags" switch next to the pairing switch,
// and, while it is on, the OEPL1 tags heard with a "Migrate to OEPL2" button. Removable with oepl1.py.
import { del, post, put } from "./api.js";
import { confirmDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, agoSpan, esc, fromHTML, hex4, icon, setHTML, toast } from "./util.js";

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
  refused: "refused the image", cancelled: "cancelled", failed: "the update did not take", lost: "not heard since the update" };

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
    <td class="nowrap">${busy ? `<button class="btn small" data-o1="cancel">Cancel</button>` : `<button class="btn small primary" data-o1="migrate" ${r.can_migrate ? "" : "disabled"}>Migrate to OEPL2${(r.choices || []).length > 1 ? "…" : ""}</button>
      <button class="btn small" data-o1="remove" title="Remove from this list (it comes back if it is heard again)" aria-label="Remove">${icon("trash")}</button>`}</td></tr>`;
}

export function panelHTML() {
  return `<div class="panel" id="oepl1Panel" hidden style="margin-top:16px"><header><h3>OEPL1 tags</h3>
    <span class="small muted">heard by the access points; a tag with an OEPL2 build for its board can be moved over (it keeps its MAC, then pairs as a new tag)</span>
    <span class="spacer"></span><button class="btn small" data-o1="clear" title="Remove every OEPL1 tag from this list except those being migrated; tags that are still around come back when they are heard again">Clear list</button></header>
    <div class="body flush" id="oepl1List"></div></div>`;
}

export function bindPanel(el) {
  el.addEventListener("click", async e => {
    const b = e.target.closest("[data-o1]");
    if (!b) return;
    if (b.dataset.o1 === "clear") {
      if (!(await confirmDialog("Clear the OEPL1 list?", "Every OEPL1 tag is removed from this list, except tags being migrated. " +
        "Tags that are still around show up again when an access point hears them.", "Clear list", true))) return;
      try { const res = await del("/api/oepl1"); toast(`Removed ${res.removed} tag${res.removed === 1 ? "" : "s"}.`); }
      catch (err) { toast(err.message, "error"); }
      return;
    }
    const mac = b.closest("[data-mac]").dataset.mac;
    const r = (S.oepl1 || []).find(x => x.mac === mac) || {};
    try {
      if (b.dataset.o1 === "remove") {
        await del(`/api/oepl1/${mac}`);
        S.oepl1 = (S.oepl1 || []).filter(x => x.mac !== mac);
        toast("Removed from the list.");
      } else if (b.dataset.o1 === "migrate") {
        const build = await askMigrate(r);
        if (!build) return;
        const res = await post(`/api/oepl1/${mac}/migrate`, { build });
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

// the confirmation, with a choice of build when the board comes in variants OEPL1 doesn't tell apart -> build or null
function askMigrate(r) {
  const ch = r.choices || [];
  const several = ch.length > 1;
  return new Promise(resolve => {
    let res = null;
    const body = fromHTML(`<div class="stack">
      ${several ? `<p style="margin:0">This board comes in variants that look the same to OEPL1. Choose the firmware for this tag:</p>
        <div class="stack">${ch.map((c, i) => `<label class="check"><input type="radio" name="o1b" value="${esc(c.build)}" ${i === 0 ? "checked" : ""} ${c.available ? "" : "disabled"}>
          <span>${esc(c.label)} <span class="mono small muted">${esc(c.build)}</span>${c.available ? "" : ` <span class="small" style="color:var(--poor)">not in the firmware library</span>`}</span></label>`).join("")}</div>
        <p class="small" style="margin:0;color:var(--poor)"><b>Choose carefully.</b> With the wrong variant the picture is shifted or garbled, and the tag may not be able to show its pairing code:
          getting it back may need a flash with a programmer or jig.</p>` : ""}
      <p style="margin:0">It gets OEPL2 firmware (<span class="mono">${esc(several ? "the build chosen above" : r.oepl2_build || "")}</span>) at its next check-in, applies it and restarts as an
        unpaired OEPL2 tag showing a pairing code. It no longer works with OEPL1 access points. Keep the battery in during the update (about a minute).</p></div>`);
    modal({
      title: "Move " + r.mac + " to OEPL2?", body, onClose: () => resolve(res),
      buttons: [{ text: "Cancel" }, { text: "Migrate", cls: "danger solid", onClick: d => {
        const sel = body.querySelector("input[name=o1b]:checked");
        res = sel ? sel.value : (ch[0] || {}).build || r.oepl2_build;
        d.close();
      } }],
    });
  });
}

export function render() {
  const off = S.oepl1Compat === false;  // OEPL1 compatibility off (Settings): nothing OEPL1 here
  const b0 = $("#oepl1box");
  if (b0) b0.hidden = off;
  const sw = $("#oepl1Switch");
  if (sw) sw.checked = !!S.oepl1Enabled;
  const box = $("#oepl1box");
  if (box) box.classList.toggle("open", !!S.oepl1Enabled);
  const p = $("#oepl1Panel");
  if (!p) return;
  const list = S.oepl1Enabled && !off ? S.oepl1 || [] : [];
  p.hidden = !S.oepl1Enabled || off;
  setHTML($("#oepl1List"), list.length ? `<table class="list"><thead><tr><th>MAC</th><th>Board</th><th>Firmware</th><th>Battery</th><th>Heard by</th><th>Last seen</th><th>OEPL2</th><th></th></tr></thead>
    <tbody>${list.map(rowHTML).join("")}</tbody></table>` : `<div class="empty small">No OEPL1 tags heard yet. Tags that lost their OEPL1 access point find this one at their next scan (it can take up to 10 minutes).</div>`);
}
