// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// The tag detail drawer: pictures, commands, queue, settings, every status field, recent activity.
import { api, del, patch, post } from "./api.js";
import { chooseDialog, confirmDialog, formDialog, modal } from "./dialogs.js";
import { S, changed } from "./store.js";
import { $, agoSpan, badge, battery, tagBadge, esc, fromHTML, hex4, icon, isExpert, kv, modeLabel, refreshChoices, setExpert, setHTML, showCodeState, sigBars, tagName, toast, when } from "./util.js";
import { decodeModel, pairTag } from "./pairing.js";
import { openUpload } from "./upload.js";
import { openNfc } from "./nfc.js";
import { ledText, openLed } from "./ledpattern.js";
import { openSegments, segSvg } from "./segments.js";
import { bindToggle, evHTML, filterEvents } from "./view-activity.js";

let mac = null;
const drawer = () => $("#drawer");

export function openTag(m) {
  mac = m;
  const d = drawer();
  d.innerHTML = `<header><h3 id="dTitle"></h3><span id="dBadge"></span><button class="x-close" id="dClose" aria-label="Close">×</button></header>
    <div class="body">
      <section><div class="shots" id="dShots"></div></section>
      <section><div class="row"><h4>Commands</h4><span class="spacer"></span><label class="check small" title="Diagnostic commands and fields: identify, scan, reboot, redraw, MAC change, RF wake, the raw check-in and identify data. Applies to every tag, in this browser"><input type="checkbox" id="dExpert"> expert</label></div><div class="row" id="dCmds"></div></section>
      <section><h4>Queue</h4><div id="dQueue"></div></section>
      <section><h4>Settings</h4><div id="dSet"></div></section>
      <section><div class="row"><h4>Status</h4><span class="spacer"></span><a class="btn small" id="dBundle" href="/api/tags/${encodeURIComponent(m)}/debug-bundle" download title="One zip with this tag's details, its activity and the coordinator log about it, keys removed: attach it to a bug report">${icon("download")}Debug bundle</a></div><div id="dStatus"></div></section>
      <section data-expert id="dModesSec"><h4>Refresh modes</h4><div id="dModes"></div></section>
      <section data-expert><h4>Last check-in</h4><div id="dCheckin"></div></section>
      <section data-expert><details><summary class="small muted">Identify packet</summary><div id="dIdent" style="margin-top:8px"></div></details></section>
      <section><h4>Recent activity</h4><div id="dEvents" class="panel"></div></section>
    </div>`;
  d._h = undefined;
  d.classList.add("open");
  d.setAttribute("aria-hidden", "false");
  $("#drawerScrim").hidden = false;
  $("#dClose").onclick = closeTag;
  $("#drawerScrim").onclick = closeTag;
  d.onclick = onClick;
  d.onchange = onChange;
  d.oninput = e => { if (e.target.id === "dCode") showCodeState(e.target, $("#dCodeState"), $("#dPair"), e); };
  d.onkeydown = e => { if (e.key === "Enter" && e.target.id === "dCode" && !$("#dPair").disabled) $("#dPair").click(); };
  bindToggle($("#dEvents"));
  updateDrawer();
}

export function closeTag() {
  mac = null;
  drawer().classList.remove("open");
  drawer().setAttribute("aria-hidden", "true");
  $("#drawerScrim").hidden = true;
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && mac && !document.querySelector("dialog[open]")) closeTag(); });

const INTERVALS = [10, 30, 60, 120, 300, 600, 900, 1800];

