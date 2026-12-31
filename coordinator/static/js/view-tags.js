// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Tags: cards or a compact list, search, filters (status, AP), the pairing window switch, drag-and-drop upload.
import { openSetup } from "./m3setup.js";
import { post } from "./api.js";
import { S } from "./store.js";
import { $, agoSpan, badge, battery, tagBadge, esc, fromHTML, icon, isExpert, keyed, setHTML, showCodeState, sigBars, tagName, tickAgo, toast } from "./util.js";
import { modal } from "./dialogs.js";
import { bindSummary, summaryHTML } from "./summary.js";
import { openTag, runCommand } from "./tagdetail.js";
import { openUpload } from "./upload.js";
import { openSegments, segSvg } from "./segments.js";
import { pairTag } from "./pairing.js";
import * as oepl1 from "./oepl1.js";
import { panel } from "./view-activity.js";

const FILTERS = [["all", "All"], ["online", "Online"], ["offline", "Offline"], ["unpaired", "Unpaired"], ["attention", "Needs attention"]];
const codes = new Map();   // pairing codes being typed, kept across re-renders
let layout = localStorage.getItem("tagLayout") || "grid";
let filter = "all";
let showActivity = localStorage.getItem("tagActivity") !== "0";
let renderPanel = null;
let routedHash = null;     // ?view=list|grid in the link applies once per navigation

export function matches(t, q) {
  if (!q) return true;
  return [t.alias, t.mac, t.type, t.board, t.hw_name, t.ap_name, t.ap, t.status].some(v => v && String(v).toLowerCase().includes(q));
}

function attention(t) {
  return t.status === "offline" || t.status === "late" || t.status === "fault" || (t.battery && t.battery.low) || !!t.note;
}

function visible(ctx) {
  const ap = ctx.params.get("ap");
  return [...S.tags.values()].filter(t =>
    matches(t, ctx.q) && (!ap || t.ap === ap) &&
    (filter === "all" || (filter === "unpaired" ? t.state !== "paired" : filter === "attention" ? attention(t) : t.status === filter)))
    .sort((a, b) => (a.state === "paired") - (b.state === "paired") || tagName(a).localeCompare(tagName(b)) || a.mac.localeCompare(b.mac));
}

function shown(t) {
  // the queued picture while it is on its way (it is what the tag is about to show), else the one on screen
  const p = t.pending_image;
  if (p) return { id: p.id, ribbon: t.status === "refreshing" ? "refreshing" : t.progress ? "sending" : "queued" };
  if (t.status === "refreshing") return { id: t.image_id, ribbon: "refreshing" };
  return { id: t.image_id, ribbon: null };
}

function imgHTML(id, cls, ratio) {
  return id ? `<img class="${cls}" src="/api/images/${id}.png" alt="" loading="lazy" style="aspect-ratio:${ratio}">` : "";
}

// a segmented tag: a picture of its display (the queued content while it is on its way)
function segShot(t) {
  const c = t.segments.pending || t.segments.content;
  return c && c.digits ? segSvg(t.segments.layout, c.digits, c.mask) : `<div class="noimg">Segmented display.<br>Nothing sent yet.</div>`;
}

function ratio(t) { return t.width && t.height ? `${t.width} / ${t.height}` : "1 / 1"; }

