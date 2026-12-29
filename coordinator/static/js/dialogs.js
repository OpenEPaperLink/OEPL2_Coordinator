// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Modal dialogs on top of <dialog>: confirm, prompt, and a generic one with custom content.
import { esc, fromHTML } from "./util.js";

export function modal({ title, body, buttons = [], wide = false, onClose = null }) {
  const d = fromHTML(`<dialog class="${wide ? "wide" : ""}">
    <header><h3>${esc(title)}</h3><button class="x-close" data-close aria-label="Close">×</button></header>
    <div class="body"></div><footer></footer></dialog>`);
  const b = d.querySelector(".body");
  if (typeof body === "string") b.innerHTML = body; else if (body) b.appendChild(body);
  const f = d.querySelector("footer");
  for (const btn of buttons) {
    const e = document.createElement("button");
    e.className = "btn " + (btn.cls || "");
    e.textContent = btn.text;
    if (btn.id) e.id = btn.id;
    e.addEventListener("click", () => btn.onClick ? btn.onClick(d, e) : d.close());
    f.appendChild(e);
  }
  if (!buttons.length) f.remove();
  d.querySelector("[data-close]").addEventListener("click", () => d.close());
  d.addEventListener("close", () => { if (onClose) onClose(); d.remove(); });
  document.body.appendChild(d);
  d.showModal();
  return d;
}

export function confirmDialog(title, text, okText = "OK", danger = false) {
  return new Promise(resolve => {
    let ok = false;
    modal({
      title, body: `<p style="margin:0">${esc(text)}</p>`, onClose: () => resolve(ok),
      buttons: [{ text: "Cancel" }, { text: okText, cls: danger ? "danger solid" : "primary", onClick: d => { ok = true; d.close(); } }],
    });
  });
}

// fields: [{name, label, value, type, placeholder, hint}] -> resolves to {name: value} or null
export function formDialog(title, fields, okText = "Save", validate = null) {
  return new Promise(resolve => {
    let result = null;
    const body = fromHTML(`<form class="stack">${fields.map(f => `
      <label class="field">${esc(f.label)}
        <input class="input${f.mono ? " code" : ""}" name="${esc(f.name)}" type="${f.type || "text"}" value="${esc(f.value || "")}"
               placeholder="${esc(f.placeholder || "")}" autocomplete="off" spellcheck="false">
        ${f.hint ? `<span class="small muted">${esc(f.hint)}</span>` : ""}</label>`).join("")}
      <div class="small" style="color:var(--bad);min-height:16px" data-err></div></form>`);
    const submit = async (d) => {
      const v = {};
      for (const f of fields) v[f.name] = body.elements[f.name].value;
      if (validate) {
        try {
          const r = await validate(v);
          if (r === false) return;
        } catch (e) { body.querySelector("[data-err]").textContent = e.message; return; }
      }
      result = v;
      d.close();
    };
    const d = modal({ title, body, onClose: () => resolve(result), buttons: [{ text: "Cancel" }, { text: okText, cls: "primary", onClick: dd => submit(dd) }] });
    body.addEventListener("submit", e => { e.preventDefault(); submit(d); });
    const first = body.querySelector("input");
    if (first) { first.focus(); first.select(); }
  });
}

// choices: [{text, value, cls}] -> resolves to the value of the button pressed, or null
export function chooseDialog(title, text, choices) {
  return new Promise(resolve => {
    let v = null;
    modal({
      title, body: `<p style="margin:0">${esc(text)}</p>`, onClose: () => resolve(v),
      buttons: [{ text: "Cancel" }, ...choices.map(c => ({ text: c.text, cls: c.cls || "", onClick: d => { v = c.value; d.close(); } }))],
    });
  });
}
