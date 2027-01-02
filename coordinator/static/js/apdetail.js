// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// The access point drawer (the right-hand panel, shared with the tag drawer): an AP's details grouped as Radio,
// Connection, Firmware, Tags, Statistics (expert) and Manage. Also the AP actions, for the cards and list rows too.
import { del, patch, post } from "./api.js";
import { confirmDialog, formDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, agoSpan, badge, esc, icon, isExpert, setHTML, tagName, toast } from "./util.js";
import { apFirmwareDialog, otaHTML } from "./apfw.js";
import { openChannels } from "./chanscan.js";
import { closeTag } from "./tagdetail.js";

export const CHANNELS = [15, 20, 25, 26];  // the channels tags scan (spec/03): the only ones an AP can be set to
const TX_STEPS = [20, 15, 10, 5, 0, -5, -10, -15, -20, -24];
let mac = null;
const drawer = () => $("#drawer");

export function apStatus(a) {
  return a.paused ? badge("rfoff", "link paused") : !a.up ? badge("offline", "offline") : a.rf_enabled ? badge("online", "online") : badge("rfoff", "RF off");
}

export function txHTML(a) {
  const v = a.tx_power ?? 10, steps = TX_STEPS.includes(v) ? TX_STEPS : [...TX_STEPS, v].sort((x, y) => y - x);
  const applied = a.tx_power_applied != null && a.tx_power_applied !== v ? ` <span class="muted small" title="What the radio applied">(${a.tx_power_applied})</span>` : "";
  return `<select class="input small" data-act="txp" title="The AP's transmit power. Lower it to make tags prefer another AP, or to test range. The radio rounds to what it supports.${a.tx_power_runtime ? "" : " This AP firmware applies it with a new session (a short reconnect)."}">
    ${steps.map(s => `<option value="${s}" ${s === v ? "selected" : ""}>${s > 0 ? "+" : ""}${s} dBm${s === 10 ? " (default)" : ""}</option>`).join("")}</select>${applied}`;
}

function channelHTML(a) {
  const others = ch => [...S.aps.values()].filter(x => x.mac !== a.mac && x.channel === ch).map(x => x.name);
  return `<select class="input small" data-act="channel" title="Automatic: the coordinator picks the quietest free channel after a measurement. A channel chosen here stays until you pick Automatic again.">
    <option value="auto" ${a.channel_auto ? "selected" : ""}>Automatic${a.channel_auto && a.channel ? ` (now ${a.channel})` : ""}</option>
    ${CHANNELS.map(c => { const o = others(c); return `<option value="${c}" ${!a.channel_auto && a.channel === c ? "selected" : ""}>Channel ${c}${o.length ? " · also " + esc(o.join(", ")) : ""}</option>`; }).join("")}</select>`;
}

// an S3+C6 AP's own side (OEPL2 S3 firmware, side channel): its WiFi and whether its screen gets the AP's state
export function bridgeHTML(a, long = false) {
  const b = a.bridge;
  if (!b) return "";
  const wifi = b.wifi ? esc(b.wifi) + (b.rssi ? ` (${b.rssi} dBm)` : "") : "–";
  const j = a.bridge_job, ver = (b.marker || "").split("/")[3];
  const job = j && j.state !== "done" ? `<div class="${j.state === "failed" ? "err" : "small muted"}">S3 firmware ${esc(j.firmware)}: ${esc(j.error || j.step)}${j.percent && j.state !== "failed" ? " " + j.percent + "%" : ""}</div>` : "";
  const upd = a.bridge_update && !(j && !["done", "failed"].includes(j.state)) ? ` <button class="btn small" data-act="bridge_update" title="${esc(a.bridge_update.file)}">Update S3 to ${esc(a.bridge_update.version)}</button>` : "";
  if (long) return `<dt>S3 (WiFi)</dt><dd>${wifi}${b.ip ? ` · <a href="http://${esc(b.ip)}/" target="_blank" rel="noopener">${esc(b.ip)}</a>` : ""}</dd>
    <dt>S3 firmware</dt><dd>${esc(ver || "?")}${upd}</dd><dt>its screen</dt><dd>${b.connected ? "gets the AP's state" : "not connected"}</dd>${job ? `<dt></dt><dd>${job}</dd>` : ""}`;
  return `<div class="path"><span class="kind">S3</span><span title="${esc(b.marker || "")}">WiFi ${wifi}${b.ip ? " · " + esc(b.ip) : ""}${ver ? " · S3 " + esc(ver) : ""}${b.connected ? "" : " · screen not connected"}</span>${upd}</div>${job}`;
}

