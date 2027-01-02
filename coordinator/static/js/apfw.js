// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// AP firmware: update an AP over its link, the firmware library (local builds, downloads from the release sources,
// uploads), and flashing a fresh ESP32-C6/H2 over USB. The AP itself checks chip and link type before it accepts
// an update, boots it on trial and rolls back unless the coordinator reaches it (apota.c).
import { api, del, get, post } from "./api.js";
import { confirmDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, esc, fromHTML, icon, toast, when } from "./util.js";

const kb = n => (n / 1024).toFixed(0) + " KB";
const fileLine = f => `${esc(f.chip.toUpperCase())} · ${esc(f.link)} · <b>${esc(f.version)}</b> <span class="muted">${esc(f.source)} · ${esc(f.file)} · ${kb(f.size)}${f.mtime ? " · " + esc(when(f.mtime)) : ""}</span>`;

export function otaHTML(a) {
  const o = a.ota;
  if (!o) return "";
  if (o.state === "running") {
    const pct = o.total ? Math.round(100 * o.sent / o.total) : 0;
    return `<div class="small">Updating firmware: ${pct}%</div><div class="pbar"><i style="width:${pct}%"></i></div>`;
  }
  if (o.state === "rebooting") return `<div class="small">Firmware sent, AP restarting…</div>`;
  if (o.state === "done") return `<div class="small muted">Updated ${esc(o.from_fw || "")} → ${esc(o.done_fw || "")} ${esc(when(o.started))}</div>`;
  return `<div class="err">Firmware update ${esc(o.state)}: ${esc(o.error || "")}</div>`;
}

