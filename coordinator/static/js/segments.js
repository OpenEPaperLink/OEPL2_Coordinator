// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Segmented tags (identify TLV 17, command 19): a picture of the display, and the dialog that sets what it shows.
// The coordinator renders the text (segments.py); this file only draws digit patterns and icon bits.
import { post } from "./api.js";
import { modal } from "./dialogs.js";
import { $, esc, fromHTML, tagName, toast } from "./util.js";

const INK = "#1d1f22", PAPER = "#d9dcd6";
const HEIGHT = { large: 56, small: 30, smallest: 22 };
const SYMBOL = { pound: "£", pence: "p", diamond: "◆", arrow: "▶", star: "★", circle: "●", square: "■" };
const GLYPH_FONT = "Arial, Helvetica, sans-serif";

// one 7-segment digit in a box w × h at (x, y), segments a..g = bits 0..6, strokes t thick, LCD style: chamfered
// outer corners, the segments meeting at 45° joints, a pointed middle segment, hairline gaps (each segment is
// outlined in the background colour). col(set) gives a segment's fill and stroke
function digit7(x, y, w, h, t, bits, col, exists = 0x7F) {
  const x0 = x, x1 = x + w, y0 = y, y1 = y + h, ym = y + h / 2, k = t * 0.7, hk = k / 2, ht = t / 2;
  const segs = [
    [[x0 + k, y0], [x1 - k, y0], [x1 - hk, y0 + hk], [x1 - t, y0 + t], [x0 + t, y0 + t], [x0 + hk, y0 + hk]],  // a
    [[x1 - hk, y0 + hk], [x1, y0 + k], [x1, ym], [x1 - ht, ym], [x1 - t, ym - ht], [x1 - t, y0 + t]],  // b
    [[x1 - ht, ym], [x1, ym], [x1, y1 - k], [x1 - hk, y1 - hk], [x1 - t, y1 - t], [x1 - t, ym + ht]],  // c
    [[x0 + t, y1 - t], [x1 - t, y1 - t], [x1 - hk, y1 - hk], [x1 - k, y1], [x0 + k, y1], [x0 + hk, y1 - hk]],  // d
    [[x0, ym], [x0 + ht, ym], [x0 + t, ym + ht], [x0 + t, y1 - t], [x0 + hk, y1 - hk], [x0, y1 - k]],  // e
    [[x0, y0 + k], [x0 + hk, y0 + hk], [x0 + t, y0 + t], [x0 + t, ym - ht], [x0 + ht, ym], [x0, ym]],  // f
    [[x0 + ht, ym], [x0 + t, ym - ht], [x1 - t, ym - ht], [x1 - ht, ym], [x1 - t, ym + ht], [x0 + t, ym + ht]],  // g
  ];
  return segs.map((pts, i) => !(exists >> i & 1) ? "" :
    `<polygon points="${pts.map(q => q.map(n => n.toFixed(1)).join(",")).join(" ")}" ${col(bits >> i & 1, t)}/>`).join("");
}

// The Solum SLT-EM007 (UK) as it looks: measured from the tag (display 1085 × 920). Digit boxes by row, then icons
const UK = {
  w: 1085, h: 920,
  rows: {
    large: { t: 46, boxes: [[225, 45, 145, 380], [410, 45, 145, 380], [630, 45, 145, 380], [815, 45, 145, 380]] },
    small: { t: 18, boxes: [[645, 550, 60, 145], [725, 550, 60, 145], [835, 550, 60, 145], [920, 550, 60, 145]] },
    smallest: { t: 18, boxes: [[105, 742, 62, 138], [190, 742, 62, 138]] },
  },
  icons: {
    lpound: ["text", 40, 432, 205, "£"], lpence: ["text", 972, 420, 132, "p"],
    spound: ["text", 498, 695, 112, "£"], spence: ["text", 998, 690, 84, "p"],
    lone: ["one", 155, 45, 43, 380], sone: ["one", 582, 550, 20, 145],
    ldot: ["dot", 595, 403, 22], sdot: ["dot", 808, 683, 10],
    diamond: ["poly", [[375, 758], [417, 800], [375, 842], [333, 800]]],
    arrow: ["poly", [[485, 760], [562, 800], [485, 840]]],
    star: ["star", 648, 806, 42],
    circle: ["dot", 805, 813, 38],
    square: ["square", 938, 813, 76, 30],
  },
};
const UK_ICONS = "bg,lpound,lone,ldot,lpence,spound,sone,sdot,spence,diamond,arrow,star,circle,square";

