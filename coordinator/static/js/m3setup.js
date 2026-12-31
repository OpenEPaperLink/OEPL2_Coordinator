// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// "Set up an M3": the setup wizard for a Solum M3 whose infopage was erased (coordinator m3setup.py, /api/setup).
// One dialog; it polls /api/setup and shows the step the session is at.
import { get, post } from "./api.js";
import { modal } from "./dialogs.js";
import { esc, fromHTML, toast } from "./util.js";

const WAIT = {
  joining: "Pairing with the setup tag…",
  card: "The tag is drawing the test card (a refresh takes up to half a minute)…",
  commit: "The tag is writing the infopage…",
  selftest: "The tag restarts on the written infopage and draws the test card again…",
  identify: "The tag reports its new display settings; then the coordinator sends it a test picture…",
};

// what the tag's test card looks like, from the staged infopage: resolution at 0x0B/0x0D, third colour at 0x0A
export function cardSVG(hex) {
  const b = (i) => parseInt(hex.substr(i * 2, 2), 16);
  const w = b(0x0B) | (b(0x0C) << 8), h = b(0x0D) | (b(0x0E) << 8), red = b(0x0A) !== 0;
  const f = Math.max(10, Math.round(h / 8)), bw = Math.round(w / 6), by = Math.round(h / 2 + f / 2);
  return `<svg viewBox="0 0 ${w} ${h}" style="width:100%;max-width:420px;border:1px solid var(--line);background:#fff" font-family="sans-serif" font-weight="bold" font-size="${f}">
    <rect x="0.5" y="0.5" width="${w - 1}" height="${h - 1}" fill="none" stroke="#000"/>
    <text x="4" y="${f + 2}">1</text><text x="${w - 4}" y="${f + 2}" text-anchor="end">2</text>
    <text x="${w - 4}" y="${h - 8}" text-anchor="end">3</text><text x="4" y="${h - 8}">4</text>
    <text x="${w / 2}" y="${f + 2}" text-anchor="middle">UP</text>
    <text x="${w / 2}" y="${h / 2}" text-anchor="middle">${w}x${h}</text>
    <rect x="${w / 2 - bw - 4}" y="${by}" width="${bw}" height="${f}" fill="#000"/>
    ${red ? `<rect x="${w / 2 + 4}" y="${by}" width="${bw}" height="${f}" fill="#d00"/>` : ""}</svg>`;
}