export async function apFirmwareDialog(mac) {
  const ap = S.aps.get(mac);
  let lib;
  try { lib = await get("/api/aps/firmware"); } catch (e) { toast(e.message, "error"); return; }
  const compat = new Set((lib.aps[mac] || {}).compatible || []);
  const files = lib.files.filter(f => compat.has(f.id) && f.kind === "app");
  const body = fromHTML(`<div class="stack">
    <p class="small muted" style="margin:0">Running <b>${esc(ap.fw || "?")}</b> (${esc((lib.aps[mac] || {}).marker || "no marker: firmware before 0303")}).
      The new firmware goes over the AP's own link; the AP checks it, restarts into it and keeps it only once the coordinator reaches it again
      (otherwise it goes back to the current firmware after 2 minutes). Its tags miss a check-in at most.</p>
    ${!ap.ota_capable ? `<p class="err" style="margin:0">This AP's firmware cannot be updated over the link: flash 0303 or later over USB once (Add access point → Flash a device).</p>` : ""}
    ${files.length ? files.map((f, i) => `<label class="row" style="padding:6px 0;border-bottom:1px solid var(--line)"><input type="radio" name="fw" value="${esc(f.id)}" ${i ? "" : "checked"}>
      <span>${fileLine(f)}</span></label>`).join("") : `<p class="muted">No firmware for this AP in the library. Check the release sources (Settings), or upload a file in the firmware library.</p>`}</div>`);
  modal({
    title: "Firmware of " + ap.name, body, wide: true,
    buttons: [{ text: "Cancel" }, { text: "Update", cls: "primary", onClick: async (d, btn) => {
      const sel = d.querySelector("input[name=fw]:checked");
      if (!sel || !ap.ota_capable) return;
      const f = files.find(x => x.id === sel.value);
      if (f.version <= (ap.fw || "") && !(await confirmDialog("Install " + f.version + "?", "The AP runs " + ap.fw + " now: this is not newer.", "Install anyway"))) return;
      btn.disabled = true;
      try { await post(`/api/aps/${mac}/update`, { file: f.id }); toast(ap.name + ": firmware update started."); d.close(); }
      catch (e) { toast(e.message, "error"); btn.disabled = false; }
    } }],
  });
}

export async function libraryDialog() {
  const body = fromHTML(`<div class="stack">
    <div class="row"><button class="btn" id="lFetch">Check release sources now</button><button class="btn" id="lUp">Upload a .bin…</button>
      <input type="file" id="lFile" accept=".bin" hidden><button class="btn" id="lClean" title="Keep the newest of each (per chip and board, update and full images apart); delete the older downloads and uploads. Local builds stay.">${icon("trash")}Clean up</button>
      <span class="spacer"></span><span class="small muted" id="lInfo"></span></div>
    <div id="lList" class="small">Loading…</div></div>`);
  const d = modal({ title: "AP firmware library", body, wide: true });
  const render = async () => {
    const lib = await get("/api/aps/firmware");
    $("#lInfo", d).textContent = lib.sources.length ? `${lib.sources.length} release source(s) in Settings` : "no release sources set (Settings)";
    $("#lList", d).innerHTML = lib.files.length ? lib.files.map(f => `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)">
        <span>${f.kind === "full" ? "full image (USB)" : f.kind === "bridge" ? "S3 firmware (moving an OEPL1 AP)" : "update image"}: ${fileLine(f)}</span><span class="spacer"></span>
        ${["download", "upload"].includes(f.source) ? `<button class="btn small danger" data-del="${esc(f.id)}">Delete</button>` : ""}</div>`).join("")
      : `<p class="muted">No AP firmware found.</p>`;
    if (lib.last_fetch) {
      const errs = lib.last_fetch.report.flatMap(r => r.errors.map(e => r.source + ": " + e));
      const neu = lib.last_fetch.report.reduce((n, r) => n + r.new.length, 0);
      $("#lList", d).insertAdjacentHTML("beforeend", `<p class="small muted">Last check ${esc(when(lib.last_fetch.t))}: ${neu} new${errs.length ? `<br><span style="color:var(--poor)">${errs.map(esc).join("<br>")}</span>` : ""}</p>`);
    }
  };
  $("#lFetch", d).addEventListener("click", async e => {
    e.target.disabled = true;
    try { const r = await post("/api/aps/firmware/fetch"); toast(r.report.reduce((n, x) => n + x.new.length, 0) + " new file(s)."); }
    catch (err) { toast(err.message, "error"); }
    e.target.disabled = false;
    render();
  });
  $("#lUp", d).addEventListener("click", () => $("#lFile", d).click());
  $("#lClean", d).addEventListener("click", async () => {
    try {
      const r = await post("/api/aps/firmware/cleanup");
      toast(r.removed.length ? `Removed ${r.removed.length} older file${r.removed.length === 1 ? "" : "s"}.` : "Nothing to clean up: only the newest of each is here.");
    } catch (err) { toast(err.message, "error"); }
    render();
  });
  $("#lFile", d).addEventListener("change", async e => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try { const r = await api("/api/aps/firmware/upload", { method: "POST", body: fd }); toast(`Added ${r.file.chip} ${r.file.version}.`); }
    catch (err) { toast(err.message, "error"); }
    render();
  });
  $("#lList", d).addEventListener("click", async e => {
    const b = e.target.closest("[data-del]");
    if (!b) return;
    try { await del("/api/aps/firmware/" + b.dataset.del); } catch (err) { toast(err.message, "error"); }
    render();
  });
  render().catch(e => { $("#lList", d).textContent = e.message; });
}

// "Flash a device" tab of the add dialog: Espressif USB devices, flash a full image, then set it up as an AP
export function flashPanel(el, onDone) {
  let files = [], timer = null;
  const devHTML = (x, i) => {
    const st = x.flash;
    const busy = st && ["detecting", "flashing", "provisioning"].includes(st.state);
    const what = x.state === "registered" ? `AP <b>${esc(x.name)}</b>, fw ${esc(x.fw || "?")}` : x.state === "oepl2" ? `OEPL2 AP (not added), ${esc(x.chip || "")} fw ${esc(x.fw || "?")}`
      : x.state === "flashing" ? "being flashed" : `no OEPL2 AP firmware (fresh or other firmware)`;
    const opts = files.filter(f => f.kind === "full" && (!x.chip || x.chip.toLowerCase().includes(f.chip)));
    return `<div class="stack" style="padding:8px 0;border-bottom:1px solid var(--line)">
      <div class="row"><span class="mono">${esc(x.usb_mac)}</span><span class="small">${what}</span></div>
      ${busy ? `<div class="small">${esc(st.state)}${st.chip ? " · " + esc(st.chip) : ""}: ${st.percent || 0}%</div><div class="pbar"><i style="width:${st.percent || 0}%"></i></div>`
        : `<div class="row"><select class="input" data-file="${i}" style="flex:1">${opts.map(f => `<option value="${esc(f.id)}">${esc(f.chip.toUpperCase())} ${esc(f.link)} ${esc(f.version)} (${esc(f.source)})</option>`).join("") || "<option value=''>no full image</option>"}</select>
          <input class="input" style="width:120px" placeholder="name" data-name="${i}" value="${esc(x.name || "")}">
          <button class="btn ${x.state === "unknown" ? "primary" : ""} small" data-flash="${i}" ${opts.length ? "" : "disabled"}>${x.state === "registered" ? "Reinstall" : "Flash"}</button></div>`}
      ${st && st.state === "failed" ? `<div class="err">${esc(st.error || "failed")}</div>` : ""}
      ${st && st.state === "done" ? `<div class="small" style="color:var(--ok)">Flashed and added as AP ${esc(st.ap || "")}.</div>` : ""}</div>`;
  };
  let list = [];
  const refresh = async () => {
    try {
      [list, files] = await Promise.all([get("/api/usb"), get("/api/aps/firmware").then(l => l.files)]);
      el.innerHTML = list.length ? list.map(devHTML).join("") : `<p class="muted">No Espressif USB serial/JTAG device found. Plug in an ESP32-C6 or -H2.</p>`;
      if (list.some(x => x.flash && ["detecting", "flashing", "provisioning"].includes(x.flash.state))) timer = setTimeout(refresh, 1500);
    } catch (e) { el.textContent = e.message; }
  };
  el.addEventListener("click", async e => {
    const b = e.target.closest("[data-flash]");
    if (!b) return;
    const x = list[+b.dataset.flash];
    const fid = el.querySelector(`[data-file="${b.dataset.flash}"]`).value;
    const name = el.querySelector(`[data-name="${b.dataset.flash}"]`).value;
    const msg = x.state === "registered" ? "This AP is erased and reinstalled; it gets a new link key. Its tags use another AP meanwhile."
      : "Everything on this device is erased and replaced with the OEPL2 AP firmware; then it is added as an access point. Only plug in devices you mean to flash.";
    if (!(await confirmDialog("Flash " + x.usb_mac + "?", msg, "Flash", true))) return;
    try { await post("/api/usb/flash", { port: x.port, file: fid, name }); toast("Flashing…"); clearTimeout(timer); setTimeout(refresh, 800); if (onDone) onDone(); }
    catch (err) { toast(err.message, "error"); }
  });
  refresh();
  return () => clearTimeout(timer);
}