function ukSvg(layout, digits, mask, width) {
  const on = n => { const i = layout.icons.indexOf(n); return i >= 0 && (mask >> i & 1); };
  const bg = on("bg"), back = bg ? INK : PAPER;
  // a set segment is black, a clear one white, whatever the background; the ones that match it show as a faint ghost
  const fill = set => set ? (bg ? "#2d3034" : INK) : (bg ? PAPER : "#cbcfc8");
  // seg: the stroke width of a digit's segments, for the hairline between them
  const col = (set, seg) => `fill="${fill(set)}"` + (seg ? ` stroke="${back}" stroke-width="${Math.max(2, seg * 0.09).toFixed(1)}" stroke-linejoin="round"` : "");
  let out = "";
  for (const g of layout.groups) {
    const row = UK.rows[g.kind];
    if (!row) continue;
    row.boxes.slice(0, g.count).forEach(([x, y, w, h], i) => { out += digit7(x, y, w, h, row.t, digits[g.first + i] || 0, col); });
  }
  for (const [name, d] of Object.entries(UK.icons)) {
    const c = col(on(name)), title = `<title>${esc(name)}</title>`;
    if (d[0] === "text") out += `<text x="${d[1]}" y="${d[2]}" font-size="${d[3]}" font-weight="700" font-family="${GLYPH_FONT}" ${c}>${title}${d[4]}</text>`;
    else if (d[0] === "dot") out += `<circle cx="${d[1]}" cy="${d[2]}" r="${d[3]}" ${c}>${title}</circle>`;
    else if (d[0] === "poly") out += `<polygon points="${d[1].map(q => q.join(",")).join(" ")}" ${c}>${title}</polygon>`;
    else if (d[0] === "one") {  // the row's "1": one electrode, drawn as segments b and c of a digit as narrow as a stroke
      const [, x, y, w, h] = d;
      out += `<g>${title}${digit7(x, y, w, h, w, on(name) ? 0x06 : 0, col, 0x06)}</g>`;
    } else if (d[0] === "star") {
      const [, cx, cy, r] = d, pts = [];
      for (let i = 0; i < 10; i++) { const a = -Math.PI / 2 + i * Math.PI / 5, rr = i % 2 ? r * 0.42 : r; pts.push(`${(cx + rr * Math.cos(a)).toFixed(1)},${(cy + rr * Math.sin(a)).toFixed(1)}`); }
      out += `<polygon points="${pts.join(" ")}" ${c}>${title}</polygon>`;
    } else if (d[0] === "square") {  // a square with a square hole
      const [, cx, cy, s, hole] = d, o = s / 2, i = hole / 2;
      out += `<path fill-rule="evenodd" d="M${cx - o} ${cy - o}h${s}v${s}h${-s}Z M${cx - i} ${cy - i}v${hole}h${hole}v${-hole}Z" ${c}>${title}</path>`;
    }
  }
  const hgt = width * UK.h / UK.w;
  return `<svg class="segsvg" viewBox="0 0 ${UK.w} ${UK.h}" width="${width}" height="${hgt.toFixed(0)}" role="img" aria-label="segment display"><rect width="${UK.w}" height="${UK.h}" rx="18" fill="${back}" stroke="#999" stroke-width="3"/>${out}</svg>`;
}

