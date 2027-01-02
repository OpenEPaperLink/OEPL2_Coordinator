// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Access points: status, connection path, rename, move, RF switch, add (USB provisioning or by path), remove.
// Also the read-only list of legacy OEPL1 tags the APs have heard.
import { del, get, patch, post } from "./api.js";
import { confirmDialog, formDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, agoSpan, badge, esc, fromHTML, icon, isExpert, keyed, setHTML, toast } from "./util.js";
import { bindSummary, summaryHTML } from "./summary.js";
import { apFirmwareDialog, flashPanel, libraryDialog, otaHTML } from "./apfw.js";
import { openChannels } from "./chanscan.js";

const TX_STEPS = [20, 15, 10, 5, 0, -5, -10, -15, -20, -24];
function txHTML(a) {
  const v = a.tx_power ?? 10, steps = TX_STEPS.includes(v) ? TX_STEPS : [...TX_STEPS, v].sort((x, y) => y - x);
  const applied = a.tx_power_applied != null && a.tx_power_applied !== v ? ` <span class="muted small" title="What the radio applied">(${a.tx_power_applied})</span>` : "";
  return `<select class="input small" data-act="txp" title="The AP's transmit power. Lower it to make tags prefer another AP, or to test range. The radio rounds to what it supports.${a.tx_power_runtime ? "" : " This AP firmware applies it with a new session (a short reconnect)."}">
    ${steps.map(s => `<option value="${s}" ${s === v ? "selected" : ""}>${s > 0 ? "+" : ""}${s} dBm${s === 10 ? " (default)" : ""}</option>`).join("")}</select>${applied}`;
}

function apHTML(a) {
  const ex = isExpert();  // TX power, radio switch and link pause are expert controls (shown anyway while they are off/paused, to undo)
  const status = a.paused ? badge("rfoff", "link paused") : !a.up ? badge("offline", "offline") : a.rf_enabled ? badge("online", "online") : badge("rfoff", "RF off");
  return `<div class="apcard" data-mac="${esc(a.mac)}">
    <div class="ttl"><b title="${esc(a.name)}">${esc(a.name)}</b>${a.on_trial ? badge("trial", "on trial") : ""}${status}</div>
    <div class="mono muted">${esc(a.mac)} · ${esc(a.chip || "?")} · fw ${esc(a.fw || "?")}</div>
    <div class="path"><span class="kind">${a.link === "tcp" ? "TCP" : "serial"}</span><span title="${esc(a.target)}">${esc(a.path)}</span></div>
    ${bridgeHTML(a)}
    <div class="facts">
      <div><span>Channel</span>${a.channel ?? "–"}</div>
      <div><span>Clients</span><button class="linkish" data-act="clients" title="Show its tags">${a.clients} tag${a.clients === 1 ? "" : "s"}</button></div>
      <div><span>Link RTT</span>${a.up && a.rtt_ms != null ? a.rtt_ms + " ms" : "–"}</div>
      <div><span>Tag keys</span>${a.max_tags ? `${a.keys} / ${a.max_tags}` : a.keys}</div>
      <div><span>Image cache</span>${a.chunk_cache_kb ? a.chunk_cache_kb + " KB" : "–"}</div>
      <div><span>Free memory</span>${a.free_heap ? Math.round(a.free_heap / 1024) + " KB" : "–"}</div>
      <div><span>TX power</span>${ex ? txHTML(a) : (a.tx_power ?? 10) + " dBm"}</div>
    </div>
    ${otaHTML(a)}
    ${!a.up && a.error && !a.paused ? `<div class="err">${esc(a.error)}</div>` : ""}
    <div class="row">
      ${ex || !a.rf_enabled ? `<label class="switch" title="Switch the AP's radio off: it stops answering tags at once, and they move to another AP.">
        <input type="checkbox" data-act="rf" ${a.rf_enabled ? "checked" : ""}><span class="track"></span><span class="small">Radio</span></label>
      <span class="spacer"></span>` : ""}
      ${ex ? `<button class="btn small" data-act="firmware" ${a.up ? "" : "disabled"} title="Any firmware from the library, uploads too (expert)">Firmware…</button>`
        : a.fw_update_repo && a.ota_capable ? `<button class="btn small primary" data-act="ap_update" data-file="${esc(a.fw_update_repo.id)}" ${a.up ? "" : "disabled"} title="${esc(a.fw_update_repo.file)}, from the release sources">Update to ${esc(a.fw_update_repo.version)}</button>` : ""}
      <button class="btn small" data-act="channels" ${a.up && a.scan_capable ? "" : `disabled title="${a.up ? "needs AP firmware 030D or later" : "the AP is offline"}"`}>Channels…</button>
      <button class="btn small" data-act="rename">Rename</button>
      <button class="btn small" data-act="move">Change path</button>
      ${ex || a.paused ? `<button class="btn small" data-act="pause" title="Close the link to this AP and stop connecting to it, e.g. while another program uses its port (a bootloader recovery). It keeps its key and settings.">${a.paused ? "Resume link" : "Pause link"}</button>` : ""}
      <button class="btn small danger" data-act="remove">Remove</button>
    </div></div>`;
}

