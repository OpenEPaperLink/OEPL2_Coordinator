// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// List columns for the tag and AP list views: chosen, ordered and sized by the user, remembered in this browser
// (localStorage, one key per list). A column: {id, label, w (px), td: item -> HTML, cls?, title?, nolabel?, off?}.
import { modal } from "./dialogs.js";
import { esc, fromHTML } from "./util.js";

export function columns(storageKey, COLS, keyAttr = "data-mac") {
  const COL = Object.fromEntries(COLS.map(c => [c.id, c]));
  const load = () => {
    let c = null;
    try { c = JSON.parse(localStorage.getItem(storageKey)); } catch (e) { /* the default */ }
    const shownIds = c && Array.isArray(c.shown) ? c.shown.filter(id => COL[id]) : COLS.filter(x => !x.off).map(x => x.id);
    return { shown: shownIds.length ? shownIds : [COLS[0].id], widths: (c && c.widths) || {} };
  };
  let cols = load();
  const save = () => localStorage.setItem(storageKey, JSON.stringify(cols));
  const colW = id => cols.widths[id] || COL[id].w;
  const width = () => cols.shown.reduce((a, id) => a + colW(id), 0);
  return {
    key: () => cols.shown.join(","),
    width,
    row(item, key, attrs = "") {
      return `<tr class="click" ${keyAttr}="${esc(key)}" ${attrs}>${cols.shown.map(id => {
        const c = COL[id];
        return `<td${c.nolabel ? "" : ` data-l="${esc(c.label)}"`}${c.cls ? ` class="${c.cls}"` : ""}>${c.td(item)}</td>`;
      }).join("")}</tr>`;
    },
    head() {
      return `<colgroup>${cols.shown.map(id => `<col data-col="${id}" style="width:${colW(id)}px">`).join("")}</colgroup>
        <thead><tr>${cols.shown.map(id => `<th data-col="${id}"${COL[id].title ? ` title="${esc(COL[id].title)}"` : ""}>${COL[id].nolabel ? "" : esc(COL[id].label)}<span class="colgrip" data-grip="${id}" title="Drag to resize; double-click for the default width"></span></th>`).join("")}</tr></thead>`;
    },
    table() {
      return `<div class="panel"><div class="body flush hscroll"><table class="list sized" style="width:${width()}px">${this.head()}<tbody></tbody></table></div></div>`;
    },
    // the Columns dialog; rebuild() redraws the list
    pick(rebuild, what = "list view") {
      const body = fromHTML(`<div class="stack">
        <p class="small muted" style="margin:0">Columns of the ${esc(what)}, in this browser. Drag a column's right edge in the header to resize it.</p>
        <div class="colpick">${COLS.map(c => `<label class="check"><input type="checkbox" data-c="${c.id}" ${cols.shown.includes(c.id) ? "checked" : ""}> ${esc(c.label)}</label>`).join("")}</div></div>`);
      modal({
        title: "Columns", body,
        buttons: [{ text: "Default columns and widths", onClick: d => { localStorage.removeItem(storageKey); cols = load(); d.close(); rebuild(); } },
                  { text: "Done", cls: "primary" }],
      });
      body.addEventListener("change", e => {
        const id = e.target.dataset.c;
        if (!id) return;
        if (e.target.checked) cols.shown = COLS.map(c => c.id).filter(x => x === id || cols.shown.includes(x));
        else if (cols.shown.length > 1) cols.shown = cols.shown.filter(x => x !== id);
        else e.target.checked = true;
        save();
        rebuild();
      });
    },
    // resizing: a pointer drag on a header grip changes that column's <col> width
    bindResize(main) {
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
          table.style.width = width() + "px";
        };
        const up = () => { g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up); save(); };
        g.addEventListener("pointermove", move);
        g.addEventListener("pointerup", up);
      });
      main.addEventListener("dblclick", e => {
        const g = e.target.closest("[data-grip]");
        if (!g) return;
        delete cols.widths[g.dataset.grip];
        save();
        const table = g.closest("table");
        table.querySelector(`col[data-col="${g.dataset.grip}"]`).style.width = colW(g.dataset.grip) + "px";
        table.style.width = width() + "px";
      });
      // a click on a grip must not open the row's item
      main.addEventListener("click", e => { if (e.target.closest("[data-grip]")) e.stopPropagation(); }, true);
    },
  };
}
