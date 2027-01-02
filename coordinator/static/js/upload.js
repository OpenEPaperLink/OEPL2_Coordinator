// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Image upload with a live preview. The preview is rendered by the coordinator with the same code that makes the
// tag's buffer, so it shows exactly the dots the tag will show.
import { api, post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, debounce, esc, fromHTML, refreshChoiceLabel, refreshChoices, tagName, toast } from "./util.js";

const DEFAULTS = { fit: "cover", scale: 100, offset_x: 0, offset_y: 0, rotate: 0, brightness: 0, contrast: 0, saturation: 0, dither: "fs", accents: true };
const DITHERS = [["fs", "Floyd–Steinberg"], ["atkinson", "Atkinson"], ["ordered", "Ordered (Bayer)"], ["none", "None"]];

function rng(id, label, min, max, step = 1, unit = "") {
  return `<div class="rng"><span>${label}</span><input type="range" id="${id}" min="${min}" max="${max}" step="${step}"><output data-for="${id}" data-unit="${unit}"></output></div>`;
}

export function openUpload(mac, file = null) {
  const t = S.tags.get(mac);
  if (!t) return;
  const accents = (t.colors || []).filter(c => !(c[0] === c[1] && c[1] === c[2])).length;
  const o = { ...DEFAULTS };
  let token = null, url = null, ctrl = null, seq = 0;
  // the picture the tag shows now (or has queued): shown until a new one is chosen, with the drop box below it
  const curId = (t.pending_image && t.pending_image.id) || t.image_id || null;
  const body = fromHTML(`<div class="up">
    <div class="stage" id="uStage">
      <img id="uImg" alt="preview" ${curId ? `src="/api/images/${curId}.png"` : "hidden"}>
      <div class="drop ${curId ? "below" : ""}" id="uDrop">Drop an image here, paste one (Ctrl+V), or <button class="linkish" id="uPick" type="button">choose a file</button>.</div>
      <span class="busy" id="uBusy" hidden>rendering…</span>
      <span class="cap" id="uCap">${curId ? (t.pending_image ? "queued now" : "on screen now") : ""}</span>
      <input type="file" id="uFile" accept="image/*" hidden>
    </div>
    <div class="ctl">
      <div class="small muted">${esc(tagName(t))} · ${esc(t.type)}${t.width ? ` · ${t.width}×${t.height}` : ""}</div>
      <div class="seg" id="uFit"><button data-v="cover">Fill</button><button data-v="contain">Fit</button><button data-v="stretch">Stretch</button></div>
      ${rng("scale", "Zoom", 25, 300, 1, "%")}
      ${rng("offset_x", "Left/right", -100, 100)}
      ${rng("offset_y", "Up/down", -100, 100)}
      <div class="row small muted">Rotate <div class="seg" id="uRot">${[0, 90, 180, 270].map(r => `<button data-v="${r}">${r}°</button>`).join("")}</div></div>
      ${rng("brightness", "Brightness", -100, 100)}
      ${rng("contrast", "Contrast", -100, 100)}
      ${rng("saturation", "Saturation", -100, 100)}
      <label class="field">Dithering<select class="input" id="uDither">${DITHERS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
      ${accents ? `<label class="check"><input type="checkbox" id="uAcc" checked> use the colour ink${accents > 1 ? "s" : ""}</label>` : ""}
      ${t.refresh ? `<label class="field" title="How the display refreshes for this picture. The tag still does a full refresh when its burn-in limit is reached.">Refresh<select class="input" id="uRef"><option value="">tag default (${esc(refreshChoiceLabel(t, t.refresh.choice))})</option>${refreshChoices(t).map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("")}</select></label>` : ""}
      <label class="check"><input type="checkbox" id="uEnc" ${localStorage.getItem("encrypt") === "1" ? "checked" : ""}> encrypt in transit</label>
      <div class="row"><button class="btn small" id="uReset" type="button">Reset adjustments</button><button class="btn small" id="uOther" type="button" hidden>Other image…</button></div>
    </div></div>`);
  const d = modal({
    title: "Send an image to " + tagName(t), body, wide: true,
    onClose: () => { if (url) URL.revokeObjectURL(url); if (ctrl) ctrl.abort(); document.removeEventListener("paste", onPaste); },
    buttons: [{ text: "Cancel" }, { text: "Send to tag", cls: "primary", id: "uSend", onClick: (dd, btn) => send(dd, btn) }],
  });
  const sendBtn = $("#uSend", d);
  sendBtn.disabled = true;
  const sync = () => {
    for (const k of ["scale", "offset_x", "offset_y", "brightness", "contrast", "saturation"]) {
      $("#" + k, d).value = o[k];
      const out = $(`output[data-for="${k}"]`, d);
      out.textContent = o[k] + out.dataset.unit;
    }
    for (const b of $("#uFit", d).children) b.classList.toggle("on", b.dataset.v === o.fit);
    for (const b of $("#uRot", d).children) b.classList.toggle("on", +b.dataset.v === o.rotate);
    $("#uDither", d).value = o.dither;
    if ($("#uAcc", d)) $("#uAcc", d).checked = o.accents;
  };
  const opts = () => ({ ...o, scale: o.scale / 100, offset_x: o.offset_x / 100, offset_y: o.offset_y / 100 });

  async function render() {
    if (!token) return;
    const my = ++seq;
    if (ctrl) ctrl.abort();
    ctrl = new AbortController();
    $("#uBusy", d).hidden = false;
    try {
      const r = await api(`/api/tags/${mac}/preview`, { method: "POST", body: { token, options: opts() }, raw: true, signal: ctrl.signal });
      const blob = await r.blob();
      if (my !== seq) return;
      if (url) URL.revokeObjectURL(url);
      url = URL.createObjectURL(blob);
      const img = $("#uImg", d);
      img.src = url;
      img.hidden = false;
      $("#uDrop", d).hidden = true;
      $("#uOther", d).hidden = false;
      $("#uCap", d).textContent = "exactly as the tag will show it" + (t.width ? ` (${t.width}×${t.height}, shown enlarged)` : "");
      sendBtn.disabled = false;
    } catch (e) {
      if (e.name !== "AbortError") toast(e.message, "error");
    } finally {
      if (my === seq) $("#uBusy", d).hidden = true;
    }
  }
  const later = debounce(render, 140);

  async function useFile(f) {
    if (!f) return;
    if (!f.type.startsWith("image/")) { toast("That is not an image.", "error"); return; }
    const fd = new FormData();
    fd.append("file", f);
    $("#uBusy", d).hidden = false;
    try {
      const j = await api("/api/uploads", { method: "POST", body: fd });
      token = j.token;
      $("#uStage", d).title = `${f.name}: ${j.width}×${j.height}`;
      render();
    } catch (e) { toast(e.message, "error"); $("#uBusy", d).hidden = true; }
  }

  async function send(dd, btn) {
    if (!token) return;
    btn.disabled = true;
    try {
      const ref = $("#uRef", d) ? $("#uRef", d).value : "";
      await post(`/api/tags/${mac}/image`, Object.assign({ token, options: opts(), encrypt: $("#uEnc", d).checked ? "1" : "0" }, ref ? { refresh: ref } : {}));
      localStorage.setItem("encrypt", $("#uEnc", d).checked ? "1" : "0");
      toast("Image queued for " + tagName(t) + ".");
      dd.close();
    } catch (e) { toast(e.message, "error"); btn.disabled = false; }
  }

  d.addEventListener("input", e => {
    const k = e.target.id;
    if (k in o && e.target.type === "range") { o[k] = +e.target.value; sync(); later(); }
  });
  $("#uFit", d).addEventListener("click", e => { const b = e.target.closest("[data-v]"); if (b) { o.fit = b.dataset.v; sync(); render(); } });
  $("#uRot", d).addEventListener("click", e => { const b = e.target.closest("[data-v]"); if (b) { o.rotate = +b.dataset.v; sync(); render(); } });
  $("#uDither", d).addEventListener("change", e => { o.dither = e.target.value; render(); });
  if ($("#uAcc", d)) $("#uAcc", d).addEventListener("change", e => { o.accents = e.target.checked; render(); });
  $("#uReset", d).addEventListener("click", () => { Object.assign(o, DEFAULTS); sync(); render(); });
  $("#uPick", d).addEventListener("click", () => $("#uFile", d).click());
  $("#uOther", d).addEventListener("click", () => $("#uFile", d).click());
  $("#uDrop", d).addEventListener("click", e => { if (e.target.id === "uDrop") $("#uFile", d).click(); });
  $("#uFile", d).addEventListener("change", e => { useFile(e.target.files[0]); e.target.value = ""; });
  const stage = $("#uStage", d);
  stage.addEventListener("dragover", e => { e.preventDefault(); $("#uDrop", d).classList.add("drag"); });
  stage.addEventListener("dragleave", () => $("#uDrop", d).classList.remove("drag"));
  stage.addEventListener("drop", e => { e.preventDefault(); $("#uDrop", d).classList.remove("drag"); useFile(e.dataTransfer.files[0]); });
  // paste an image from the clipboard (a screenshot, an image copied in a browser or an image editor)
  function onPaste(e) {
    if (e.target.closest && e.target.closest("input[type=text], input:not([type]), textarea")) return;
    const items = [...((e.clipboardData && e.clipboardData.items) || [])];
    const it = items.find(i => i.kind === "file" && i.type.startsWith("image/"));
    if (!it) { if (items.length) toast("The clipboard holds no image.", "error"); return; }
    e.preventDefault();
    const f = it.getAsFile();
    useFile(new File([f], f.name && f.name !== "image.png" ? f.name : "pasted." + (f.type.split("/")[1] || "png"), { type: f.type }));
  }
  document.addEventListener("paste", onPaste);
  sync();
  if (file) useFile(file);
}