export function updateDrawer() {
  if (!mac) return;
  const t = S.tags.get(mac);
  if (!t) { closeTag(); return; }
  $("#dTitle").textContent = tagName(t);
  const ex = isExpert();
  $("#dExpert").checked = ex;
  for (const s of drawer().querySelectorAll("[data-expert]")) s.hidden = !ex;
  if (!t.refresh) $("#dModesSec").hidden = true;
  setHTML($("#dBadge"), tagBadge(t));
  const ratio = t.width && t.height ? `${t.width} / ${t.height}` : "auto";
  const fig = (id, cap) => `<figure>${id ? `<img src="/api/images/${id}.png" alt="" style="aspect-ratio:${ratio}">` : `<div class="noimg muted small">none</div>`}<figcaption>${esc(cap)}</figcaption></figure>`;
  const sg = t.segments;
  const segFig = (c, cap) => `<figure>${c && c.digits ? segSvg(sg.layout, c.digits, c.mask) : `<div class="noimg muted small">${c ? "can't be shown" : "not known"}</div>`}<figcaption>${esc(cap)}</figcaption></figure>`;
  const shots = $("#dShots");  // the pictures open what changes them: the Segments dialog or the image upload
  if (t.state === "paired") { shots.dataset.act = sg ? "segments" : "upload"; shots.title = sg ? "Set what it shows" : "Send an image"; }
  else { delete shots.dataset.act; shots.removeAttribute("title"); }
  setHTML($("#dShots"), t.state === "paired" && sg
    ? segFig(sg.content, "on screen") + (sg.pending ? segFig(sg.pending, "queued") : "")
    : t.state === "paired"
    ? fig(t.image_id, "on screen" + (t.image_id ? " · image " + t.image_id : "")) + (t.pending_image ? fig(t.pending_image.id, (t.status === "refreshing" ? "refreshing" : t.progress ? "sending" : "queued") + " · image " + t.pending_image.id) : "")
    : t.state === "accepting"
      ? `<div class="muted small">Code sent: waiting for the tag to confirm it (a few seconds).</div>`
      : `<div class="stack" style="width:100%"><label class="field">Code shown on the tag's screen
          <input class="input code" id="dCode" placeholder="xxxx-xxxx-xxxx-xxxx" autocomplete="off" spellcheck="false"></label>
          <div class="row"><button class="btn primary" data-act="pair" id="dPair" disabled>Pair</button><span class="codestate" id="dCodeState"></span></div>
          ${t.note ? `<div class="small" style="color:var(--poor)">${esc(t.note)}</div>` : ""}</div>`);

  const paired = t.state === "paired";
  const rf = t.rf_wake || {};
  const fwu = ex ? t.fw_update : t.fw_update_repo;  // outside expert mode: only updates from the release sources
  setHTML($("#dCmds"), paired ? `
    ${sg ? `<button class="btn primary" data-act="segments" title="Digits, letters and icons for the segmented display">Show segments…</button>` : `
    <button class="btn primary" data-act="upload">Send an image…</button>
    <button class="btn" data-act="testcard">Test card</button>`}
    ${(t.supports || {}).clean ? `<button class="btn" data-act="clean" title="Redraw the picture on screen with a refresh that clears ghosting">Clean display</button>` : ""}
    ${t.led ? `<button class="btn" data-act="led" title="Make the tag's LED flash a pattern of colours">LED pattern…</button>` : ""}
    ${(t.supports || {}).measure ? `<button class="btn" data-act="measure" title="Measure the battery now, at rest and with the radio on; the result comes about a second after the tag's next check-in">Measure battery</button>` : ""}
    ${fwu ? `<button class="btn primary" data-act="fw_update" ${fwu.blocked ? `disabled title="${esc(fwu.blocked)}"` : `title="${esc(fwu.name)}, from the firmware library"`}>Update to ${esc(fwu.version)}</button>` : ""}
    ${ex ? `<button class="btn" data-act="firmware" title="Send any firmware file (expert): an upload, or another version">Firmware update…</button>` : ""}
    ${t.nfc_info ? `<button class="btn" data-act="nfc" ${t.nfc_info.writable ? "" : 'disabled title="needs tag firmware 0012 or later"'}>NFC content…</button>` : ""}
    ${ex ? `<button class="btn" data-act="identify" title="Ask the tag to send its identify packet again">Identify</button>
    <button class="btn" data-act="scan" title="Scan all channels for the strongest AP">Scan for best AP</button>
    <button class="btn" data-act="reboot">Reboot</button>
    <button class="btn" data-act="redraw" ${!(t.supports || {}).redraw ? 'disabled title="this tag does not report redraw support"' : 'title="Draw the stored image again, optionally with the status icons"'}>Redraw…</button>
    <button class="btn" data-act="set_mac" ${t.caps == null ? 'disabled title="needs tag firmware 0010 or later"' : ""}>Change MAC…</button>
    ${rf.supported ? `<label class="switch" title="Wake on radio activity while sleeping. Costs some battery."><input type="checkbox" data-act-change="rf_wake" ${rf.enabled ? "checked" : ""}><span class="track"></span><span class="small">RF wake</span></label>` : ""}` : ""}
    ${(t.supports || {}).boot_update && [1, 3].includes(((t.info || {}).bootloader || {}).state) ? `<button class="btn danger" data-act="boot_update" title="Replace the tag's bootloader with the newer one its firmware carries">${t.info.bootloader.state === 3 ? "Finish the bootloader update…" : "Update bootloader…"}</button>` : ""}
    ${(t.supports || {}).label && !(t.model || {}).type_name && !((t.model || {}).model && (t.model || {}).text) ? `<button class="btn" data-act="label" title="Store the model code from the tag's label on the tag itself (write-once)">Add label info…</button>` : ""}
    ${(t.supports || {}).diag ? `<button class="btn" data-act="diag" title="The tag shows its diagnostics screen for about a minute, then its picture again">Show diagnostics</button>` : ""}
    ${(t.supports || {}).storage ? `<button class="btn" data-act="storage" title="Prepare the tag to be stored without a battery: blank screen, forgets its pairing, sleeps">Storage mode…</button>` : ""}
    <button class="btn danger" data-act="unpair">Unpair</button>
    <button class="btn danger" data-act="forget">Forget</button>
    <input type="file" id="dFw" accept=".bin" hidden>` : `<button class="btn danger" data-act="forget">Forget</button>`);

  setHTML($("#dQueue"), t.queue.length ? t.queue.map((it, i) => `<div class="qitem ${it.active ? "active" : ""}">
      <span class="n">${i + 1}</span><span class="l">${esc(it.label)}<div class="small muted">${it.active ? (t.progress && it.kind !== "command" ? "sending" : "with the APs, waiting for the tag") : "waiting"} · queued ${agoSpan(it.queued)}</div></span>
      <button class="btn small" data-cancel="${esc(it.id)}" title="Cancel">✕</button></div>`).join("")
    : `<div class="muted small">Nothing queued. Commands and images queue up here and go to the tag one after the other.</div>`);

  const ivOpts = INTERVALS.includes(t.interval) ? INTERVALS : [...INTERVALS, t.interval].sort((a, b) => a - b);
  setHTML($("#dSet"), `<div class="stack">
    <div class="row"><input class="input" id="dName" value="${esc(t.alias)}" placeholder="name this tag" maxlength="40" style="flex:1">
      <button class="btn" data-act="rename">Save name</button></div>
    ${paired ? `<label class="row small">Check in every <select class="input" id="dIval">${ivOpts.map(v => `<option value="${v}" ${v === t.interval ? "selected" : ""}>${v} s</option>`).join("")}</select>
      ${t.effective_interval !== t.interval ? `<span class="muted">now ${t.effective_interval} s (quiet hours)</span>` : ""}</label>` : ""}
    ${paired && t.refresh ? `<label class="row small">Refresh <select class="input" id="dRef">${refreshChoices(t).map(([v, l]) => `<option value="${esc(v)}" ${v === t.refresh.choice ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
      <label class="row small" title="A clearing refresh of the picture on screen when the last one is older than this">Clean the display every <select class="input" id="dClean">${CLEANS.map(([v, l]) => `<option value="${v}" ${v === t.refresh.clean_every_h ? "selected" : ""}>${l}</option>`).join("")}${CLEANS.some(c => c[0] === t.refresh.clean_every_h) ? "" : `<option selected value="${t.refresh.clean_every_h}">${t.refresh.clean_every_h} h</option>`}</select></label>
      ${ex ? `<label class="row small" title="The tag does a full refresh after at most this many quick ones (burn-in). 0 = the tag's own limit; a value can only make it earlier">Full refresh at least every <input class="input" id="dClr" type="number" min="0" max="255" value="${t.refresh.clear_after}" style="width:5em"> refreshes (0 = the tag's own limit)</label>` : ""}` : ""}
    ${paired && ex && t.battery_type ? batteryHTML(t) : ""}
    <label class="check small"><input type="checkbox" id="dEnc" ${localStorage.getItem("encrypt") === "1" ? "checked" : ""}> encrypt images in transit (slower; they are always authenticated)</label></div>`);

  const caps = t.cap_names ? t.cap_names.join(", ") || "none" : "not reported (firmware before 0010)";
  const rssiBy = Object.entries(t.rssi_by_ap || {}).map(([m, r]) => `${(S.aps.get(m) || {}).name || m.slice(-4)} ${r} dBm`).join(", ");
  setHTML($("#dStatus"), `<dl class="kv">
    <dt>MAC</dt><dd>${esc(t.mac)}${t.previous_macs && t.previous_macs.length ? ` (was ${esc(t.previous_macs.join(", "))})` : ""}</dd>
    ${t.forget_pending ? `<dt>forget</dt><dd style="font-family:inherit">after the tag confirms the unpair${t.forget_pending.until ? `, at the latest ${esc(when(t.forget_pending.until))}` : ""}
      <button class="btn small danger" data-act="forget_now">Forget now</button></dd>` : ""}
    ${t.mac_change ? `<dt>MAC change</dt><dd>to ${esc(t.mac_change.to)}: ${t.mac_change.sent ? "sent, waiting for the tag to check in with it" : "queued"}</dd>` : ""}
    <dt>type</dt><dd>${esc(t.type)} · ${esc(t.board)} (hw ${t.hw ?? "?"})</dd>
    ${(t.supports || {}).name ? `<dt>name on the tag</dt><dd>${t.name_on_tag ? esc(t.name_on_tag) : '<span class="muted">none yet</span>'}</dd>` : ""}
    ${t.model ? `<dt>label</dt><dd><span class="mono">${esc(t.model.model || "")}</span>${t.model.text ? " · " + esc(t.model.text) : ""}${t.model.type_name ? " · " + esc(t.model.type_name) : ""}</dd>` : ""}
    <dt>firmware</dt><dd>${hex4(t.fw)}${t.pending_firmware ? ` → ${hex4(t.pending_firmware.version)} queued` : t.fw_update ? ` · <b>${esc(t.fw_update.version)} available</b>${t.fw_update.blocked ? ` <span class="muted">(${esc(t.fw_update.blocked)})</span>` : ""}` : ""}</dd>
    <dt>state</dt><dd>${esc(t.state)} / ${esc(t.status)}${t.epd_state ? " · display " + esc(t.epd_state) : ""}</dd>
    <dt>battery</dt><dd>${battery(t.battery)}${t.battery_mv ? ` (${t.battery_mv} mV ${t.battery_loaded_mv != null ? "at rest, " + t.battery_loaded_mv + " mV with the radio on" : "reported, " + esc(t.battery.kind)})` : ""}${t.battery_at ? ` · measured ${agoSpan(t.battery_at)}` : ""}${t.power_state && t.power_state.code ? `<div class="small" style="color:var(--poor)">${esc(t.power_state.text)}</div>` : ""}</dd>
    ${t.energy ? `<dt>battery life</dt><dd style="font-family:inherit">${energyText(t)}</dd>` : ""}
    ${t.refresh ? `<dt>refresh</dt><dd>${refreshText(t.refresh)}</dd>` : ""}
    ${t.led ? `<dt>LED</dt><dd style="font-family:inherit">${ledText(t)}</dd>` : ""}
    <dt>temperature</dt><dd>${t.temp != null ? t.temp + " °C (rarely measured; often stale)" : "–"}</dd>
    <dt>signal</dt><dd>${sigBars(t.signal, true)} tag→AP ${t.rssi ?? "–"} dBm (LQI ${t.lqi ?? "–"}), AP→tag ${t.tag_rssi ?? "–"} dBm (LQI ${t.tag_lqi ?? "–"})</dd>
    <dt>access point</dt><dd>${esc(t.ap_name || "–")}${t.channel ? ", channel " + t.channel : ""}</dd>
    ${ex ? `<dt>heard by</dt><dd>${esc(rssiBy || "–")}</dd>` : ""}
    <dt>last seen</dt><dd>${agoSpan(t.last_seen)} (${esc(when(t.last_seen))})</dd>
    <dt>last boot</dt><dd>${t.last_boot ? esc(when(t.last_boot)) + (t.last_reset_reason ? " · " + esc(t.last_reset_reason) : "") : "–"}</dd>
    ${t.buttons || t.last_button ? `<dt>buttons</dt><dd>${t.buttons ? t.buttons.map(n => "button " + n).join(", ") : "–"}${t.last_button ? ` · last pressed: button ${t.last_button.n} ${agoSpan(t.last_button.at)}` : ""}</dd>` : ""}
    ${ex ? `<dt>last wake reason</dt><dd>${esc(t.last_wake_reason || t.wake || "–")}</dd>
    <dt>capabilities</dt><dd>${esc(caps)}</dd>` : ""}
    ${ex || rf.enabled ? `<dt>RF wake</dt><dd>${rf.supported ? (rf.enabled ? "on" : "off") : "not supported"}</dd>` : ""}
    ${(t.info || {}).bootloader ? `<dt>bootloader</dt><dd>${esc(t.info.bootloader.state_text)}${t.info.bootloader.state === 1 ? " (this firmware carries " + esc(t.info.bootloader.version) + ")" : ""}${t.info.bootloader.last_result ? " · last update: " + esc(t.info.bootloader.last_result) : ""}</dd>` : ""}
    <dt>NFC chip</dt><dd>${t.nfc == null ? "–" : !t.nfc ? "none" : nfcText(t.nfc_info)}</dd>
    ${t.late_s ? `<dt>check-in</dt><dd style="font-family:inherit;color:var(--poor)">overdue by ${t.late_s} s (expected every ${t.expected_interval} s)</dd>` : ""}
    <dt>interval</dt><dd>${t.interval} s set, ${t.effective_interval} s in effect${t.reported_interval ? ", tag reports " + t.reported_interval + " s" : ""}</dd>
    <dt>paired</dt><dd>${esc(when(t.paired_at))}</dd>
    <dt>first seen</dt><dd>${esc(when(t.first_seen))}</dd>
    ${t.note ? `<dt>note</dt><dd style="font-family:inherit;color:var(--poor)">${esc(t.note)}</dd>` : ""}</dl>`);

  if (t.refresh) setHTML($("#dModes"), `<table class="list small"><thead><tr><th>mode</th><th>time</th><th>inks</th><th>burn-in limit</th><th>°C</th><th>properties</th></tr></thead><tbody>${t.refresh.modes.map(m => `<tr>
      <td>${m.id}</td><td>${m.time_s ? m.time_s + " s" : "–"}</td><td>${esc(inkNames(t, m.inks))}</td><td>${m.max_row || "none"}</td><td>${m.t_min}..${m.t_max}</td>
      <td${m.caps & 0x180 ? ' style="color:var(--poor)"' : ""}>${esc(m.cap_names.join(", ") || "–")}</td></tr>`).join("")}</tbody></table>
    <div class="small muted">${t.refresh.sequence ? "Takes several modes in one go." : "One mode per refresh."} ${t.refresh.redraw_opts ? "Redraws take modes too." : ""}</div>`);
  const lc = t.last_checkin;
  setHTML($("#dCheckin"), lc ? kv(lc) : `<span class="muted small">No check-in since the coordinator started keeping them.</span>`);
  setHTML($("#dIdent"), kv(t.info));
  const ev = filterEvents({ checkins: true, mac, limit: 25 });
  setHTML($("#dEvents"), ev.length ? ev.map(evHTML).join("") : `<div class="empty">No activity yet.</div>`);
}

const CLEANS = [[0, "never"], [6, "6 hours"], [12, "12 hours"], [24, "day"], [48, "2 days"], [168, "week"]];

function refreshText(r) {
  const l = r.last;
  const m = l && r.modes.find(x => x.id === l.mode);
  let s = l ? `last: ${esc(m ? modeLabel(m) : "mode " + l.mode)}, took ${l.time_s} s, ${l.since_clear} since the last clearing refresh ${agoSpan(l.at)}` : "no refresh reported yet";
  if (r.last_clear_at) s += ` · cleared ${agoSpan(r.last_clear_at)}`;
  return s;
}

function inkNames(t, mask) {
  const names = (t.colors || []).map(c => c[0] === 255 && c[1] === 255 && c[2] === 255 ? "white" : !c[0] && !c[1] && !c[2] ? "black" : `rgb(${c.join(",")})`);
  return names.filter((_, i) => mask & (1 << i)).join(", ") || "–";
}

function nfcText(n) {
  if (!n) return "found";
  const parts = [n.chip || "found", n.ndef_bytes ? n.ndef_bytes + " bytes" : "", n.addr != null ? "I2C 0x" + Number(n.addr).toString(16) : ""];
  let s = esc(parts.filter(Boolean).join(", "));
  if (n.last) s += `<br>content: ${esc(n.last.summary || "?")}, ${n.last.ok ? "verified" : "<b>write failed</b>"} ${agoSpan(n.last.written)}`;
  else if (n.result && !n.result.ok) s += `<br><b>last write: ${esc(n.result.text)}</b>`;
  return s;
}

// Forget: for a paired tag, by default unpair first (the tag forgets its key and shows a pairing code again) and
// forget the record when the tag confirms; "forget anyway" stays possible from the queue / the drawer
function askForget(t) {
  const n = tagName(t);
  return new Promise(resolve => {
    let res = null;
    const body = fromHTML(`<div class="stack">
      <p style="margin:0">The coordinator drops ${esc(n)}'s record. A tag that is forgotten without unpairing keeps its key and
        keeps trying to check in; unpairing first makes it forget its key and show a pairing code, ready to pair again.</p>
      <label class="check"><input type="checkbox" id="fUnpair" checked> Send unpair first</label>
      <label class="check" style="margin-left:22px"><input type="checkbox" id="fConfirm" checked> Only forget when the tag confirmed the unpair command</label>
      <p class="small muted" id="fHow" style="margin:0"></p></div>`);
    const how = () => {
      const u = $("#fUnpair", body).checked, c = $("#fConfirm", body);
      c.disabled = !u;
      $("#fHow", body).textContent = !u ? "Forgets the tag now. It keeps its key until it is unpaired some other way (or its stored pairing is erased)."
        : c.checked ? "Queues an unpair; the record goes when the tag confirms it at a check-in (or after a day without a confirmation). Until then the tag shows “unpair, then forget” in its queue: cancel that item to keep the tag, or forget it from there anyway."
          : "Queues an unpair and forgets the record when the tag confirms it, or after three check-in intervals without a confirmation (the tag may then still have its key).";
    };
    body.addEventListener("change", how);
    how();
    modal({
      title: "Forget " + n + "?", body, onClose: () => resolve(res),
      buttons: [{ text: "Cancel" }, { text: "Forget", cls: "danger solid", onClick: d => {
        res = !$("#fUnpair", body).checked ? "now" : $("#fConfirm", body).checked ? "confirmed" : "sent";
        d.close();
      } }],
    });
  });
}

export async function runCommand(m, cmd, extra = {}) {
  const t = S.tags.get(m);
  const n = t ? tagName(t) : m;
  if (cmd === "forget" && t && t.state === "paired" && !extra.now) {
    const how = await askForget(t);
    if (!how) return;
    try {
      if (how === "now") await post(`/api/tags/${m}/command`, { cmd: "forget" });
      else await post(`/api/tags/${m}/command`, { cmd: "unpair", forget_after: how });
      toast(how === "now" ? "Forgotten." : "Unpair queued: the tag is forgotten when it confirms" + (how === "sent" ? " (or after three check-ins)." : "."));
    } catch (e) { toast(e.message, "error"); }
    return;
  }
  const ask = {
    unpair: ["Unpair " + n + "?", "The tag forgets its key and shows a new pairing code.", "Unpair"],
    forget: ["Forget " + n + "?", "The coordinator drops this tag's record. A paired tag keeps its key until it is unpaired.", "Forget"],
    reboot: ["Reboot " + n + "?", "The tag restarts at its next check-in.", "Reboot"],
  }[cmd];
  if (ask && !(await confirmDialog(ask[0], ask[1], ask[2], cmd !== "reboot"))) return;
  try {
    const r = await post(`/api/tags/${m}/command`, Object.assign({ cmd }, extra));
    toast(r.item ? `${r.item.label}: queued` : "Done.");
  } catch (e) { toast(e.message, "error"); }
}

async function onClick(e) {
  const c = e.target.closest("[data-cancel]");
  if (c) {
    try { await del(`/api/tags/${mac}/queue/${c.dataset.cancel}`); toast("Cancelled."); } catch (err) { toast(err.message, "error"); }
    return;
  }
  const a = e.target.closest("[data-act]");
  if (!a || a.disabled) return;
  const act = a.dataset.act, m = mac;
  if (act === "pair") {
    a.disabled = true;
    try { await pairTag(m, $("#dCode").value); } catch (err) { toast(err.message, "error"); a.disabled = false; }
  } else if (act === "upload") openUpload(m);
  else if (act === "nfc") openNfc(m);
  else if (act === "led") openLed(m);
  else if (act === "segments") openSegments(m, S.tags.get(m));
  else if (act === "testcard") {
    try { await post(`/api/tags/${m}/image`, { testcard: true, encrypt: localStorage.getItem("encrypt") === "1" ? "1" : "0" }); toast("Test card queued."); }
    catch (err) { toast(err.message, "error"); }
  } else if (act === "rename") {
    try { await patch(`/api/tags/${m}`, { alias: $("#dName").value }); toast("Saved."); $("#dName").blur(); }
    catch (err) { toast(err.message, "error"); }
  } else if (act === "set_mac") {
    const v = await formDialog("Change the tag's MAC", [{ name: "mac", label: "New MAC (16 hex digits)", mono: true, placeholder: "0000021c0a0b0c11",
      hint: "Not all 0 or all F, and not used by another tag. The tag reboots with it; its record moves over when it checks in." }], "Queue change",
      async v => {
        const s = v.mac.replace(/[\s:.-]/g, "").toLowerCase();
        if (!/^[0-9a-f]{16}$/.test(s)) throw new Error("A MAC is 16 hex digits.");
        if (/^0+$/.test(s) || /^f+$/.test(s)) throw new Error("All-zero and all-FF MACs are not allowed.");
        if (S.tags.has(s)) throw new Error("Another tag already uses this MAC.");
        await post(`/api/tags/${m}/command`, { cmd: "set_mac", mac: s });
        return true;
      });
    if (v) toast("MAC change queued.");
  } else if (act === "diag") {
    runCommand(m, "diag", {});
  } else if (act === "label") {
    const v = await formDialog("Label info for " + tagName(S.tags.get(m)), [
      { name: "model", label: "Model on the label (after MODEL:)", placeholder: "EL075H3BRA", mono: true,
        hint: "The tag keeps it in its infopage: written once, it can't be changed without a programmer." },
      { name: "type_name", label: "Type name (optional, at most 16 characters)", placeholder: "M3 7.5 black",
        hint: "Sent openly while the tag looks for a coordinator, like the model code: no personal names." },
    ], "Write to the tag", async val => {
      const d = decodeModel(val.model);
      if (!d) throw new Error("A model code looks like EL075H3BRA.");
      if (!(await confirmDialog("Write this to the tag?", `${val.model.toUpperCase()}: ${d}${val.type_name ? ", “" + val.type_name + "”" : ""}. This can only be written once.`, "Write", true))) return false;
      await post(`/api/tags/${m}/command`, { cmd: "label", model: val.model, type_name: val.type_name });
      return true;
    });
    if (v) toast("Label info queued: the tag writes it at its next check-in.");
  } else if (act === "redraw") {
    const v = await chooseDialog("Redraw " + tagName(S.tags.get(m)) + "?", "The tag draws its stored image again at its next check-in. " +
      "“With both icons” adds the no-signal and low-battery icons, to check where they go; “As normal” draws it as it should look.",
      [{ text: "As normal", value: "normal" }, { text: "With both icons", value: "icons", cls: "primary" }]);
    if (v) runCommand(m, "redraw", { icons: v === "icons" ? ["no-signal", "battery"] : [] });
  } else if (act === "fw_update") {
    const tt = S.tags.get(m) || {}, u = isExpert() ? tt.fw_update : tt.fw_update_repo;
    if (!u || !await confirmDialog("Update to firmware " + u.version + "?", "Sends " + u.name + " to " + tagName(S.tags.get(m)) +
      " at its next check-in. It takes a minute or two; keep the tag powered meanwhile.", "Update")) return;
    try {
      const j = await api(`/api/tags/${m}/firmware`, { method: "POST", body: { id: u.id } });
      toast(`Firmware ${j.build} ${hex4(j.version)} queued.`);
    } catch (err) { toast(err.message, "error"); }
  } else if (act === "firmware") {
    const inp = $("#dFw");
    inp.onchange = async () => {
      const f = inp.files[0];
      inp.value = "";
      if (!f) return;
      const force = await chooseDialog("Send firmware " + f.name + "?", "The image must be for the build the tag reports (" +
        ((S.tags.get(m).info || {}).build || "unknown") + "). Choose “Other build” only for a deliberate cross-build update.",
        [{ text: "Other build (force)", value: "force", cls: "danger" }, { text: "Send", value: "same", cls: "primary" }]);
      if (!force) return;
      const fd = new FormData();
      fd.append("file", f);
      fd.append("force", force === "force" ? "1" : "0");
      try {
        const j = await api(`/api/tags/${m}/firmware`, { method: "POST", body: fd });
        toast(`Firmware ${j.build} ${hex4(j.version)} queued.`);
      } catch (err) { toast(err.message, "error"); }
    };
    inp.click();
  } else if (act === "boot_update") {
    const t = S.tags.get(m), bl = (t.info || {}).bootloader || {};
    const body = fromHTML(`<div class="stack">
      <p style="margin:0">${esc(tagName(t))}'s firmware carries a newer bootloader (${esc(bl.version || "?")}). At its next check-in the tag
        replaces the bootloader it has now, then reports the result.</p>
      <p style="margin:0;color:var(--bad)"><b>Risk:</b> if the tag loses power during the few hundred milliseconds in which it rewrites the first
        flash page, it no longer starts, and only a programmer (SWD) can bring it back. Use a fresh battery, and don't touch the tag
        until it has reported the result.</p>
      <label class="check"><input type="checkbox" id="buOk"> I understand, and can recover the tag with a programmer if needed</label></div>`);
    modal({ title: "Update the bootloader of " + tagName(t) + "?", body, buttons: [{ text: "Cancel" }, { text: "Update bootloader", cls: "danger solid", onClick: async d => {
      if (!$("#buOk", body).checked) { toast("Tick the box first.", "error"); return; }
      d.close();
      try { await post(`/api/tags/${m}/command`, { cmd: "boot_update" }); toast("Bootloader update queued: the tag does it at its next check-in."); }
      catch (err) { toast(err.message, "error"); }
    } }] });
  } else if (act === "storage") {
    const n = tagName(S.tags.get(m));
    const body = fromHTML(`<div class="stack">
      <p style="margin:0">For storing ${esc(n)} without a battery, with nothing burnt into the screen. At its next check-in the tag:</p>
      <ol style="margin:0;padding-left:20px">
        <li>confirms the command,</li>
        <li>forgets its pairing (key and stored image),</li>
        <li>makes its screen fully white, twice, with its longest refresh,</li>
        <li>sleeps without ever waking up: no check-ins, no buttons, until its battery is removed.</li>
      </ol>
      <p style="margin:0">When the tag has confirmed, it is <b>forgotten here</b> as well. Next time it gets a battery it starts as a new,
        unpaired tag that shows a pairing code. Take the battery out once the screen has gone white.</p></div>`);
    modal({ title: "Storage mode for " + n + "?", body, buttons: [{ text: "Cancel" }, { text: "Send", cls: "primary", onClick: async d => {
      d.close();
      try { await post(`/api/tags/${m}/command`, { cmd: "storage" }); toast("Storage mode queued: the tag gets it at its next check-in."); }
      catch (err) { toast(err.message, "error"); }
    } }] });
  } else if (act === "forget_now") {
    if (!(await confirmDialog("Forget " + tagName(S.tags.get(m)) + " now?", "Without waiting for the unpair: the tag may keep its key and keep trying to check in.", "Forget now", true))) return;
    try { await post(`/api/tags/${m}/command`, { cmd: "forget" }); toast("Forgotten."); } catch (err) { toast(err.message, "error"); }
  } else runCommand(m, act);
}

// Expert: the battery the tag runs on (its thresholds, spec/06) and its capacity for the estimate
function batteryHTML(t) {
  const b = t.battery_type, cur = b.pending ?? b.current;
  const mv = e => `icon below ${(e.low_mv / 1000).toFixed(2)} V, no updates below ${(e.no_update_mv / 1000).toFixed(2)} V`;
  return `<label class="row small" title="The cells in the tag. It sets the tag's own thresholds (${b.types.map(e => esc(e.name) + ": " + mv(e)).join("; ")}). Choose what is really in it: NiMH thresholds on other cells show the low-battery icon late.">Battery
      <select class="input" id="dBatt">${b.types.map(e => `<option value="${e.type}" ${e.type === cur ? "selected" : ""}>${esc(e.name)}${e.text ? " (" + esc(e.text) + ")" : ""}</option>`).join("")}</select>
      ${b.pending != null && b.pending !== b.current ? `<span class="muted">queued; the tag has ${esc(b.name)}</span>` : ""}</label>
    <label class="row small" title="For the battery-life estimate only (the coordinator keeps it). Empty: ${b.tag_capacity_mah ? "the tag's figure, " + b.tag_capacity_mah + " mAh" : "unknown"}">Capacity
      <input class="input" id="dCap" type="number" min="0" max="100000" step="50" style="width:7em" value="${b.capacity_mah || ""}" placeholder="${b.tag_capacity_mah || "unknown"}"> mAh</label>`;
}

function lifeText(months) {
  if (months < 1) return "less than a month";
  if (months < 18) return `about ${Math.round(months)} months`;
  if (months <= 60) return `about ${(months / 12).toFixed(1)} years`;
  return "over 5 years (by then the cells' own self-discharge and age decide)";
}

function energyText(t) {
  const e = t.energy, p = e.parts;
  let s = `about ${e.avg_uA} µA on average: ${e.mah_per_year} mAh a year`;
  const bits = [`check-ins ${p.checkins_uA} µA`];
  if (p.pictures_uA != null) bits.push(e.pictures_per_day ? `pictures ${p.pictures_uA} µA (${e.pictures_per_day} a day, ${e.picture_mC} mC each)` : "no pictures in the last 14 days");
  s += ` <span class="muted">(${bits.join(", ")})</span>`;
  if (e.months != null) s += `. With ${e.capacity_mah} mAh: <b>${lifeText(e.months)}</b>`;
  else if (t.battery_type) s += `. <span class="muted">For how long a battery lasts, give its capacity (expert settings)</span>`;
  const notes = [];
  if (!e.energy) notes.push("pictures not counted: the tag doesn't report what they cost");
  else if (!e.refresh_known) notes.push("the display's refresh is not known for this tag: not counted");
  notes.push("LED patterns not counted; an estimate from the maker's measurement at room temperature");
  return s + `<div class="small muted">${notes.join(" · ")}</div>`;
}

async function onChange(e) {
  if (e.target.id === "dBatt") {
    try { await patch(`/api/tags/${mac}`, { battery_type: +e.target.value }); toast("Battery type queued: the tag takes it at its next check-in."); } catch (err) { toast(err.message, "error"); }
  } else if (e.target.id === "dCap") {
    try { await patch(`/api/tags/${mac}`, { battery_capacity_mah: +e.target.value || 0 }); toast("Capacity saved."); } catch (err) { toast(err.message, "error"); }
  } else if (e.target.id === "dIval") {
    try { await patch(`/api/tags/${mac}`, { interval: +e.target.value }); toast("Interval saved."); } catch (err) { toast(err.message, "error"); }
  } else if (e.target.id === "dRef" || e.target.id === "dClean" || e.target.id === "dClr") {
    const k = { dRef: "refresh", dClean: "clean_every_h", dClr: "clear_after" }[e.target.id];
    const v = e.target.id === "dRef" ? e.target.value : +e.target.value;
    try { await patch(`/api/tags/${mac}`, { [k]: v }); toast("Refresh setting saved."); } catch (err) { toast(err.message, "error"); }
  } else if (e.target.id === "dExpert") {
    setExpert(e.target.checked);
    changed("all");  // the drawer and the tag cards
  } else if (e.target.id === "dEnc") {
    localStorage.setItem("encrypt", e.target.checked ? "1" : "0");
  } else if (e.target.dataset.actChange === "rf_wake") {
    await runCommand(mac, "rf_wake", { on: e.target.checked });
  }
}