// an S3+C6 AP's own side (OEPL2 S3 firmware, side channel): its WiFi and whether its screen gets the AP's state
function bridgeHTML(a) {
  const b = a.bridge;
  if (!b) return "";
  const wifi = b.wifi ? esc(b.wifi) + (b.rssi ? ` (${b.rssi} dBm)` : "") : "–";
  const j = a.bridge_job, ver = (b.marker || "").split("/")[3];
  const job = j && j.state !== "done" ? `<div class="${j.state === "failed" ? "err" : "small muted"}">S3 firmware ${esc(j.firmware)}: ${esc(j.error || j.step)}${j.percent && j.state !== "failed" ? " " + j.percent + "%" : ""}</div>` : "";
  const upd = a.bridge_update && !(j && !["done", "failed"].includes(j.state)) ? ` <button class="btn small" data-act="bridge_update" title="${esc(a.bridge_update.file)}">Update S3 to ${esc(a.bridge_update.version)}</button>` : "";
  return `<div class="path"><span class="kind">S3</span><span title="${esc(b.marker || "")}">WiFi ${wifi}${b.ip ? " · " + esc(b.ip) : ""}${ver ? " · S3 " + esc(ver) : ""}${b.connected ? "" : " · screen not connected"}</span>${upd}</div>${job}`;
}

function legacyHTML(r) {
  return `<tr><td data-l="MAC" class="mono">${esc(r.mac)}</td><td data-l="Board">${esc(r.hw_name || "?")}</td>
    <td data-l="Firmware" class="mono">${r.fw != null ? Number(r.fw).toString(16).padStart(4, "0") : "–"}</td>
    <td data-l="Battery">${r.battery_mv ? (r.battery_mv / 1000).toFixed(2) + " V" : "–"}</td>
    <td data-l="Channel">${r.channel ?? "–"}</td><td data-l="AP">${esc((S.aps.get(r.ap) || {}).name || (r.ap || "").slice(-4))}</td>
    <td data-l="RSSI">${r.rssi ?? "–"} dBm</td><td data-l="Last seen">${agoSpan(r.last_seen)}</td></tr>`;
}

export function mount(el, ctx) {
  el.innerHTML = `<div class="summary" id="sum"></div>
    <div class="toolbar"><button class="btn primary" id="addAp">${icon("plus")}Add access point</button>
      ${isExpert() ? `<button class="btn" id="fwLib">Firmware library</button>` : ""}
      <span class="small muted">Each AP gets its own channel. Tags pick the AP with the best signal both ways.</span></div>
    <div class="apgrid" id="apgrid"></div>
    <div class="panel" id="oepl1Panel" hidden><header><h3>OEPL1 access points on your network</h3><span class="small muted" id="oepl1When"></span><span class="spacer"></span>
      <button class="btn small" id="oepl1All" hidden>Move all to OEPL2…</button><button class="btn small" id="oepl1Scan">Look again</button></header>
      <div class="body flush" id="oepl1Found"></div></div>
    <div class="panel" id="legacyPanel"><header><h3>Legacy OEPL1 tags heard</h3><span class="small muted">read-only: the APs listen to OEPL1 tags but never answer them</span></header>
      <div class="body flush" id="legacy"></div></div>`;
  bindSummary($("#sum", el), ctx.go);
  $("#addAp", el).addEventListener("click", addDialog);
  bindOepl1(el);
  $("#fwLib", el)?.addEventListener("click", libraryDialog);
  const grid = $("#apgrid", el);
  grid.addEventListener("click", e => onAct(e, ctx));
  grid.addEventListener("change", e => onAct(e, ctx));
}

