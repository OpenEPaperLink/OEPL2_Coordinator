// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// The LED pattern editor (tags with identify TLV 11; led.py). A strip of up to maxFlashes flashes: drag a colour from
// the bar onto it (or click one), drag to reorder, × to remove. The selected flash gets its colour levels (0..15),
// its length (1..maxOn ms) and the pause after it (0..31.75 s, rounded as the tag stores it). Presets as a start,
// a live preview (flashes stretched so the eye sees them), how long it runs, and a battery hint without current
// figures (those differ per tag).
import { post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, esc, fromHTML, tagName, toast } from "./util.js";

const SWATCHES = [
  ["Red", 15, 0, 0], ["Orange", 15, 6, 0], ["Yellow", 15, 12, 0], ["Green", 0, 15, 0], ["Cyan", 0, 15, 15],
  ["Blue", 0, 0, 15], ["Purple", 8, 0, 15], ["Magenta", 15, 0, 15], ["White", 15, 15, 15], ["Pause", 0, 0, 0],
];
const f = (r, g, b, on, pause) => ({ r, g, b, on_ms: on, pause_ms: pause });
const PRESETS = [
  ["Find me", "white, twice a second", [f(15, 15, 15, 10, 500)]],
  ["Heartbeat", "a red double beat every 2 s", [f(15, 0, 0, 5, 150), f(15, 0, 0, 5, 2000)]],
  ["Status OK", "green every 10 s", [f(0, 15, 0, 5, 10000)]],
  ["Attention", "red and blue", [f(15, 0, 0, 5, 200), f(0, 0, 15, 5, 1000)]],
  ["Rainbow", "six colours in a row", [f(15, 0, 0, 5, 150), f(15, 12, 0, 5, 150), f(0, 15, 0, 5, 150),
    f(0, 15, 15, 5, 150), f(0, 0, 15, 5, 150), f(15, 0, 15, 5, 1500)]],
  ["Beacon", "blue every 30 s", [f(0, 0, 15, 5, 30000)]],
];
const DURATIONS = [[60, "1 minute"], [300, "5 minutes"], [3600, "1 hour"], [86400, "1 day"], [null, "until stopped"]];
const PREVIEW_MIN_MS = 80;

// the pause as the tag stores it: 10 ms steps up to 1.27 s, then 250 ms steps up to 31.75 s
const roundPause = ms => (ms <= 1270 ? Math.round(ms / 10) * 10 : Math.min(127, Math.round(ms / 250)) * 250);
// slider 0..100 <-> pause, logarithmic from 10 ms to 31.75 s
const pauseFromSlider = x => (x <= 0 ? 0 : roundPause(10 * Math.pow(3175, (x - 1) / 99)));
const sliderFromPause = ms => (ms <= 0 ? 0 : 1 + 99 * Math.log(Math.max(ms, 10) / 10) / Math.log(3175));
const css = fl => `rgb(${fl.r * 17},${fl.g * 17},${fl.b * 17})`;
const dark = fl => !fl.r && !fl.g && !fl.b;
const CR2450_MAH = 620, HOURS_PER_YEAR = 8766;
// the tag's energy model (identify TLV 11 bytes 3..7): the charge of one flash or dark pause, in uC (mA x ms = uC)
const flashUC = (e, fl) => e.wake_nC / 1000 + (dark(fl) || !fl.on_ms ? 0 :
  fl.on_ms * (e.lit_uA + (e.red_uA * fl.r * fl.r + e.green_uA * fl.g * fl.g + e.blue_uA * fl.b * fl.b) / 225) / 1000);
const fmtMah = m => (m < 0.1 ? fmtUah(m * 1000) : (m < 1 ? m.toFixed(2) : m < 10 ? m.toFixed(1) : Math.round(m).toString()) + " mAh");
const fmtUah = u => (u < 1 ? u.toFixed(2) : u < 10 ? u.toFixed(1) : Math.round(u).toString()) + " µAh";
function fmtSpan(hours) {
  if (hours < 48) return Math.max(1, Math.round(hours)) + " hours";
  if (hours < 24 * 60) return Math.round(hours / 24) + " days";
  if (hours < 24 * 365 * 2) return Math.round(hours / 730) + " months";
  return (hours / HOURS_PER_YEAR).toFixed(1) + " years";
}
const fmtMs = ms => (ms < 1000 ? ms + " ms" : parseFloat((ms / 1000).toFixed(2)) + " s");