function cardHTML(t) {
  if (t.state !== "paired") return pendingHTML(t);
  const sh = shown(t);
  const pr = t.progress;
  const pct = pr ? Math.min(100, Math.round(100 * (pr.done + 1) / pr.blocks)) : 0;
  const q = t.queue.length;
  return `<div class="tcard" data-mac="${esc(t.mac)}">
    <div class="shot" data-act="${t.segments ? "segments" : "upload"}" title="${t.segments ? "Set what it shows" : "Send an image"}">
      ${t.segments ? segShot(t) : sh.id ? imgHTML(sh.id, "", ratio(t)) : `<div class="noimg">No picture yet.<br>Drop an image here.</div>`}
      ${sh.ribbon ? `<span class="ribbon">${esc(sh.ribbon === "sending" ? "sending " + pct + "%" : sh.ribbon)}</span>` : ""}
    </div>
    ${pr && !pr.complete ? `<div class="pbar"><i style="width:${pct}%"></i></div>` : ""}
    <div class="info">
      <div class="ttl"><b title="${esc(tagName(t))}">${esc(tagName(t))}</b>${tagBadge(t)}</div>
      <div class="mono muted">${esc(t.mac)}</div>
      <div class="small muted">${esc(t.type)} · ${esc(t.board)}${t.fw_hex ? " · fw " + esc(t.fw_hex) : ""}</div>
    </div>
    <div class="meta">
      <div><span>Signal</span>${sigBars(t.signal, true)}</div>
      <div><span>Battery</span>${battery(t.battery)}</div>
      <div><span>Last seen</span>${agoSpan(t.last_seen)}</div>
      <div><span>AP</span>${esc(t.ap_name || "–")}</div>
      <div><span>Channel</span>${t.channel ?? "–"}</div>
      <div><span>Queue</span>${q ? `<b>${q}</b> item${q === 1 ? "" : "s"}` : "empty"}</div>
    </div>
    ${t.note ? `<div class="note">${esc(t.note)}</div>` : ""}
    <div class="acts">
      ${t.segments ? `<button class="btn small primary" data-act="segments">Segments…</button>` : `
      <button class="btn small primary" data-act="upload">${icon("upload")}Image…</button>
      <button class="btn small" data-act="testcard">Test card</button>`}
      ${isExpert() ? `<button class="btn small" data-act="scan" title="Ask the tag to scan for the strongest AP">Scan</button>` : ""}
      <span class="spacer"></span>
      <button class="btn small" data-act="detail">Details</button>
    </div></div>`;
}

function pendingHTML(t) {
  const code = codes.get(t.mac) || "";
  return `<div class="tcard" data-mac="${esc(t.mac)}">
    <div class="info">
      <div class="ttl"><b>${esc(t.alias || "New tag")}</b>${badge(t.status)}</div>
      <div class="mono muted">${esc(t.mac)}</div>
      <div class="small muted">${esc(t.type)} · ${esc(t.board)}</div>
    </div>
    <div class="meta">
      <div><span>Signal</span>${sigBars(t.signal, true)}</div>
      <div><span>Heard by</span>${esc(t.ap_name || "–")}</div>
      <div><span>Last seen</span>${agoSpan(t.last_seen)}</div>
    </div>
    ${t.note ? `<div class="note">${esc(t.note)}</div>` : ""}
    <div class="pair">${t.state === "accepting" ? `<div class="small muted">Code sent: waiting for the tag to confirm…</div>` : `
      <input class="input code" data-code placeholder="xxxx-xxxx-xxxx-xxxx" value="${esc(code)}" autocomplete="off" spellcheck="false">
      <div class="codestate"></div>`}
      <div class="row">${t.state === "accepting" ? "" : `<button class="btn go" data-act="pair" disabled>Pair</button>`}
        <button class="btn small" data-act="detail">Details</button>
        <button class="btn small danger" data-act="forget">Forget</button></div>
    </div></div>`;
}