async function onAct(e, ctx) {
  const a = e.target.closest("[data-act]");
  if (!a) return;
  const card = a.closest("[data-mac]");
  const mac = card.dataset.mac, ap = S.aps.get(mac);
  const act = a.dataset.act;
  if (e.type === "click" && (act === "rf" || act === "txp")) return;
  if (e.type === "change" && act !== "rf" && act !== "txp") return;
  try {
    if (act === "clients") ctx.go("tags", { ap: mac, view: "list" });
    else if (act === "firmware") apFirmwareDialog(mac);
    else if (act === "ap_update") {
      const a = S.aps.get(mac), u = a && a.fw_update_repo;
      if (!u || !await confirmDialog("Update " + a.name + " to " + u.version + "?", "The AP restarts into the new firmware and keeps it once the coordinator reaches it again; its tags miss a check-in at most.", "Update")) return;
      try { await post(`/api/aps/${mac}/update`, { file: u.id }); toast(a.name + ": firmware update started."); } catch (e) { toast(e.message, "error"); }
    }
    else if (act === "bridge_update") {
      const a = S.aps.get(mac), u = a && a.bridge_update;
      if (!u || !await confirmDialog("Update the S3 firmware of " + a.name + " to " + u.version + "?", "The AP's ESP32-S3 (WiFi, the link to its radio, its screen) restarts into the new firmware; its radio keeps running, the link is back within a minute.", "Update")) return;
      try { await post(`/api/aps/${mac}/bridge-update`, {}); toast(a.name + ": S3 firmware update started."); } catch (e) { toast(e.message, "error"); }
    }
    else if (act === "channels") openChannels(mac);
    else if (act === "txp") {
      await patch("/api/aps/" + mac, { tx_power: +a.value });
      toast(ap.name + ": TX power " + a.value + " dBm");
    } else if (act === "rf") {
      const on = a.checked;
      if (!on && !(await confirmDialog("Switch off the radio of " + ap.name + "?", "The AP stops answering tags at once. Its tags move to another AP (if there is one in range) after a few missed check-ins.", "Switch off", true))) { a.checked = true; return; }
      await patch("/api/aps/" + mac, { rf_enabled: on });
      toast(ap.name + ": radio " + (on ? "on" : "off"));
    } else if (act === "pause") {
      const p = !ap.paused;
      if (p && !(await confirmDialog("Pause the link to " + ap.name + "?", "The coordinator closes its connection to this AP and makes no connection attempts until you resume it, so another program can use the AP's port (for example a bootloader recovery). The AP's tags move to another AP after a few missed check-ins.", "Pause link", true))) return;
      await patch("/api/aps/" + mac, { paused: p });
      toast(ap.name + ": link " + (p ? "paused" : "resumed"));
    } else if (act === "rename") {
      const v = await formDialog("Rename " + ap.name, [{ name: "alias", label: "Name", value: ap.alias || ap.name }]);
      if (v) { await patch("/api/aps/" + mac, { alias: v.alias }); toast("Renamed."); }
    } else if (act === "move") {
      const v = await formDialog("Connection path of " + ap.name, [{ name: "target", label: "Serial device or socket://host:port", value: ap.path, mono: true,
        hint: "E.g. /dev/serial/by-id/… or usb:<serial number> for USB (COM3 on Windows), or socket://192.168.1.20:4732 for a TCP-to-UART bridge. The AP keeps its link key." }], "Reconnect");
      if (v) { await patch("/api/aps/" + mac, { target: v.target }); toast("Reconnecting on the new path."); }
    } else if (act === "remove") {
      // Release (AP fw 0312, spec/12): the AP erases its link key, so another coordinator can claim it
      const canRelease = ap.up && parseInt(ap.fw || "0", 16) >= 0x0312;
      const choice = await new Promise(resolve => {
        let res = null;
        modal({
          title: "Remove " + ap.name + "?",
          body: `<p style="margin:0 0 10px">The coordinator stops using it; its tags look for another AP.</p>
            <label class="check"><input type="checkbox" id="rmRelease" ${canRelease ? "" : "disabled"}> Release it, so another coordinator can claim it</label>
            <p class="small muted" style="margin:6px 0 0">${canRelease
              ? "The AP erases its link key and restarts. Another coordinator can then claim it within 10 minutes: <i>Add access point, By path</i>, without a link key. Without releasing, the AP keeps its key and only this coordinator can use it."
              : ap.up ? "Releasing needs AP firmware 0312 or later." : "Releasing needs the AP to be connected."}</p>`,
          onClose: () => resolve(res),
          buttons: [{ text: "Cancel" }, { text: "Remove", cls: "danger solid", onClick: d => { res = { release: d.querySelector("#rmRelease").checked }; d.close(); } }],
        });
      });
      if (choice) {
        await del("/api/aps/" + mac + (choice.release ? "?release=1" : ""));
        toast(choice.release ? "Released and removed: claim it on the other coordinator within 10 minutes." : "Removed.");
      }
    }
  } catch (err) { toast(err.message, "error"); }
}