// one digit of the generic drawing (displays this file has no picture of): the same LCD shape, h tall
function digitSvg(x, y, h, bits, ink, paper, exists = 0x7F) {
  const col = (set, seg) => `fill="${set ? ink : paper}" stroke="${paper}" stroke-width="${Math.max(0.6, seg * 0.09).toFixed(2)}"`;
  return digit7(x, y, h * 0.55, h, h * 0.13, bits, col, exists);
}

// the whole display. A segment is black when its bit is set and white when not, whatever the background (icon "bg")
// is: on a black background the unset ones show. The UK segmented tag is drawn as it looks; other layouts as rows
export function segSvg(layout, digits, mask, width = 260) {
  if (!layout) return "";
  if (layout.digits === 10 && layout.icons.join(",") === UK_ICONS) return ukSvg(layout, digits, mask, width);
  const icon = n => layout.icons.indexOf(n);
  const on = n => icon(n) >= 0 && (mask >> icon(n) & 1);
  const bg = on("bg");
  const ink = INK, paper = PAPER, back = bg ? ink : paper;
  const used = new Set(["bg"]);
  let y = 10, out = "";
  for (const g of layout.groups) {
    const h = HEIGHT[g.kind] || 28, w = h * 0.55, gap = h * 0.18;
    let x = 12;
    if (g.one) used.add(g.one);
    const prefix = layout.icons.find(n => !used.has(n) && n.endsWith("pound") && n[0] === g.kind[0]);
    const suffix = layout.icons.find(n => !used.has(n) && n.endsWith("pence") && n[0] === g.kind[0]);
    if (prefix) { used.add(prefix); out += `<text x="${x}" y="${y + h}" font-size="${h * 0.45}" fill="${on(prefix) ? ink : paper}">£</text>`; x += h * 0.32; }
    if (g.one) { out += digitSvg(x - h * 0.3, y, h, on(g.one) ? 0x06 : 0, ink, paper, 0x06); x += h * 0.32; }  // one electrode: b and c
    for (let i = 0; i < g.count; i++) {
      out += digitSvg(x, y, h, digits[g.first + i] || 0, ink, paper);
      x += w + gap;
      if (g.dot && g.dot_after === i) { used.add(g.dot); out += `<circle cx="${x - gap / 2}" cy="${y + h - h * 0.06}" r="${h * 0.06}" fill="${on(g.dot) ? ink : paper}"/>`; x += gap; }
    }
    if (suffix) { used.add(suffix); out += `<text x="${x}" y="${y + h}" font-size="${h * 0.45}" fill="${on(suffix) ? ink : paper}">p</text>`; }
    y += h + 10;
  }
  const rest = layout.icons.filter(n => !used.has(n));
  let x = 12;
  for (const n of rest) {
    const sym = Object.entries(SYMBOL).find(([k]) => n.endsWith(k));
    out += `<text x="${x}" y="${y + 16}" font-size="16" fill="${on(n) ? ink : paper}"><title>${esc(n)}</title>${sym ? sym[1] : "•"}</text>`;
    x += 24;
  }
  y += 26;
  return `<svg class="segsvg" viewBox="0 0 ${width} ${y}" width="${width}" role="img" aria-label="segment display"><rect width="${width}" height="${y}" rx="6" fill="${back}" stroke="#999"/>${out}</svg>`;
}