// ---- list columns: chosen, ordered and sized by the user, remembered in this browser (localStorage "tagCols")
const COLS = [
  { id: "img", label: "Image", w: 76, td: t => {
    // the picture opens what changes it (a paired tag): the Segments dialog or the image upload
    const act = t.state !== "paired" ? "" : t.segments ? ` data-act="segments" title="Set what it shows"` : ` data-act="upload" title="Send an image"`;
    if (t.segments) { const c = t.segments.pending || t.segments.content; return c && c.digits ? `<span class="thumb segthumb"${act}>${segSvg(t.segments.layout, c.digits, c.mask, 60)}</span>` : `<span class="thumb none"${act}></span>`; }
    const sh = shown(t); return sh.id ? `<img class="thumb" src="/api/images/${sh.id}.png" alt="" loading="lazy"${act}>` : `<span class="thumb none"${act}></span>`; }, cls: "wide", nolabel: true },
  { id: "name", label: "Name", w: 170, td: t => esc(tagName(t)), cls: "nm" },
  { id: "mac", label: "MAC", w: 150, td: t => esc(t.mac), cls: "mono" },
  { id: "type", label: "Type", w: 170, td: t => `${esc(t.type)}<div class="small muted">${esc(t.board)}</div>` },
  { id: "hw", label: "Hardware", w: 150, td: t => esc(t.hw_name || "–"), off: true },
  { id: "fw", label: "Firmware", w: 80, td: t => `<span class="mono">${esc(t.fw_hex || "–")}</span>${t.fw_update ? ` <span class="badge queued" title="${esc(t.fw_update.name)}">${esc(t.fw_update.version)}</span>` : ""}` },
  { id: "build", label: "Build", w: 170, td: t => `<span class="mono small">${esc((t.info || {}).build || "–")}</span>`, off: true },
  { id: "status", label: "Status", w: 110, td: t => tagBadge(t) },
  { id: "channel", label: "Ch", w: 44, td: t => t.channel ?? "–" },
  { id: "ap", label: "AP", w: 90, td: t => esc(t.ap_name || "–") },
  { id: "seen", label: "Last seen", w: 90, td: t => agoSpan(t.last_seen) },
  { id: "signal", label: "Signal", w: 80, td: t => sigBars(t.signal, true) },
  { id: "rssi", label: "RSSI", w: 90, td: t => t.rssi != null ? `${t.rssi} / ${t.tag_rssi ?? "–"}` : "–", title: "tag→AP / AP→tag, dBm", off: true },
  { id: "battery", label: "Battery", w: 90, td: t => battery(t.battery) },
  { id: "mv", label: "Voltage", w: 70, td: t => t.battery_mv ? (t.battery_mv / 1000).toFixed(2) + " V" : "–", off: true },
  { id: "interval", label: "Interval", w: 70, td: t => t.effective_interval ? t.effective_interval + " s" : "–", off: true },
  { id: "boot", label: "Last boot", w: 150, td: t => t.last_boot ? `${agoSpan(t.last_boot)}<div class="small muted">${esc(t.last_reset_reason || "")}</div>` : "–", off: true },
  { id: "queue", label: "Queue", w: 60, td: t => t.queue.length ? `<span class="badge queued">${t.queue.length}</span>` : "–" },
];
const COL = Object.fromEntries(COLS.map(c => [c.id, c]));

function loadCols() {
  let c = null;
  try { c = JSON.parse(localStorage.getItem("tagCols")); } catch (e) { /* default */ }
  const shownIds = c && Array.isArray(c.shown) ? c.shown.filter(id => COL[id]) : COLS.filter(x => !x.off).map(x => x.id);
  return { shown: shownIds.length ? shownIds : ["name"], widths: (c && c.widths) || {} };
}
let cols = loadCols();
function saveCols() { localStorage.setItem("tagCols", JSON.stringify(cols)); }
const colW = id => cols.widths[id] || COL[id].w;
const colsKey = () => cols.shown.join(",");

function rowHTML(t) {
  return `<tr class="click" data-mac="${esc(t.mac)}" data-act="detail">${cols.shown.map(id => {
    const c = COL[id];
    return `<td${c.nolabel ? "" : ` data-l="${esc(c.label)}"`}${c.cls ? ` class="${c.cls}"` : ""}>${c.td(t)}</td>`;
  }).join("")}</tr>`;
}

function headHTML() {
  return `<colgroup>${cols.shown.map(id => `<col data-col="${id}" style="width:${colW(id)}px">`).join("")}</colgroup>
    <thead><tr>${cols.shown.map(id => `<th data-col="${id}"${COL[id].title ? ` title="${esc(COL[id].title)}"` : ""}>${COL[id].nolabel ? "" : esc(COL[id].label)}<span class="colgrip" data-grip="${id}" title="Drag to resize; double-click for the default width"></span></th>`).join("")}</tr></thead>`;
}