// Claiming an AP over the network: the warning before the key exchange (OEPL2_Protocol spec/12 "Provisioning")
function claimDialog(p) {
  return new Promise(resolve => {
    let yes = false;
    modal({
      title: "Set up this AP over the network?",
      body: `<div class="stack">
        <p style="margin:0">The AP at <span class="mono">${esc(p.target.replace(/^serial:/, ""))}</span> has no link key yet. The coordinator can set one
          up over this connection, by a key exchange: nothing secret goes over the network.</p>
        <p style="margin:0">Check that this is your AP: its address should match its label.</p>
        <div class="kv"><span class="muted">AP</span> <b class="mono">${esc(p.mac)}</b> · ${esc(p.chip || "?")} · firmware ${esc(p.fw || "?")}</div>
        <div class="note" style="border-left:3px solid var(--poor);padding:8px 12px;background:var(--soft)">
          <b>Only on a network you trust.</b> Someone on this network who can intercept the connection during the setup, or who
          claims the AP before you do, could take it over, and with it the keys of the tags it serves.
          Do it right after switching the AP on. Setting it up over USB is safer where the AP has USB.</div></div>`,
      onClose: () => resolve(yes),
      buttons: [{ text: "Cancel" }, { text: "Set up over the network", cls: "primary", onClick: dd => { yes = true; dd.close(); } }],
    });
  });
}

// ---- OEPL1 APs the coordinator found on the network (GET /api/aps/oepl1-found): each can move with one confirmation
const MOVE_WARNING = `<b>This can only be undone by flashing OEPL1 by hand.</b> The AP gets the OEPL2 firmware on its ESP32-S3, then writes the OEPL2 AP
  firmware to its ESP32-C6 radio, and this coordinator sets it up. Its OEPL1 tags stop being served by it (OEPL1 tags can move to OEPL2 from the OEPL1 tags list).
  Its WiFi settings are kept. Going back to OEPL1 means flashing the OEPL1 firmware yourself, over USB or as a file on the AP's new web page.`;
let oepl1Found = null;

function oepl1RowHTML(a) {
  const p = a.probe || {}, j = a.job;
  let status;
  if (j && j.state === "done") status = `<span class="ok">moved: AP <span class="mono">${esc(j.mac || "")}</span></span>`;
  else if (j && j.state === "failed") status = `<span class="err">${esc(j.error || "the move stopped")}</span> <button class="btn small" data-move="${esc(a.ip)}">Try again…</button>`;
  else if (j) status = `<span class="small">${esc(j.step)}${j.percent ? " " + j.percent + "%" : ""}</span>`;
  else if (p.kind !== "oepl1") status = `<span class="muted">${esc(p.error || "it doesn't answer as an OEPL1 AP")}</span>`;
  else if (!p.supported) status = `<span class="muted">${esc(p.reason)}</span>`;
  else status = `<button class="btn small danger" data-move="${esc(a.ip)}">Move to OEPL2…</button>`;
  return `<tr><td data-l="AP"><b>${esc(a.alias || p.alias || "")}</b> <span class="mono">${esc(a.ip)}</span></td>
    <td data-l="Board" class="mono">${esc(p.env || "?")}</td><td data-l="OEPL1" class="mono">${esc(p.version || "?")}</td>
    <td data-l="Radio">${esc(p.radio || "?")}</td><td data-l="Channel">${a.channel || "–"}</td><td data-l="Tags">${a.tags ?? "–"}</td>
    <td data-l="">${status}</td></tr>`;
}

