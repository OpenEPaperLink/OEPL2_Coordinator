// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Channel measurement (OEPL2_Protocol spec/12): ask an AP how busy each 802.15.4 channel is, and show it as one stacked
// bar per channel: the share of time the channel was busy, split into the kind of traffic heard. Only 15, 20, 25 and
// 26 can be chosen for an AP; the others are shown for context. A recommendation and a table view come with it.
import { api, get, patch, post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, esc, fromHTML, toast } from "./util.js";

const SERIES = [  // fixed order, categorical slots 1..4 (app.css --viz-1..4)
  { key: "zigbee", label: "Zigbee-like 802.15.4", v: "--viz-1" },
  { key: "thread", label: "Thread-like 802.15.4", v: "--viz-2" },
  { key: "oepl2", label: "other OEPL2 network", v: "--viz-3" },
  { key: "other", label: "something else (Wi-Fi, Bluetooth, …)", v: "--viz-4" },
];
const W = 720, H = 260, PAD = { l: 44, r: 12, t: 26, b: 46 }, GAP = 2;
const pct = x => Math.round(100 * x) + "%";

function chartSVG(v) {
  const res = new Map((v.results || []).map(r => [r.channel, r]));
  const chans = v.channels && v.channels.length ? v.channels : Array.from({ length: 16 }, (_, i) => 11 + i);
  const iw = W - PAD.l - PAD.r, ih = H - PAD.t - PAD.b;
  const top = Math.max(0.2, Math.min(1, Math.ceil((Math.max(0, ...[...res.values()].map(r => r.busy_share)) + 0.05) * 10) / 10));
  const y = s => PAD.t + ih - (s / top) * ih;
  const step = iw / chans.length, bw = Math.min(30, step * 0.6);
  const rec = v.recommendation && v.recommendation.channel;
  let g = "";
  for (let t = 0; t <= top + 1e-9; t += top <= 0.3 ? 0.05 : 0.1) {  // recessive grid
    g += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(t)}" y2="${y(t)}" class="viz-grid"/>
      <text x="${PAD.l - 6}" y="${y(t) + 4}" class="viz-tick" text-anchor="end">${pct(t)}</text>`;
  }
  chans.forEach((c, i) => {
    const cx = PAD.l + step * i + step / 2, r = res.get(c);
    const usable = v.choosable.includes(c);
    const tags = [];
    if (c === v.channel) tags.push("this AP");
    else if (v.other_aps[c]) tags.push(v.other_aps[c]);
    if (c === rec && c !== v.channel) tags.push("best");
    const hs = (v.history || {})[c];
    if (hs && hs.unusable) tags.push("always busy");
    g += `<text x="${cx}" y="${H - PAD.b + 16}" text-anchor="middle" class="viz-tick${usable ? " viz-usable" : ""}">${c}</text>`;
    if (tags.length) g += `<text x="${cx}" y="${H - PAD.b + 31}" text-anchor="middle" class="viz-note${c === rec ? " viz-rec" : ""}">${esc(tags.join(", "))}</text>`;
    if (!r) {
      g += `<text x="${cx}" y="${y(0) - 4}" text-anchor="middle" class="viz-note">${v.state === "running" ? "…" : "–"}</text>`;
      return;
    }
    // stacked segments from the baseline, 2px surface gaps, rounded top end
    let base = 0, segs = "";
    const parts = SERIES.map(s => ({ s, val: r.share[s.key] || 0 })).filter(p => p.val > 0);
    parts.forEach((p, k) => {
      const y0 = y(base), y1 = y(base + p.val);
      const hgt = Math.max(0, y0 - y1 - (k ? GAP : 0));
      if (hgt > 0) {
        const last = k === parts.length - 1, rr = last ? Math.min(4, hgt / 2, bw / 2) : 0;
        segs += last && rr
          ? `<path d="M${cx - bw / 2},${y1 + hgt + (k ? 0 : 0)} V${y1 + rr} Q${cx - bw / 2},${y1} ${cx - bw / 2 + rr},${y1} H${cx + bw / 2 - rr} Q${cx + bw / 2},${y1} ${cx + bw / 2},${y1 + rr} V${y1 + hgt} Z" style="fill:var(${p.s.v})"/>`
          : `<rect x="${cx - bw / 2}" y="${y1}" width="${bw}" height="${hgt}" style="fill:var(${p.s.v})"/>`;
      }
      base += p.val;
    });
    const tip = `Channel ${c}${usable ? "" : " (not usable for OEPL2)"}: busy ${pct(r.busy_share)} of the time\n` +
      SERIES.map(s => `${s.label}: ${pct(r.share[s.key] || 0)}`).join("\n") +
      `\n${r.frames_per_s} foreign frames/s · average ${r.avg_dbm} dBm, peak ${r.max_dbm} dBm` +
      (hs && hs.n > 1 ? `\nOver ${hs.n} measurements since ${new Date(hs.since * 1000).toLocaleTimeString()}: busy up to ${pct(hs.busy)} (9 in 10), worst ${pct(hs.worst)}${hs.unusable ? ". Busy nearly all the time without 802.15.4 frames: not usable here" : ""}` : "");
    g += `<g class="viz-bar${c === rec ? " viz-best" : ""}"><title>${esc(tip)}</title>
      <rect x="${PAD.l + step * i}" y="${PAD.t}" width="${step}" height="${ih}" class="viz-hit"/>${segs}</g>`;
  });
  g += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y(0)}" y2="${y(0)}" class="viz-axis"/>
    <text x="${PAD.l}" y="14" class="viz-note">share of time the channel was busy (≥ -75 dBm)</text>`;
  return `<svg viewBox="0 0 ${W} ${H}" class="viz" role="img" aria-label="Channel occupancy per channel">${g}</svg>`;
}