export function openAp(m) {
  closeTag();
  mac = m;
  const d = drawer();
  d.innerHTML = `<header><h3 id="aTitle"></h3><span id="aBadge"></span><button class="x-close" id="aClose" aria-label="Close">×</button></header>
    <div class="body" data-mac="${esc(m)}" id="aBody"></div>`;
  d._h = undefined;
  d.classList.add("open");
  d.setAttribute("aria-hidden", "false");
  $("#drawerScrim").hidden = false;
  $("#aClose").onclick = closeAp;
  $("#drawerScrim").onclick = closeAp;
  d.onclick = e => { const a = e.target.closest("[data-act]"); if (a && e.type === "click" && !["rf", "txp", "channel"].includes(a.dataset.act)) apAct(a.dataset.act, m, a); };
  d.onchange = e => { const a = e.target.closest("[data-act]"); if (a && ["rf", "txp", "channel"].includes(a.dataset.act)) apAct(a.dataset.act, m, a); };
  d.oninput = null;
  d.onkeydown = null;
  updateApDrawer();
}

export function closeAp() {
  if (!mac) return;
  mac = null;
  drawer().classList.remove("open");
  drawer().setAttribute("aria-hidden", "true");
  $("#drawerScrim").hidden = true;
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && mac && !document.querySelector("dialog[open]")) closeAp(); });

const sec = (ic, title, body, extra = "") => `<section class="dsec"><header>${icon(ic)}<h4>${esc(title)}</h4><span class="spacer"></span>${extra}</header>${body}</section>`;