function showOepl1(f) {
  oepl1Found = f;
  const panel = $("#oepl1Panel");
  if (!panel) return;
  const aps = (f && f.aps) || [];
  panel.hidden = !aps.length && !(f && f.error);
  $("#oepl1When").textContent = f.scanning ? "looking…" : f.error ? f.error : f.scanned_at ? "found " + new Date(f.scanned_at * 1000).toLocaleTimeString() : "";
  const movable = aps.filter(a => a.probe && a.probe.supported && (!a.job || a.job.state === "failed"));
  $("#oepl1All").hidden = movable.length < 2;
  if (aps.length) {
    let tb = $("#oepl1Found tbody");
    if (!tb) {
      $("#oepl1Found").innerHTML = `<table class="list"><thead><tr><th>AP</th><th>Board</th><th>OEPL1</th><th>Radio</th><th>Channel</th><th>Tags</th><th></th></tr></thead><tbody></tbody></table>`;
      tb = $("#oepl1Found tbody");
    }
    keyed(tb, aps, a => a.ip + JSON.stringify(a.job || {}) + (a.probe || {}).kind, oepl1RowHTML);
  }
}

function moveConfirm(aps) {
  return new Promise(resolve => {
    let ok = false;
    modal({
      title: aps.length > 1 ? `Move ${aps.length} OEPL1 access points to OEPL2?` : `Move ${aps[0].alias || aps[0].ip} to OEPL2?`,
      body: `<div class="stack"><div>${aps.map(a => `<div class="mono">${esc(a.alias || "")} ${esc(a.ip)} · ${esc(a.probe.env)}</div>`).join("")}</div>
        <div class="warn" style="padding:8px 10px;border-left:3px solid var(--poor);background:var(--soft);border-radius:4px">${MOVE_WARNING}</div>
        <label class="check"><input type="checkbox" id="mvOk"> I understand: move ${aps.length > 1 ? "these APs" : "this AP"} to OEPL2</label></div>`,
      onClose: () => resolve(ok),
      buttons: [{ text: "Cancel" }, { text: "Move to OEPL2", cls: "danger solid", onClick: d => {
        if (!d.querySelector("#mvOk").checked) { toast("Tick the box first: the move can't be undone from here.", "error"); return; }
        ok = true; d.close(); } }],
    });
  });
}

async function startMoves(aps) {
  for (const a of aps) {
    try { await post("/api/aps/oepl1-migrate", { ip: a.ip, name: a.alias || "" }); }
    catch (err) { toast(`${a.ip}: ${err.message}`, "error"); }
  }
  toast(aps.length > 1 ? `Moving ${aps.length} APs: about a minute each.` : "Moving: about a minute.");
  showOepl1(await get("/api/aps/oepl1-found"));  // (the next poll, 3 s from here on, follows the moves)
}

function bindOepl1(el) {
  const load = async () => { try { showOepl1(await get("/api/aps/oepl1-found")); } catch (_) { /* next time */ } };
  load();
  const timer = setInterval(() => { if (!document.body.contains(el) || !$("#oepl1Panel", el)) clearInterval(timer); else load(); }, 10000);
  $("#oepl1Scan", el).addEventListener("click", async e => {
    e.target.disabled = true;
    $("#oepl1Panel", el).hidden = false;
    $("#oepl1When", el).textContent = "looking…";
    try {
      const f = await post("/api/aps/oepl1-found/scan", {});
      showOepl1(f);
      if (!f.aps.length) toast(f.error || "No OEPL1 access point answered on this network.", f.error ? "error" : "info");
    } catch (err) { toast(err.message, "error"); }
    e.target.disabled = false;
  });
  $("#oepl1All", el).addEventListener("click", async () => {
    const aps = ((oepl1Found && oepl1Found.aps) || []).filter(a => a.probe && a.probe.supported && (!a.job || a.job.state === "failed"));
    if (aps.length && await moveConfirm(aps)) startMoves(aps);
  });
  $("#oepl1Found", el).addEventListener("click", async e => {
    const b = e.target.closest("[data-move]");
    if (!b) return;
    const a = ((oepl1Found && oepl1Found.aps) || []).find(x => x.ip === b.dataset.move);
    if (a && await moveConfirm([a])) startMoves([a]);
  });
}