function tableHTML(v) {
  if (!v.results || !v.results.length) return "";
  return `<table class="table small"><thead><tr><th>ch</th><th>busy</th>${SERIES.map(s => `<th>${esc(s.label.split(" (")[0])}</th>`).join("")}<th>frames/s</th><th>avg</th><th>peak</th></tr></thead><tbody>
    ${v.results.map(r => `<tr${v.choosable.includes(r.channel) ? ' class="bold"' : ""}><td>${r.channel}${r.channel === v.channel ? " (this AP)" : ""}</td><td>${pct(r.busy_share)}</td>
      ${SERIES.map(s => `<td>${pct(r.share[s.key] || 0)}</td>`).join("")}<td>${r.frames_per_s}</td><td>${r.avg_dbm} dBm</td><td>${r.max_dbm} dBm</td></tr>`).join("")}</tbody></table>`;
}

export function openChannels(mac) {
  const ap = S.aps.get(mac);
  let timer = null, last = null;
  const body = fromHTML(`<div class="stack chscan">
    <p class="small muted" style="margin:0">The AP listens on each channel in short turns and counts how often the channel is busy, and which 802.15.4 traffic it hears.
      The kinds of traffic are a guess from the frames' headers; "something else" is what's busy without 802.15.4 frames (Wi-Fi, Bluetooth, a microwave oven).
      With tags, the AP keeps serving them (20 ms turns, a second apart), so measuring takes a few minutes.
      Each measurement is a snapshot, and traffic comes and goes: the advice uses the busier moments of all measurements of the last day.</p>
    <div class="row"><label class="small">Channels <select class="input small" id="csSet"><option value="usable">the 4 usable (15, 20, 25, 26)</option><option value="all">all 16 (11–26)</option></select></label>
      <span class="spacer"></span><span class="small muted" id="csState"></span>
      <button class="btn small" id="csStop" hidden>Stop</button><button class="btn small primary" id="csGo">Measure</button></div>
    <div id="csChart"></div>
    <div class="row small viz-legend">${SERIES.map(s => `<span><i style="background:var(${s.v})"></i>${esc(s.label)}</span>`).join("")}</div>
    <div id="csRec"></div>
    <details><summary class="small">Table</summary><div id="csTable"></div></details></div>`);
  const d = modal({ title: "Channels around " + (ap ? ap.name : mac), body, wide: true, onClose: () => clearTimeout(timer) });

  function render(v) {
    last = v;
    $("#csChart", d).innerHTML = chartSVG(v);
    $("#csTable", d).innerHTML = tableHTML(v);
    const running = v.state === "running";
    $("#csGo", d).hidden = running;
    $("#csStop", d).hidden = !running;
    const n = (v.results || []).length, of = (v.channels || []).length;
    const hn = Math.max(0, ...Object.values(v.history || {}).map(h => h.n));
    $("#csState", d).textContent = running ? `measuring: ${n} of ${of} channels (about ${v.expected_s} s in all)` :
      v.state === "done" ? (v.next_round ? "a new AP: measuring again in a minute, before it settles" :
        `bars: the measurement of ${new Date(v.started * 1000).toLocaleTimeString()}` + (hn > 1 ? ` · advice: ${hn} measurements` : "")) :
      v.state === "failed" ? v.error : v.state === "stopped" ? "stopped" : "";
    const r = v.recommendation;
    $("#csRec", d).innerHTML = !r ? "" : r.channel === v.channel
      ? `<p class="small" style="margin:0"><b>Channel ${v.channel}</b>, this AP's channel, is the best free choice (${esc(r.why)}).</p>`
      : `<div class="row"><p class="small" style="margin:0;flex:1"><b>Channel ${r.channel}</b> looks better for this AP: ${esc(r.why)}.
          ${v.applied ? "The AP was moved there." : ap && ap.clients ? `Moving costs its ${ap.clients} tag(s) a search of a minute or two.` : ""}${v.fixed ? " (Its channel was set by hand.)" : ""}</p>
          ${v.applied ? "" : `<button class="btn small" id="csUse">Use channel ${r.channel}</button>`}</div>`;
    if (running) timer = setTimeout(poll, 1500);
  }
  const poll = () => get(`/api/aps/${mac}/scan`).then(render).catch(e => toast(e.message, "error"));
  d.addEventListener("click", async e => {
    try {
      if (e.target.id === "csGo") {
        const all = $("#csSet", d).value === "all";
        render((await post(`/api/aps/${mac}/scan`, all ? {} : { channels: [15, 20, 25, 26] })).scan);
      } else if (e.target.id === "csStop") {
        clearTimeout(timer);
        render((await api(`/api/aps/${mac}/scan`, { method: "DELETE" })).scan);
      } else if (e.target.id === "csUse" && last) {
        await patch("/api/aps/" + mac, { channel: last.recommendation.channel });
        toast(`${ap ? ap.name : mac}: channel ${last.recommendation.channel}`);
        d.close();
      }
    } catch (err) { toast(err.message, "error"); }
  });
  poll();
}