export function openLed(mac) {
  const t = S.tags.get(mac);
  if (!t || !t.led) return;
  const info = t.led.info, has = ch => info.colours.includes(ch);
  const usable = sw => dark({ r: sw[1], g: sw[2], b: sw[3] }) ||
    ((!sw[1] || has("red")) && (!sw[2] || has("green")) && (!sw[3] || has("blue")));
  const fits = fl => (!fl.r || has("red")) && (!fl.g || has("green")) && (!fl.b || has("blue"));
  const p = t.led.pattern;
  let flashes = (p && p.flashes && p.flashes.length ? p.flashes : PRESETS[0][2]).map(x => ({ ...x }));
  let sel = 0, dragFrom = null, timer = null;

  const body = fromHTML(`<div class="led">
    <div class="small muted">Presets</div>
    <div class="row" id="lPresets">${PRESETS.map((pr, i) => `<button class="chip" data-preset="${i}" title="${esc(pr[1])}" ${pr[2].every(fits) ? "" : "disabled"}>${esc(pr[0])}</button>`).join("")}</div>
    <div class="small muted">Drag a colour onto the strip, or click it to add it</div>
    <div class="led-palette" id="lPalette">${SWATCHES.filter(usable).map((sw, i) => `<button class="led-swatch ${dark({ r: sw[1], g: sw[2], b: sw[3] }) ? "pause" : ""}" draggable="true" data-sw="${SWATCHES.indexOf(sw)}" title="${esc(sw[0])}" style="--c:rgb(${sw[1] * 17},${sw[2] * 17},${sw[3] * 17})"><i></i><span>${esc(sw[0])}</span></button>`).join("")}</div>
    <div class="led-strip" id="lStrip"></div>
    <div id="lEdit"></div>
    <div class="led-bottom">
      <div class="led-preview" title="A preview: flashes are stretched to ${PREVIEW_MIN_MS} ms so you can see them"><i id="lDot"></i><span class="small muted">preview, flashes stretched to ${PREVIEW_MIN_MS} ms</span></div>
      <label class="field">Run for<select class="input" id="lDur">${DURATIONS.map(([v, l]) => `<option value="${v === null ? "" : v}" ${v === 300 ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label class="check small"><input type="checkbox" id="lPress" checked> stop when a button is pressed or a phone is held to the tag</label>
    </div>
    <div class="small" id="lHint"></div>
  </div>`);

  const d = modal({
    title: "LED pattern for " + tagName(t), body, wide: true, onClose: () => clearTimeout(timer),
    buttons: [
      { text: "LED off", cls: "danger", onClick: (dd, btn) => send(dd, btn, []) },
      { text: "Cancel" },
      { text: "Send to tag", cls: "primary", onClick: (dd, btn) => send(dd, btn, flashes) },
    ],
  });

  function renderStrip() {
    const strip = $("#lStrip", d);
    strip.innerHTML = flashes.map((fl, i) => `<div class="led-flash ${i === sel ? "on" : ""} ${dark(fl) ? "pause" : ""}" draggable="true" data-i="${i}" title="${dark(fl) ? "a pause" : "flash " + (i + 1)}">
        <i style="--c:${css(fl)}"></i><b>${dark(fl) ? "pause" : fl.on_ms + " ms"}</b><span>then ${fmtMs(fl.pause_ms)}</span>
        <button class="x" data-del="${i}" aria-label="Remove">×</button></div>`).join("") +
      (flashes.length < info.max_flashes ? `<div class="led-drop small muted">${flashes.length ? "+" : "drop a colour here"}</div>` : "") +
      `<div class="small muted led-count">${flashes.length}/${info.max_flashes}</div>`;
    renderEdit();
    renderHint();
  }

  function renderEdit() {
    const fl = flashes[sel];
    if (!fl) { $("#lEdit", d).innerHTML = ""; return; }
    const ch = [["r", "red"], ["g", "green"], ["b", "blue"]].filter(c => has(c[1]));
    $("#lEdit", d).innerHTML = `<div class="led-edit">
      <div class="small"><b>${dark(fl) ? "Pause" : "Flash " + (sel + 1)}</b></div>
      ${ch.map(([k, name]) => `<label class="rng"><span>${name}</span><input type="range" min="0" max="15" data-lv="${k}" value="${fl[k]}"><output>${fl[k]}</output></label>`).join("")}
      ${dark(fl) ? "" : `<label class="rng"><span>Length</span><input type="range" min="1" max="${info.max_on}" id="lOn" value="${fl.on_ms}"><output>${fl.on_ms} ms</output></label>`}
      <label class="rng"><span>Pause after</span><input type="range" min="0" max="100" step="0.5" id="lPause" value="${sliderFromPause(fl.pause_ms)}"><output>${fmtMs(fl.pause_ms)}</output></label>
    </div>`;
  }

  function renderHint() {
    const cycle = flashes.reduce((s, x) => s + x.on_ms + x.pause_ms, 0);
    const on = flashes.reduce((s, x) => s + x.on_ms, 0);
    const lit = flashes.filter(x => !dark(x)).length;
    const hint = $("#lHint", d);
    if (!lit || !cycle) { hint.innerHTML = `<span class="muted">Add at least one colour.</span>`; return; }
    const perHour = on * 3600000 / cycle, wakes = lit * 3600000 / cycle;
    const forever = $("#lDur", d).value === "";
    const e = info.energy;
    if (e) {  // the tag's own measured model: an estimate in mAh
      const ua = flashes.reduce((s, x) => s + flashUC(e, x), 0) / (cycle / 1000);
      const mahYear = ua * HOURS_PER_YEAR / 1000, pct = 100 * mahYear / CR2450_MAH;
      const base = t.power && t.power.baseline;
      const dur = forever ? null : +$("#lDur", d).value;
      let txt = `While it runs, this pattern adds about <b>${fmtMah(mahYear)} per year</b>`;
      if (pct < 100) txt += `: <b>${pct < 1 ? pct.toFixed(1) : Math.round(pct)} %</b> of a CR2450 battery (${CR2450_MAH} mAh).`;
      else txt += `. <span style="color:var(--poor)">Running all the time, it would empty a CR2450 in about <b>${fmtSpan(CR2450_MAH * 1000 / (ua + (base ? base.avg_uA : 0)))}</b>${base ? ", with the tag's own use" : ""}.</span>`;
      if (dur) txt += ` This run (${DURATIONS.find(x => x[0] === dur)[1]}) costs about <b>${fmtMah(ua * dur / 3600 / 1000)}</b>.`;
      if (base) txt += ` The tag itself uses about ${fmtMah(base.mah_per_year)} per year at its check-in interval.`;
      hint.innerHTML = txt + ` <span class="muted">An estimate: measured at 3.0 V on one tag of this kind.</span>`;
      return;
    }
    const heavy = perHour > 2000;  // the LED's own current counts; a wake for a flash is short (~0.06 ms on the M3)
    hint.innerHTML = `Battery: the LED is on about <b>${perHour < 1000 ? Math.round(perHour) + " ms" : (perHour / 1000).toFixed(1) + " s"}</b> per hour,
      and the tag wakes about <b>${Math.round(wakes)}</b> times per hour for it.
      ${heavy && forever ? `<span style="color:var(--poor)">Running this until stopped will shorten the battery's life noticeably: choose a time limit, or longer pauses.</span>` : ""}`;
  }

  function preview(i = 0) {
    clearTimeout(timer);
    const dot = $("#lDot", d);
    if (!dot || !flashes.length) { if (dot) dot.style.background = ""; return; }
    const fl = flashes[i % flashes.length];
    if (dark(fl)) {
      dot.style.background = "";
      timer = setTimeout(() => preview(i + 1), Math.max(fl.pause_ms, 50));
      return;
    }
    dot.style.background = css(fl);
    dot.style.boxShadow = `0 0 12px ${css(fl)}`;
    timer = setTimeout(() => {
      dot.style.background = "";
      dot.style.boxShadow = "";
      timer = setTimeout(() => preview(i + 1), Math.max(fl.pause_ms, 50));
    }, Math.max(fl.on_ms, PREVIEW_MIN_MS));
  }

  const changed = () => { renderStrip(); preview(); };
  const add = (sw, at = flashes.length) => {
    if (flashes.length >= info.max_flashes) { toast("This tag takes at most " + info.max_flashes + " flashes.", "error"); return; }
    const isPause = !sw[1] && !sw[2] && !sw[3];
    flashes.splice(at, 0, { r: sw[1], g: sw[2], b: sw[3], on_ms: isPause ? 0 : Math.min(5, info.max_on), pause_ms: isPause ? 5000 : 500 });
    sel = at;
    changed();
  };

  d.addEventListener("click", e => {
    const pr = e.target.closest("[data-preset]");
    if (pr && !pr.disabled) {
      flashes = PRESETS[+pr.dataset.preset][2].slice(0, info.max_flashes).map(x => ({ ...x, on_ms: Math.min(x.on_ms, info.max_on) }));
      sel = 0;
      changed();
      return;
    }
    const sw = e.target.closest("[data-sw]");
    if (sw) { add(SWATCHES[+sw.dataset.sw]); return; }
    const del = e.target.closest("[data-del]");
    if (del) {
      flashes.splice(+del.dataset.del, 1);
      sel = Math.min(sel, flashes.length - 1);
      changed();
      return;
    }
    const fl = e.target.closest(".led-flash");
    if (fl) { sel = +fl.dataset.i; renderStrip(); }
  });
  d.addEventListener("input", e => {
    const fl = flashes[sel];
    if (!fl) return;
    if (e.target.dataset.lv) fl[e.target.dataset.lv] = +e.target.value;
    else if (e.target.id === "lOn") fl.on_ms = +e.target.value;
    else if (e.target.id === "lPause") fl.pause_ms = pauseFromSlider(+e.target.value);
    else return;
    const out = e.target.nextElementSibling;
    if (out) out.textContent = e.target.id === "lPause" ? fmtMs(fl.pause_ms) : e.target.id === "lOn" ? fl.on_ms + " ms" : e.target.value;
    const keep = e.target.id;
    renderStrip();
    if (keep) { const again = $("#" + keep, d); if (again) again.focus(); }
    preview();
  });
  d.addEventListener("change", e => { if (e.target.id === "lDur") renderHint(); });

  // drag and drop: from the colour bar (copy), and within the strip (move)
  d.addEventListener("dragstart", e => {
    const sw = e.target.closest("[data-sw]"), fl = e.target.closest(".led-flash");
    if (sw) { e.dataTransfer.setData("text/plain", "sw:" + sw.dataset.sw); e.dataTransfer.effectAllowed = "copy"; }
    else if (fl) { dragFrom = +fl.dataset.i; e.dataTransfer.setData("text/plain", "fl:" + fl.dataset.i); e.dataTransfer.effectAllowed = "move"; }
  });
  const strip = $("#lStrip", d);
  strip.addEventListener("dragover", e => { e.preventDefault(); strip.classList.add("drag"); });
  strip.addEventListener("dragleave", () => strip.classList.remove("drag"));
  strip.addEventListener("drop", e => {
    e.preventDefault();
    strip.classList.remove("drag");
    const v = e.dataTransfer.getData("text/plain");
    const target = e.target.closest(".led-flash");
    const at = target ? +target.dataset.i : flashes.length;
    if (v.startsWith("sw:")) add(SWATCHES[+v.slice(3)], at);
    else if (v.startsWith("fl:") && dragFrom !== null) {
      const [moved] = flashes.splice(dragFrom, 1);
      flashes.splice(Math.min(at, flashes.length), 0, moved);
      sel = flashes.indexOf(moved);
      dragFrom = null;
      changed();
    }
  });
  // dragged off the strip: remove it
  d.addEventListener("dragend", e => {
    if (dragFrom !== null && e.dataTransfer.dropEffect === "none" && !strip.contains(document.elementFromPoint(e.clientX, e.clientY))) {
      flashes.splice(dragFrom, 1);
      sel = Math.min(sel, flashes.length - 1);
      changed();
    }
    dragFrom = null;
  });

  async function send(dd, btn, list) {
    const dur = $("#lDur", d).value;
    btn.disabled = true;
    try {
      const r = await post(`/api/tags/${mac}/led`, { flashes: list, seconds: dur === "" ? null : +dur, until_press: $("#lPress", d).checked });
      toast(r.item.label + ": queued for " + tagName(t) + ".");
      dd.close();
    } catch (err) { toast(err.message, "error"); btn.disabled = false; }
  }

  changed();
}

export function ledText(t) {
  const l = t.led;
  if (!l) return "";
  const st = l.state ? l.state.text : "no state reported yet";
  const p = l.pattern;
  if (!p || !p.flashes.length) return esc(st);
  const until = p.pending ? "on its way to the tag" : p.seconds === null ? "until stopped"
    : p.until ? "until " + new Date(p.until * 1000).toLocaleTimeString() : "";
  return `${esc(st)} · last pattern: ${p.flashes.map(fl => `<i class="led-mini" style="--c:${css(fl)}"></i>`).join("")} ${esc(until)}${p.until_press ? ", or a press" : ""}`;
}