function stepHTML(v) {
  const s = v.sessions[0];
  if (!s) {
    if (!v.armed) {
      return `<p>For a Solum M3 tag whose infopage was erased (a full chip erase): it has no working screen and can't show a pairing code.
        Flash the universal firmware onto it, put a battery in, then start here. The tag joins in <b>setup mode</b> with a temporary address.</p>
        <p class="small muted">Starting opens the pairing window and waits 10 minutes for one setup tag. ${v.next_accept_in ? `The next setup tag can be accepted in ${v.next_accept_in} s.` : ""}</p>
        <button class="btn primary" data-s="arm">Start</button>`;
    }
    const rows = v.heard.map(h => `<tr><td class="mono">${esc(h.mac)}</td><td>${h.rssi ?? "–"} dBm</td><td class="small muted">${h.ago} s ago</td>
      <td><button class="btn small primary" data-s="pick" data-mac="${esc(h.mac)}">Set up this tag</button></td></tr>`).join("");
    return `<p>Waiting for a tag in setup mode (${Math.ceil(v.remaining / 60)} min left). A tag in setup mode has an address starting with 00005354; the strongest signal is usually the tag next to you.</p>
      ${rows ? `<table class="table"><tbody>${rows}</tbody></table>` : `<p class="muted">none heard yet</p>`}
      <button class="btn" data-s="disarm">Stop</button>`;
  }
  const err = s.error ? `<p style="color:var(--bad)">${esc(s.error)}</p>` : "";
  const abort = `<button class="btn danger" data-s="abort" title="Leave setup mode without writing anything more">Abort setup</button>`;
  if (WAIT[s.phase]) return `<p>${esc(WAIT[s.phase])}</p>${err}${abort}`;
  const m = s.manual || {};
  if (s.phase === "attempt") {
    const c = m.cfg || {};
    return `<p>Try ${m.tries}: the tag draws ${m.pattern ? "the ruler card" : "the test card"} with <b>${esc(m.family)}</b> at ${c.w}×${c.h} (a refresh takes up to half a minute)…</p>
      <p class="small muted">A driver that can't refresh the panel at all is skipped by itself.</p>${err}${abort}`;
  }
  if (s.phase === "describe") {
    const st = s.stock || {}, val = k => st[k] ? `value="${esc(String(st[k]))}"` : "";
    const col = c => `<option ${(st.colours || "BWR") === c ? "selected" : ""}>${c}</option>`;
    return `<div data-keep><p>This tag's type isn't known (type digits <span class="mono">${esc((s.label || {}).type_digits || "?")}</span>).
      Tell what you know; the wizard then tries the display drivers this firmware has, and you say what you see.</p>
      ${s.stock ? `<p class="small muted">The tag's own infopage says ${st.width}×${st.height}, ${esc(st.colours || "?")}, type byte ${Number(st.stype).toString(16).toUpperCase()}: filled in below.
        It stays as it is; the wizard adds its display block${st.label_used ? " (the tag has label info already)" : " and the label info"}.</p>` : ""}
      ${s.probe ? `<p class="small muted">The display's BUSY line: ${s.probe === "none" ? "<b>nothing answers</b> (check the display's flex cable)" :
        s.probe === "ssd" ? "an SSD16xx-style controller: those drivers come first" : "a UC-style controller: those drivers come first"}.</p>` : ""}
      <div class="stack">
      <label class="field">Colours <select class="input" name="colours">${["BWR", "BW", "BWY", "BWRY"].map(col).join("")}</select></label>
      <div class="row"><label class="field">Resolution, if known <input class="input" name="width" placeholder="width" ${val("width")} style="width:6em"></label>
        <label class="field">&nbsp;<input class="input" name="height" placeholder="height" ${val("height")} style="width:6em"></label>
        <span class="muted">or</span>
        <label class="field">Visible area in mm <input class="input" name="mm_w" placeholder="width" style="width:6em"></label>
        <label class="field">&nbsp;<input class="input" name="mm_h" placeholder="height" style="width:6em"></label></div>
      <div class="row"><label class="row"><input type="checkbox" name="buttons" ${st.buttons ? "checked" : ""}> has buttons</label>
        <button class="btn small" data-s="buttons" title="The tag watches its button pins for 10 s: press each button once">Find the buttons</button>
        <span class="small muted" id="setupPins"></span></div>
      <div class="row"><label class="row"><input type="checkbox" name="led"> has an LED</label>
        <button class="btn small" data-s="blink" title="Three white flashes on the LED's pins">Flash the LED</button>
        <span class="small muted" id="setupBlink"></span></div>
      <label class="field">Model on the label (optional) <input class="input code" name="model" placeholder="EL068H3WRA" style="width:12em"></label>
      <label class="field">Type name (optional, 16 characters; sent openly while pairing) <input class="input" name="type_name" placeholder="M3 Lite 6.8" style="width:16em"></label>
      </div><p><button class="btn primary" data-s="describe">Start trying</button></p></div>${err}${abort}`;
  }
  if (s.phase === "feedback") {
    const opt = (k, t, d) => `<button class="btn" data-s="seen" data-v="${k}" style="display:block;margin:6px 0;text-align:left"><b>${t}</b><br><span class="small muted">${d}</span></button>`;
    return `<p>What does the tag show now? (try ${m.tries}, ${esc(m.family)} at ${(m.cfg || {}).w}×${(m.cfg || {}).h})</p>
      ${opt("nothing", "Nothing changed", "the old picture, or blank: this driver can't talk to the panel")}
      ${opt("garbage", "Noise or garbage", "dots or blocks everywhere: the right kind of controller, another variant")}
      ${opt("stripes", "Stripes, slanted or repeated parts", "the card's pieces shifted line by line or repeated: the size is off")}
      ${opt("half", "Only half of the screen", "one half drawn, the other blank or old: two controllers")}
      ${opt("card", "The test card", "in any shape: cut off, shifted, mirrored or upside down is fine, that comes next")}
      ${err}${abort}`;
  }
  if (s.phase === "measure") {
    const f = (n, l, w = "5em") => `<label class="field">${l}<input class="input" name="${n}" style="width:${w}"></label>`;
    return `<div data-keep><p>The tag shows rulers: a tick every 10 pixels (longer every 50), numbered every 100, along the top and down the left.</p>
      <div class="row">${f("right", "Top ruler: last number")} ${f("right_ticks", "short ticks after it")} ${f("left", "first number (0: the edge shows)")}</div>
      <div class="row">${f("bottom", "Left ruler: last number")} ${f("bottom_ticks", "short ticks after it")} ${f("top", "first number")}</div>
      <div class="row"><label class="field">The rulers start in the <select class="input" name="corner1"><option value="tl">top left</option><option value="tr">top right</option><option value="bl">bottom left</option><option value="br">bottom right</option></select></label>
        <label class="row"><input type="checkbox" name="mirrored"> the numbers are mirrored</label></div>
      <p><button class="btn primary" data-s="measure">Next</button></p></div>${err}${abort}`;
  }
  if (s.phase === "confirm_manual") {
    return `<p>Does the tag show the test card right? The border all the way round, 1 top left, 2 top right, UP at the top.</p>${cardSVG(s.infopage)}
      <p><button class="btn primary" data-s="confirm" data-v="1">Yes</button> <button class="btn" data-s="confirm" data-v="">No: measure again</button></p>${err}${abort}`;
  }
  if (s.phase === "image") {
    const c = (k, t) => `<button class="btn" data-s="corner" data-v="${k}">${t}</button>`;
    return `<p>Now a picture from the coordinator (it draws pictures its own way). When it is on the screen: where is its coloured block?</p>
      <p>${c("tl", "Top left")} ${c("tr", "Top right")} ${c("bl", "Bottom left")} ${c("br", "Bottom right")}</p>${err}${abort}`;
  }
  if (s.phase === "label") {
    return `<p>Type the address printed on the tag's label (12 characters, the barcode text; OEPL shows it with 0000 in front).</p>
      <input class="input code" id="setupLabel" placeholder="04030201B197" autocomplete="off" spellcheck="false" style="width:16em">
      <button class="btn primary" data-s="label">Next</button>
      <p><label class="row small"><input type="checkbox" id="setupManual"> My tag's type isn't listed: set it up by hand</label></p>${err}<p>${abort}</p>`;
  }
  if (s.phase === "template" || (s.phase === "confirm_card" && s.retry)) {
    const t = s.templates || [];
    return `<p>The label says <b>${esc((t[0] || {}).type || "?")}</b> (<span class="mono">${esc(s.label.mac)}</span>). Pick the variant; the tag then draws a test card with it.</p>
      ${t.map((x, i) => `<label class="row"><input type="radio" name="tpl" value="${x.index}" ${i === 0 ? "checked" : ""}> ${esc(x.name)}</label>`).join("")}
      <p><button class="btn primary" data-s="stage">Draw the test card</button></p>${err}${abort}`;
  }
  if (s.phase === "confirm_card") {
    return `<p>Does the tag show this? The border all the way round, <b>1</b> top left, <b>2</b> top right, 3 and 4 below, UP at the top, the bars in their colours.</p>
      ${cardSVG(s.infopage)}
      <p><button class="btn primary" data-s="commit">Yes: write it to the tag</button> <button class="btn" data-s="retry">No: try another variant</button></p>
      <p class="small muted">Only erased parts of the infopage are written; a tag whose infopage holds something else refuses.</p>${err}${abort}`;
  }
  if (s.phase === "confirm_selftest") {
    return `<p>The tag restarted on the infopage it now has, and drew the test card again. Does it show the same card?</p>${cardSVG(s.infopage)}
      <p><button class="btn primary" data-s="finish">Yes: finish</button></p>${share(s)}${abort}`;
  }
  if (s.phase === "leaving" || s.phase === "aborting") return `<p>The tag is leaving setup mode…</p>`;
  return `<p>${esc(s.phase)}</p>${err}${abort}`;
}