function tableWidth() { return cols.shown.reduce((a, id) => a + colW(id), 0); }

function openColumns(ctx) {
  const body = fromHTML(`<div class="stack">
    <p class="small muted" style="margin:0">Columns of the list view, in this browser. Drag a column's right edge in the header to resize it.</p>
    <div class="colpick">${COLS.map(c => `<label class="check"><input type="checkbox" data-c="${c.id}" ${cols.shown.includes(c.id) ? "checked" : ""}> ${esc(c.label)}</label>`).join("")}</div></div>`);
  modal({
    title: "Columns", body,
    buttons: [{ text: "Default columns and widths", onClick: d => { localStorage.removeItem("tagCols"); cols = loadCols(); d.close(); rebuild(ctx); } },
              { text: "Done", cls: "primary" }],
  });
  body.addEventListener("change", e => {
    const id = e.target.dataset.c;
    if (!id) return;
    if (e.target.checked) cols.shown = COLS.map(c => c.id).filter(x => x === id || cols.shown.includes(x));
    else if (cols.shown.length > 1) cols.shown = cols.shown.filter(x => x !== id);
    else e.target.checked = true;
    saveCols();
    rebuild(ctx);
  });
}

function rebuild(ctx) {
  const main = $("#tagsMain");
  if (main) { main.innerHTML = ""; main._h = undefined; }
  update(ctx, "all");
}

// resizing: pointer drag on a header grip changes that column's <col> width
function bindResize(main) {
  main.addEventListener("pointerdown", e => {
    const g = e.target.closest("[data-grip]");
    if (!g) return;
    e.preventDefault();
    e.stopPropagation();
    const id = g.dataset.grip, table = g.closest("table"), col = table.querySelector(`col[data-col="${id}"]`);
    const x0 = e.clientX, w0 = colW(id);
    g.setPointerCapture(e.pointerId);
    const move = ev => {
      cols.widths[id] = Math.max(36, Math.round(w0 + ev.clientX - x0));
      col.style.width = cols.widths[id] + "px";
      table.style.width = tableWidth() + "px";
    };
    const up = () => { g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up); saveCols(); };
    g.addEventListener("pointermove", move);
    g.addEventListener("pointerup", up);
  });
  main.addEventListener("dblclick", e => {
    const g = e.target.closest("[data-grip]");
    if (!g) return;
    delete cols.widths[g.dataset.grip];
    saveCols();
    const table = g.closest("table");
    table.querySelector(`col[data-col="${g.dataset.grip}"]`).style.width = colW(g.dataset.grip) + "px";
    table.style.width = tableWidth() + "px";
  });
  // a click on a grip must not open the tag (the header has no data-mac, but be safe)
  main.addEventListener("click", e => { if (e.target.closest("[data-grip]")) e.stopPropagation(); }, true);
}