export function updateApDrawer() {
  if (!mac) return;
  const a = S.aps.get(mac);
  if (!a) { closeAp(); return; }
  const ex = isExpert();
  $("#aTitle").textContent = a.name;
  setHTML($("#aBadge"), apStatus(a) + (a.on_trial ? badge("trial", "on trial") : ""));
  const tags = [...S.tags.values()].filter(t => t.ap === a.mac).sort((x, y) => tagName(x).localeCompare(tagName(y)));
  const st = (a.stats && a.stats.last) || null;
  const fwBtn = ex ? `<button class="btn small" data-act="firmware" ${a.up ? "" : "disabled"} title="Any firmware from the library, uploads too">Firmware…</button>`
    : a.fw_update_repo && a.ota_capable ? `<button class="btn small primary" data-act="ap_update" ${a.up ? "" : "disabled"} title="${esc(a.fw_update_repo.file)}, from the release sources">Update to ${esc(a.fw_update_repo.version)}</button>` : "";
  setHTML($("#aBody"), `
    <div class="herofacts">
      <div><span>Channel</span><b>${a.channel ?? "–"}</b><small>${a.channel_auto ? "automatic" : "set by hand"}</small></div>
      <div><span>Tags</span><b>${a.clients}</b><small>${a.max_tags ? `${a.keys} / ${a.max_tags} keys` : a.keys + " keys"}</small></div>
      <div><span>Link</span><b>${a.up && a.rtt_ms != null ? a.rtt_ms + " ms" : "–"}</b><small>${a.link === "tcp" ? "TCP" : "serial"}</small></div>
    </div>
    ${!a.up && a.error && !a.paused ? `<div class="err">${esc(a.error)}</div>` : ""}
    ${sec("ap", "Radio", `<dl class="kv wide">
        <dt>channel</dt><dd>${channelHTML(a)} <button class="btn small" data-act="channels" ${a.up && a.scan_capable ? "" : `disabled title="${a.up ? "needs AP firmware 030D or later" : "the AP is offline"}"`}>Measure…</button></dd>
        <dt>TX power</dt><dd>${ex ? txHTML(a) : (a.tx_power ?? 10) + " dBm"}</dd>
        ${ex || !a.rf_enabled ? `<dt>radio</dt><dd><label class="switch" title="Switch the AP's radio off: it stops answering tags at once, and they move to another AP."><input type="checkbox" data-act="rf" ${a.rf_enabled ? "checked" : ""}><span class="track"></span><span class="small">${a.rf_enabled ? "on" : "off"}</span></label></dd>` : ""}
        <dt>image cache</dt><dd>${a.chunk_cache_kb ? a.chunk_cache_kb + " KB" : "–"}</dd>
        <dt>free memory</dt><dd>${a.free_heap ? Math.round(a.free_heap / 1024) + " KB" : "–"}</dd></dl>`)}
    ${sec("link", "Connection", `<dl class="kv wide">
        <dt>path</dt><dd class="mono">${esc(a.path)} <button class="btn small" data-act="move">Change…</button></dd>
        <dt>MAC</dt><dd class="mono">${esc(a.mac)}</dd>
        ${bridgeHTML(a, true)}
        ${ex || a.paused ? `<dt>link</dt><dd><button class="btn small" data-act="pause" title="Close the link to this AP and stop connecting to it, e.g. while another program uses its port (a bootloader recovery). It keeps its key and settings.">${a.paused ? "Resume link" : "Pause link"}</button></dd>` : ""}</dl>`)}
    ${sec("chip", "Firmware", `<dl class="kv wide">
        <dt>chip</dt><dd>${esc(a.chip || "?")}</dd>
        <dt>firmware</dt><dd class="mono">${esc(a.fw || "?")}${a.fw_update_repo ? ` <span class="badge queued" title="${esc(a.fw_update_repo.file)}">${esc(a.fw_update_repo.version)} available</span>` : ""} ${fwBtn}</dd></dl>${otaHTML(a)}`)}
    ${sec("tag", `Tags on this AP (${tags.length})`, tags.length ? `<div class="chips">${tags.slice(0, 40).map(t => `<a class="chip" href="#/tags?ap=${encodeURIComponent(a.mac)}&view=list" title="${esc(t.mac)}">${esc(tagName(t))}</a>`).join("")}${tags.length > 40 ? `<span class="muted small">and ${tags.length - 40} more</span>` : ""}</div>`
      : `<div class="muted small">No tags use this AP right now.</div>`, tags.length ? `<button class="btn small" data-act="clients">Show in the tag list</button>` : "")}
    ${ex && st ? sec("grid", "Statistics", `<dl class="kv wide">
        <dt>block requests</dt><dd>${st.block_reqs} · served ${st.served} · deferred ${st.deferred} · waits ${st.waits}</dd>
        <dt>image chunks</dt><dd>${st.chunks_used} cached · ${st.chunk_in} in · ${st.chunk_evict} evicted</dd>
        <dt>tags</dt><dd>${st.tags}${st.max_tags ? " / " + st.max_tags : ""} · ${st.tag_evict} evicted · ${st.key_ask} key requests</dd>
        <dt>link errors</dt><dd>${st.link_bad}</dd><dt>measured</dt><dd>${agoSpan(st.t)}</dd></dl>`) : ""}
    ${sec("cog", "Manage", `<div class="row"><button class="btn small" data-act="rename">Rename…</button><span class="spacer"></span><button class="btn small danger" data-act="remove">Remove…</button></div>`)}`);
}