// what segments.py accepts for one row (_group_text, char_segments): the characters it has shapes for, at most one
// decimal point and only where the row has one, and no more characters than the row has digits (a leading "1" extra
// where the row has its "1" in front)
const SHOWN = /^[0-9A-Za-z \-_=°'"\[\]()?\/|.,]*$/;
function fitsRow(g, text) {
  if (!SHOWN.test(text)) return false;
  const pts = [...text].filter(c => c === "." || c === ",").length;
  if (pts > 1 || (pts && !g.dot)) return false;
  const chars = [...text].filter(c => c !== "." && c !== ",");
  const at = pts ? [...text].findIndex(c => c === "." || c === ",") : -1;
  let before = pts ? chars.slice(0, at) : chars;
  const after = pts ? chars.slice(at) : [];
  const room = pts ? g.dot_after + 1 : g.count;
  if (g.one && before.length === room + 1 && before[0] === "1") before = before.slice(1);
  return before.length <= room && after.length <= g.count - room;
}

const ROWNAME = { large: "Large row", small: "Small row", smallest: "Smallest digits" };

export function openSegments(mac, t) {
  const lay = t.segments.layout;
  const cur = t.segments.pending || t.segments.content || { groups: [], icons: [], inverted: false };
  const inRow = new Set(lay.groups.flatMap(g => [g.dot, g.one]).filter(Boolean));
  const icons = lay.icons.filter(n => n !== "bg" && !inRow.has(n));
  const body = fromHTML(`<div class="stack">
    <div id="sPrev" class="segprev"></div>
    ${lay.groups.map((g, i) => `<label class="field">${esc(ROWNAME[g.kind] || g.kind)} (${g.count} digits${g.dot ? ", point after digit " + (g.dot_after + 1) : ""}${g.one ? ", a 1 in front" : ""})
      <input class="input code" data-row="${i}" value="${esc(cur.groups[i] || "")}" maxlength="${g.count + (g.dot ? 1 : 0) + (g.one ? 1 : 0)}" autocomplete="off" spellcheck="false"></label>`).join("")}
    <div class="row" style="flex-wrap:wrap">${icons.map(n => `<label class="check small"><input type="checkbox" data-icon="${esc(n)}" ${cur.icons.includes(n) ? "checked" : ""}> ${esc(n)}</label>`).join("")}</div>
    <label class="check small"><input type="checkbox" id="sInv" ${cur.inverted ? "checked" : ""}> white on black</label>
    <div class="small muted">Digits and letters (upper and lower case look different where 7 segments allow: H h, U u, O o, C c, N n, I i…), space and <code>- _ = ° ' " [ ] ( ) ? / |</code>; a point or comma for the decimal point. Each row is right-aligned, or aligned on its point.</div>
    <div class="small" id="sErr" style="color:var(--poor)"></div></div>`);
  const d = modal({
    title: "Segments for " + tagName(t), body,
    buttons: [{ text: "Cancel" }, { text: "Send to tag", cls: "primary", id: "sSend", onClick: (dd, btn) => send(dd, btn) }],
  });
  const args = () => ({
    groups: [...d.querySelectorAll("[data-row]")].map(e => e.value),
    icons: [...d.querySelectorAll("[data-icon]:checked")].map(e => e.dataset.icon),
    inverted: $("#sInv", d).checked,
  });
  let seq = 0;
  async function preview() {
    const n = ++seq;
    try {
      const r = await post(`/api/tags/${mac}/segments/preview`, args());
      if (n !== seq) return;
      $("#sErr", d).textContent = r.error || "";
      $("#sSend", d).disabled = !!r.error;
      if (!r.error) $("#sPrev", d).innerHTML = segSvg(lay, r.digits, r.mask, 300);
    } catch (e) { $("#sErr", d).textContent = e.message; }
  }
  async function send(dd, btn) {
    btn.disabled = true;
    try {
      const r = await post(`/api/tags/${mac}/segments`, args());
      toast(r.item.label + ": queued for " + tagName(t) + ".");
      dd.close();
    } catch (e) { toast(e.message, "error"); btn.disabled = false; }
  }
  // a row takes no character it couldn't show: the keystroke is undone (the caret stays where it was)
  d.querySelectorAll("[data-row]").forEach(e => {
    const g = lay.groups[+e.dataset.row];
    e._ok = fitsRow(g, e.value) ? e.value : "";
    e.addEventListener("input", () => {
      if (fitsRow(g, e.value)) { e._ok = e.value; return; }
      const pos = Math.max(0, (e.selectionStart ?? e.value.length) - (e.value.length - e._ok.length));
      e.value = e._ok;
      e.setSelectionRange(pos, pos);
    });
  });
  d.addEventListener("input", preview);
  preview();
}