export function mount(el, ctx) {
  el.innerHTML = `<div class="summary" id="sum"></div>
    <div class="toolbar">
      <div class="seg" id="layout"><button data-l="grid">${icon("grid")}Cards</button><button data-l="list">${icon("list")}List</button></div>
      <button class="btn small" id="colBtn" title="Choose the list's columns">${icon("columns")}Columns</button>
      <div class="row" id="filters">${FILTERS.map(([k, l]) => `<button class="chip" data-f="${k}">${l}</button>`).join("")}</div>
      <span id="apchip"></span>
      <span class="spacer"></span>
      <div class="pairbox" id="pairbox"></div>
      ${oepl1.boxHTML()}
      <button class="btn small" id="setupBtn" title="Set up a Solum M3 whose infopage was erased (it has no working screen and no pairing code)">Set up an M3…</button>
      <button class="btn small" id="actToggle">${icon("act")}Activity</button>
    </div>
    <div id="hint"></div>
    <div class="two" id="cols">
      <div id="tagsMain"></div>
      <div class="panel" id="actPanel"></div>
    </div>
    ${oepl1.panelHTML()}`;
  bindSummary($("#sum", el), ctx.go);
  renderPanel = panel($("#actPanel", el), "tagsCheckins");
  $("#layout", el).addEventListener("click", e => {
    const b = e.target.closest("[data-l]");
    if (!b) return;
    layout = b.dataset.l;
    localStorage.setItem("tagLayout", layout);
    $("#tagsMain").innerHTML = "";
    update(ctx, "all");
  });
  $("#filters", el).addEventListener("click", e => {
    const b = e.target.closest("[data-f]");
    if (b) { filter = b.dataset.f; update(ctx, "all"); }
  });
  $("#apchip", el).addEventListener("click", e => { if (e.target.closest("[data-clear]")) ctx.go("tags"); });
  $("#actToggle", el).addEventListener("click", () => {
    showActivity = !showActivity;
    localStorage.setItem("tagActivity", showActivity ? "1" : "0");
    update(ctx, "all");
  });
  $("#pairbox", el).addEventListener("change", async e => {
    if (!e.target.matches("#pairSwitch")) return;
    try { S.pairing = await post("/api/pairing", { open: e.target.checked }); }
    catch (err) { toast(err.message, "error"); }
    update(ctx, "pairing");
  });
  oepl1.bindBox($("#oepl1box", el), () => update(ctx, "oepl1"));
  oepl1.bindPanel($("#oepl1Panel", el));
  $("#colBtn", el).addEventListener("click", () => openColumns(ctx));
  $("#setupBtn", el).addEventListener("click", () => openSetup());
  const main = $("#tagsMain", el);
  bindResize(main);
  main.addEventListener("click", e => onClick(e, ctx));
  main.addEventListener("input", e => {
    if (!e.target.matches("[data-code]")) return;
    const card = e.target.closest("[data-mac]");
    showCodeState(e.target, $(".codestate", card), $('[data-act="pair"]', card), e);
    codes.set(card.dataset.mac, e.target.value);
  });
  main.addEventListener("keydown", e => {
    if (e.key !== "Enter" || !e.target.matches("[data-code]")) return;
    const b = $('[data-act="pair"]', e.target.closest("[data-mac]"));
    if (b && !b.disabled) b.click();
  });
  // drag and drop an image onto a paired tag's card: opens the preview dialog
  main.addEventListener("dragover", e => {
    const c = e.target.closest(".tcard");
    if (!c || !S.tags.get(c.dataset.mac) || S.tags.get(c.dataset.mac).state !== "paired") return;
    e.preventDefault();
    for (const x of main.querySelectorAll(".tcard.drag")) if (x !== c) x.classList.remove("drag");
    c.classList.add("drag");
  });
  main.addEventListener("dragleave", e => { const c = e.target.closest(".tcard"); if (c && !c.contains(e.relatedTarget)) c.classList.remove("drag"); });
  main.addEventListener("drop", e => {
    const c = e.target.closest(".tcard");
    if (!c) return;
    e.preventDefault();
    c.classList.remove("drag");
    const f = e.dataTransfer.files[0];
    if (f && !S.tags.get(c.dataset.mac).segments) openUpload(c.dataset.mac, f);
  });
}

async function onClick(e, ctx) {
  const a = e.target.closest("[data-act]");
  if (!a) return;
  const mac = a.closest("[data-mac]").dataset.mac;
  const act = a.dataset.act;
  if (act === "detail") openTag(mac);
  else if (act === "upload") openUpload(mac);
  else if (act === "segments") openSegments(mac, S.tags.get(mac));
  else if (act === "testcard") {
    try { await post(`/api/tags/${mac}/image`, { testcard: true }); toast("Test card queued."); }
    catch (err) { toast(err.message, "error"); }
  } else if (act === "scan" || act === "forget") runCommand(mac, act);
  else if (act === "pair") {
    a.disabled = true;
    try { await pairTag(mac, codes.get(mac) || ""); codes.delete(mac); }
    catch (err) { toast(err.message, "error"); a.disabled = false; }
  }
  e.stopPropagation();
}