// the actions (cards, list rows and the drawer)
export async function apAct(act, m, el) {
  const ap = S.aps.get(m);
  if (!ap) return;
  try {
    if (act === "detail") openAp(m);
    else if (act === "clients") { closeAp(); location.hash = `#/tags?ap=${encodeURIComponent(m)}&view=list`; }
    else if (act === "firmware") apFirmwareDialog(m);
    else if (act === "ap_update") {
      const u = ap.fw_update_repo;
      if (!u || !await confirmDialog("Update " + ap.name + " to " + u.version + "?", "The AP restarts into the new firmware and keeps it once the coordinator reaches it again; its tags miss a check-in at most.", "Update")) return;
      await post(`/api/aps/${m}/update`, { file: u.id });
      toast(ap.name + ": firmware update started.");
    } else if (act === "bridge_update") {
      const u = ap.bridge_update;
      if (!u || !await confirmDialog("Update the S3 firmware of " + ap.name + " to " + u.version + "?", "The AP's ESP32-S3 (WiFi, the link to its radio, its screen) restarts into the new firmware; its radio keeps running, the link is back within a minute.", "Update")) return;
      await post(`/api/aps/${m}/bridge-update`, {});
      toast(ap.name + ": S3 firmware update started.");
    } else if (act === "channels") openChannels(m);
    else if (act === "channel") {
      const v = el.value;
      if (v === "auto") { await patch("/api/aps/" + m, { channel: "auto" }); toast(ap.name + ": channel chosen automatically (after its next measurement)."); return; }
      const ch = +v, other = [...S.aps.values()].filter(x => x.mac !== m && x.channel === ch).map(x => x.name);
      const move = ap.clients ? ` Its ${ap.clients} tag(s) look for it again: a minute or two.` : "";
      const ok = await confirmDialog(`Set ${ap.name} to channel ${ch}?`, (other.length
        ? `Channel ${ch} is also used by ${other.join(", ")}. APs on one channel share it: their tags hear both, and the busier it is, the slower they get. With more APs than channels (four) that can't be avoided.`
        : `The channel stays ${ch} until you choose Automatic again.`) + move, other.length ? "Share the channel" : "Set channel");
      if (!ok) { updateApDrawer(); el.value = ap.channel_auto ? "auto" : String(ap.channel); return; }
      await patch("/api/aps/" + m, { channel: ch, share: other.length > 0 });
      toast(ap.name + ": channel " + ch + ".");
    } else if (act === "txp") {
      await patch("/api/aps/" + m, { tx_power: +el.value });
      toast(ap.name + ": TX power " + el.value + " dBm");
    } else if (act === "rf") {
      const on = el.checked;
      if (!on && !(await confirmDialog("Switch off the radio of " + ap.name + "?", "The AP stops answering tags at once. Its tags move to another AP (if there is one in range) after a few missed check-ins.", "Switch off", true))) { el.checked = true; return; }
      await patch("/api/aps/" + m, { rf_enabled: on });
      toast(ap.name + ": radio " + (on ? "on" : "off"));
    } else if (act === "pause") {
      const p = !ap.paused;
      if (p && !(await confirmDialog("Pause the link to " + ap.name + "?", "The coordinator closes its connection to this AP and makes no connection attempts until you resume it, so another program can use the AP's port (for example a bootloader recovery). The AP's tags move to another AP after a few missed check-ins.", "Pause link", true))) return;
      await patch("/api/aps/" + m, { paused: p });
      toast(ap.name + ": link " + (p ? "paused" : "resumed"));
    } else if (act === "rename") {
      const v = await formDialog("Rename " + ap.name, [{ name: "alias", label: "Name", value: ap.alias || ap.name }]);
      if (v) { await patch("/api/aps/" + m, { alias: v.alias }); toast("Renamed."); }
    } else if (act === "move") {
      const v = await formDialog("Connection path of " + ap.name, [{ name: "target", label: "Serial device or socket://host:port", value: ap.path, mono: true,
        hint: "E.g. /dev/serial/by-id/… or usb:<serial number> for USB (COM3 on Windows), or socket://192.168.1.20:4732 for a TCP-to-UART bridge. The AP keeps its link key." }], "Reconnect");
      if (v) { await patch("/api/aps/" + m, { target: v.target }); toast("Reconnecting on the new path."); }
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
        await del("/api/aps/" + m + (choice.release ? "?release=1" : ""));
        toast(choice.release ? "Released and removed: claim it on the other coordinator within 10 minutes." : "Removed.");
        closeAp();
      }
    }
  } catch (err) { toast(err.message, "error"); }
}