// What answered at an IP address (POST /api/aps/ip-probe), and what can be done with it
function ipResultHTML(p) {
  if (p.kind === "oepl1") {
    const facts = `<div class="mono muted">${esc(p.env)} · OEPL1 ${esc(p.version)} · radio ${esc(p.radio || "?")} ${p.radio_mac ? esc(p.radio_mac) : ""}${p.channel ? " · channel " + p.channel : ""}</div>`;
    if (!p.supported) return `<p><b>OEPL1 access point</b>${p.alias ? " " + esc(p.alias) : ""}</p>${facts}<p class="err">${esc(p.reason)}</p>`;
    return `<p><b>OEPL1 access point</b>${p.alias ? " " + esc(p.alias) : ""}: it can be moved to OEPL2.</p>${facts}
      <div class="warn" style="margin:10px 0;padding:8px 10px;border-left:3px solid var(--poor);background:var(--soft);border-radius:4px">
        <b>This can only be undone by flashing OEPL1 by hand.</b> The AP gets the OEPL2 firmware on its ESP32-S3, then writes the OEPL2 AP
        firmware to its ESP32-C6 radio. Its OEPL1 tags stop being served by it (OEPL1 tags can move to OEPL2 from the OEPL1 tags list).
        Its WiFi settings are kept. Going back to OEPL1 means flashing the OEPL1 firmware yourself, over USB or as a file on the AP's new web page.</div>
      <label class="row small"><input type="checkbox" data-ok> I understand: move this AP to OEPL2</label>
      <div class="row end"><button class="btn danger solid" type="button" data-go>Move to OEPL2</button></div>`;
  }
  if (p.kind === "bridge") {
    const c = p.c6 || {}, w = p.wifi || {};
    const ready = c.state === "running";
    return `<p><b>OEPL2 access point</b> (S3 firmware ${esc(p.version || "?")}, board ${esc(p.board || "?")})</p>
      <div class="mono muted">${esc(p.device || "")} · WiFi ${esc(w.ssid || "?")} ${w.rssi ? w.rssi + " dBm" : ""} · radio ${esc(c.state || "?")}${c.version ? " OEPL2 AP " + esc(c.version) : ""}</div>
      ${ready ? "" : `<p class="muted">Its radio isn't running OEPL2 yet (${esc(c.flash_msg || c.state || "?")}): try again in a minute.</p>`}
      <div class="row end"><button class="btn primary" type="button" data-go ${ready ? "" : "disabled"}>Add it (${esc(p.target)})</button></div>`;
  }
  return `<p class="err">Nothing answered as an OEPL1 or OEPL2 access point at ${esc(p.ip)}${p.error ? ": " + esc(p.error) : ""}.</p>`;
}

// the move's progress, until it is done or stopped
function watchMove(out, ip, d) {
  const steps = [["downloading", "The AP downloads the OEPL2 firmware"], ["installing", "It writes the firmware"], ["restarting", "It restarts with OEPL2"],
    ["radio", "It writes OEPL2 to its radio"], ["claiming", "The coordinator claims the radio"], ["done", "Done"]];
  const tick = async () => {
    if (!document.body.contains(out)) return;
    let j = null;
    try { j = (await get("/api/aps/oepl1-migrate")).find(x => x.ip === ip); } catch (_) { /* next time */ }
    if (j) {
      // a stopped move keeps the step it stopped at (the job's "step" text names it)
      const at = j.state === "failed" ? Math.max(0, steps.findIndex(s => s[0] === j.failed_at)) : steps.findIndex(s => s[0] === j.state);
      out.innerHTML = `<p><b>Moving ${esc(ip)} to OEPL2</b> · ${esc(j.firmware)}</p>` + steps.map((s, i) =>
        `<div class="row" style="padding:3px 0">${i < at || j.state === "done" ? "✓" : i === at ? (j.state === "failed" ? "✕" : "▸") : "·"} <span class="${i > at && j.state !== "done" ? "muted" : ""}">${esc(s[1])}${i === at && j.state !== "done" && j.percent ? " " + j.percent + "%" : ""}</span></div>`).join("")
        + (j.error ? `<p class="err">${esc(j.error)}</p>` : "") + (j.state === "done" ? `<p>Added as AP <span class="mono">${esc(j.mac || "")}</span>.</p>` : "");
      if (j.state === "done" || j.state === "failed") return;
    }
    setTimeout(tick, 2000);
  };
  tick();
}

function addDialog() {
  const body = fromHTML(`<div class="stack">
    <div class="seg" id="addMode"><button data-m="usb" class="on">USB (set up)</button><button data-m="manual">By path</button><button data-m="ip">By IP</button><button data-m="flash">Flash a device</button></div>
    <form id="addIp" class="stack" hidden><p class="small muted" style="margin-top:0">An access point on your network, by its address: an OEPL1 AP
      (an ESP32-S3 with an ESP32-C6 radio) can be moved to OEPL2 from here, and one that runs the OEPL2 S3 firmware is added over TCP.</p>
      <div class="row"><input class="input code" name="ip" placeholder="192.168.1.20" autocomplete="off" spellcheck="false" style="flex:1">
        <input class="input" name="name" placeholder="name" autocomplete="off" style="width:140px"><button class="btn primary" type="submit">Look</button></div>
      <div id="ipResult" class="small"></div></form>
    <div id="addFlash" hidden><p class="small muted" style="margin-top:0">A fresh ESP32-C6/H2 (or one with other firmware) on USB: write the OEPL2 AP firmware to it, then it is set up as an access point.
      Full images come from local builds, the release sources (Settings) or an upload in the firmware library.</p><div id="flashList" class="small">Looking for USB devices…</div></div>
    <div id="addUsb"><p class="small muted" style="margin-top:0">Connect an ESP32-C6/H2 running the OEPL2 AP firmware over USB. It gets a new link key and a free channel.</p>
      <div id="cands" class="small">Looking for USB-attached APs…</div></div>
    <form id="addManual" class="stack" hidden>
      <label class="field">Path<input class="input code" name="target" placeholder="/dev/ttyUSB0, usb:<serial number>, COM3 or socket://192.168.1.20:4732" autocomplete="off" spellcheck="false"></label>
      <label class="field">Name<input class="input" name="name" placeholder="living room" autocomplete="off"></label>
      <label class="field">Link key (32 hex digits)<input class="input code" name="psk" placeholder="leave empty for a new AP" autocomplete="off" spellcheck="false">
        <span class="small muted">Leave it empty for an AP without a key: over USB it gets one directly; over the network or a UART it can be
          claimed within 10 minutes after switching it on. An AP that already has a key keeps it: paste it here (data/aps.json has it).</span></label>
      <div class="row end"><button class="btn primary" type="submit">Add</button></div>
    </form></div>`);
  let stopFlash = null;
  const d = modal({ title: "Add an access point", body, wide: true, onClose: () => stopFlash && stopFlash() });
  $("#addMode", d).addEventListener("click", e => {
    const b = e.target.closest("[data-m]");
    if (!b) return;
    for (const x of $("#addMode", d).children) x.classList.toggle("on", x === b);
    $("#addUsb", d).hidden = b.dataset.m !== "usb";
    $("#addManual", d).hidden = b.dataset.m !== "manual";
    $("#addIp", d).hidden = b.dataset.m !== "ip";
    $("#addFlash", d).hidden = b.dataset.m !== "flash";
    if (b.dataset.m === "flash" && !stopFlash) stopFlash = flashPanel($("#flashList", d));
  });
  $("#addIp", d).addEventListener("submit", async e => {
    e.preventDefault();
    const f = e.target, out = $("#ipResult", d), btn = f.querySelector("button");
    const ip = f.elements.namedItem("ip").value.trim(), name = f.elements.namedItem("name").value.trim();
    if (!ip) return;
    btn.disabled = true;
    out.innerHTML = `<p class="muted">Asking ${esc(ip)}…</p>`;
    try {
      const p = (await post("/api/aps/ip-probe", { ip })).probe;
      out.innerHTML = ipResultHTML(p);
      const go = $("[data-go]", out);
      if (go) go.addEventListener("click", async () => {
        if (p.kind === "oepl1") {
          if (!$("[data-ok]", out).checked) { toast("Tick the box first: the move can't be undone from here.", "error"); return; }
          go.disabled = true;
          try { await post("/api/aps/oepl1-migrate", { ip: p.ip, name }); watchMove(out, p.ip, d); }
          catch (err) { toast(err.message, "error"); go.disabled = false; }
        } else {
          go.disabled = true;
          try {
            const a = (await post("/api/aps/probe", { target: p.target })).ap;
            const body = { target: p.target, name };
            if (a && a.claimable) { if (!await claimDialog(a)) { go.disabled = false; return; } body.claim = true; }
            else if (a && a.has_psk) throw new Error(`AP ${a.mac} already has a link key: add it By path with its key.`);
            else throw new Error("the radio has no link key, but can't be claimed now: restart it on the AP's web page, then add it within 10 minutes.");
            const r = await post("/api/aps", body);
            toast(`AP ${r.mac} added on channel ${r.channel}.`);
            d.close();
          } catch (err) { toast(err.message, "error"); go.disabled = false; }
        }
      });
    } catch (err) { out.innerHTML = `<p class="err">${esc(err.message)}</p>`; }
    btn.disabled = false;
  });
  $("#addManual", d).addEventListener("submit", async e => {
    e.preventDefault();
    const f = e.target;
    const btn = f.querySelector("button");
    btn.disabled = true;
    try {
      const el = n => f.elements.namedItem(n).value.trim();  // (f.target / f.name are the form's own attributes)
      const body = { target: el("target"), name: el("name"), psk: el("psk") };
      if (!body.psk) {
        // no key given: ask the AP what it is first; one without a key can be claimed over this link
        let p = null;
        try { p = (await post("/api/aps/probe", { target: body.target })).ap; } catch (_) { /* an older AP: USB setup below */ }
        const usbEsp = p && p.target.startsWith("serial:") && /^ESP32/.test(p.chip || "");  // set up directly over USB
        if (p && p.claimable && !usbEsp) {
          if (!await claimDialog(p)) { btn.disabled = false; return; }
          body.claim = true;
        } else if (p && p.has_psk && !p.target.startsWith("serial:")) {
          throw new Error(`AP ${p.mac} already has a link key: paste it above (it is in data/aps.json of the coordinator that set it up).`);
        } else if (p && !p.has_psk && !p.target.startsWith("serial:")) {
          throw new Error(`AP ${p.mac} has no link key, but can't be claimed now: switch it off and on, then add it within 10 minutes (or set it up over USB).`);
        }
      }
      const r = await post("/api/aps", body);
      toast(`AP ${r.mac} added on channel ${r.channel}.`);
      d.close();
    } catch (err) { toast(err.message, "error"); btn.disabled = false; }
  });
  get("/api/aps/candidates").then(list => {
    const c = $("#cands", d);
    if (!c) return;
    if (!list.length) { c.textContent = "No unregistered AP found on USB."; return; }
    c.innerHTML = list.map((x, i) => x.error
      ? `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)"><span class="mono">${esc(x.port.split("/").pop())}</span><span class="muted">${esc(x.error)}</span></div>`
      : `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)"><span><b>${esc(x.chip)}</b> <span class="mono">${esc(x.mac)}</span>${x.registered ? " (known: gets a new key)" : ""}<br><span class="mono muted">${esc(x.port.split("/").pop())}</span></span>
          <span class="spacer"></span><input class="input" style="width:120px" placeholder="name" data-name="${i}"><button class="btn primary small" data-add="${i}">Add</button></div>`).join("");
    c.addEventListener("click", async e => {
      const b = e.target.closest("[data-add]");
      if (!b) return;
      const x = list[+b.dataset.add];
      b.disabled = true;
      try {
        const r = await post("/api/aps", { port: x.port, name: c.querySelector(`[data-name="${b.dataset.add}"]`).value });
        toast(`AP ${r.mac} added on channel ${r.channel}.`);
        d.close();
      } catch (err) { toast(err.message, "error"); b.disabled = false; }
    });
  }).catch(e => { const c = $("#cands", d); if (c) c.textContent = e.message; });
}

export function update(ctx) {
  const grid = $("#apgrid");
  if (!grid) return;
  setHTML($("#sum"), summaryHTML());
  const q = ctx.q;
  const aps = [...S.aps.values()].filter(a => !q || [a.name, a.mac, a.path, a.chip].some(v => v && v.toLowerCase().includes(q)));
  keyed(grid, aps, a => a.mac, apHTML);
  if (!aps.length) grid.innerHTML = `<div class="panel empty" style="grid-column:1/-1">${S.aps.size ? "No access points match." : "No access points yet: plug one in over USB and click <b>Add access point</b>."}</div>`;
  const leg = S.oepl1 || [];
  $("#legacyPanel").hidden = !leg.length;
  if (leg.length) {
    let tb = $("#legacy tbody");
    if (!tb) {
      $("#legacy").innerHTML = `<table class="list"><thead><tr><th>MAC</th><th>Board</th><th>Firmware</th><th>Battery</th><th>Channel</th><th>AP</th><th>RSSI</th><th>Last seen</th></tr></thead><tbody></tbody></table>`;
      tb = $("#legacy tbody");
    }
    keyed(tb, leg, r => r.mac, legacyHTML);
  }
}