function renderPairbox() {
  const p = S.pairing || {};
  const box = $("#pairbox");
  if (!box) return;
  if (!$("#pairSwitch", box)) {
    box.innerHTML = `<label class="switch" title="New tags can only join while this is on. It switches off by itself after 5 minutes.">
      <input type="checkbox" id="pairSwitch"><span class="track"></span><span class="small">Pairing enabled</span></label>
      <span class="cd countdown" hidden></span>`;
  }
  $("#pairSwitch", box).checked = !!p.open;
  const cd = $(".cd", box);
  cd.hidden = !p.open;
  if (p.open) cd.dataset.until = p.until;
  box.classList.toggle("open", !!p.open);
  tickAgo(box);
}

export function update(ctx, what) {
  const main = $("#tagsMain");
  if (!main) return;
  if (routedHash !== location.hash) {
    routedHash = location.hash;
    const pv = ctx.params.get("view");
    if ((pv === "list" || pv === "grid") && pv !== layout) {
      layout = pv;
      main.innerHTML = "";
    }
  }
  setHTML($("#sum"), summaryHTML());
  renderPairbox();
  oepl1.render();
  for (const b of document.querySelectorAll("#layout [data-l]")) b.classList.toggle("on", b.dataset.l === layout);
  for (const b of document.querySelectorAll("#filters [data-f]")) b.classList.toggle("on", b.dataset.f === filter);
  $("#colBtn").hidden = layout !== "list";
  const ap = ctx.params.get("ap");
  const apObj = ap && S.aps.get(ap);
  setHTML($("#apchip"), ap ? `<button class="chip on" data-clear>AP: ${esc(apObj ? apObj.name : ap)} ✕</button>` : "");
  const s = S.summary;
  const waiting = s && s.tags_waiting_outside && !(S.pairing && S.pairing.open);
  setHTML($("#hint"), waiting ? `<div class="hintbar">${s.tags_waiting_outside} unpaired tag${s.tags_waiting_outside === 1 ? "" : "s"} nearby asked to join while pairing was off. Switch on <b>Pairing enabled</b> to see ${s.tags_waiting_outside === 1 ? "it" : "them"}.</div>` : "");
  $("#cols").style.gridTemplateColumns = showActivity ? "" : "1fr";
  $("#actPanel").hidden = !showActivity;
  $("#actToggle").classList.toggle("primary", showActivity);
  if (showActivity && renderPanel && (what === "all" || what === "events" || what === "tags")) renderPanel();
  if (what === "events") return;
  const list = visible(ctx);
  if (!S.loaded) { setHTML(main, `<div class="empty">Loading…</div>`); return; }
  if (!list.length) {
    const none = !S.tags.size;
    setHTML(main, `<div class="panel empty">${none ? "No tags yet. Switch on <b>Pairing enabled</b>, then power up a tag running OEPL2 firmware: it shows a pairing code and appears here."
      : "No tags match."}</div>`);
    return;
  }
  if (layout === "list") {
    let tb = main.querySelector("tbody");
    if (!tb || main.dataset.cols !== colsKey()) {
      main.innerHTML = `<div class="panel"><div class="body flush hscroll"><table class="list sized" style="width:${tableWidth()}px">${headHTML()}<tbody></tbody></table></div></div>`;
      main.dataset.cols = colsKey();
      main._h = undefined;
      tb = main.querySelector("tbody");
    }
    keyed(tb, list, t => t.mac, rowHTML);
  } else {
    let g = main.querySelector(".tgrid");
    if (!g) { main.innerHTML = `<div class="tgrid"></div>`; main._h = undefined; g = main.querySelector(".tgrid"); }
    keyed(g, list, t => t.mac, cardHTML);
    for (const card of g.querySelectorAll("[data-code]")) {
      const c = card.closest("[data-mac]");
      showCodeState(card, $(".codestate", c), $('[data-act="pair"]', c));
    }
  }
}