// a type nobody knew: what was found, as a GitHub issue the user fills in and sends (nothing is sent from here)
const share = s => s && s.share_url ? `<p class="small">This type is new: <a href="${esc(s.share_url)}" target="_blank"
  rel="noopener">share what was found</a> (opens a prefilled GitHub issue, without the tag's MAC; add a photo of the test
  card and the label), so a later firmware knows it by itself.</p>` : "";

export function openSetup() {
  let v = null, timer = null, retry = false, ended = null;
  const body = fromHTML(`<div style="min-height:180px"></div>`);
  const render = () => {
    if (ended) {
      body.innerHTML = ended;
      return;
    }
    if (!v) return;
    if (v.sessions[0]) v.sessions[0].retry = retry && v.sessions[0].phase === "confirm_card";
    const label = body.querySelector("#setupLabel"), ph = v.sessions[0] && v.sessions[0].phase;
    if (label && ph === "label") return;  // don't wipe what is being typed
    if (body.querySelector("[data-keep]") && body.dataset.phase === ph) {  // the form stays: only the test results
      const s = v.sessions[0], pins = body.querySelector("#setupPins"), bl = body.querySelector("#setupBlink");
      if (pins) pins.textContent = s.watching ? "press each button now…" : s.pins_seen ? (s.pins_seen.length ?
        "seen: P0." + s.pins_seen.join(", P0.") : "no button seen") : "";
      if (s.pins_seen && s.pins_seen.length && !s.watching) body.querySelector('[name="buttons"]').checked = true;
      if (bl) bl.textContent = s.blinked ? "did it flash? tick the box if it did" : "";
      return;
    }
    body.dataset.phase = ph || "";
    body.innerHTML = stepHTML(v);
  };
  const poll = async () => {
    try {
      const prev = v && v.sessions[0];
      v = await get("/api/setup");
      if (prev && !v.sessions[0] && prev.phase === "leaving") {
        ended = `<p><b>Done.</b> The tag restarts as <span class="mono">${esc(prev.label.mac)}</span>, unpaired, with a pairing code on its screen:
          it appears under Tags as a new tag; enter its code as for any other.</p>${share(prev)}`;
      }
      render();
    } catch (e) { toast(e.message, "error"); }
  };
  const act = async (fn) => {
    try { await fn(); retry = false; } catch (e) { toast(e.message, "error"); }
    poll();
  };
  body.addEventListener("click", e => {
    const b = e.target.closest("[data-s]");
    if (!b) return;
    const s = v && v.sessions[0], mac = s && s.mac;
    switch (b.dataset.s) {
      case "arm": act(() => post("/api/setup/arm", { on: true })); break;
      case "disarm": act(() => post("/api/setup/arm", { on: false })); break;
      case "pick": act(() => post("/api/setup/pick", { mac: b.dataset.mac })); break;
      case "label": act(() => post(`/api/setup/${mac}/label`, { label: body.querySelector("#setupLabel").value,
        manual: body.querySelector("#setupManual").checked })); break;
      case "describe": case "measure": {
        const d = {};
        for (const el of body.querySelectorAll("[data-keep] [name]")) d[el.name] = el.type === "checkbox" ? el.checked : el.value;
        act(() => post(`/api/setup/${mac}/${b.dataset.s}`, d));
        body.dataset.phase = "";
        break;
      }
      case "seen": act(() => post(`/api/setup/${mac}/feedback`, { seen: b.dataset.v })); break;
      case "buttons": act(() => post(`/api/setup/${mac}/buttons`, { seconds: 10 })); break;
      case "blink": act(() => post(`/api/setup/${mac}/blink`)); break;
      case "confirm": act(() => post(`/api/setup/${mac}/confirm`, { good: !!b.dataset.v })); break;
      case "corner": act(() => post(`/api/setup/${mac}/image`, { corner: b.dataset.v })); break;
      case "stage": act(() => post(`/api/setup/${mac}/stage`, { template: +body.querySelector("input[name=tpl]:checked").value })); break;
      case "retry": retry = true; render(); break;
      case "commit": act(() => post(`/api/setup/${mac}/commit`)); break;
      case "finish": act(() => post(`/api/setup/${mac}/finish`)); break;
      case "abort": act(() => post(`/api/setup/${mac}/abort`)); break;
    }
  });
  body.addEventListener("keydown", e => { if (e.key === "Enter" && e.target.id === "setupLabel") body.querySelector("[data-s=label]").click(); });
  modal({ title: "Set up an M3 tag", body, wide: true, onClose: () => clearInterval(timer) });
  poll();
  timer = setInterval(poll, 2000);
}
