// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// While the pairing window is open, a tag that asks to join pops up in the middle of the screen for its code.
import { post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { esc, fromHTML, showCodeState, sigBars, toast } from "./util.js";

const dismissed = new Set();
let current = null;

export async function pairTag(mac, code, model = "") {
  await post(`/api/tags/${mac}/code`, model ? { code, model } : { code });
  toast("Code sent: the tag confirms within a few seconds.");
}

// Solum's model code on the label (coordinator m3types.decode_model); our reading, parts of it guessed
export function decodeModel(text) {
  const m = (text || "").replace(/[\s-]/g, "").toUpperCase().match(/^EL(\d{3})([A-Z]\d)([A-Z])([A-Z0-9])([A-Z0-9]?)$/);
  if (!m) return null;
  // as m3types.decode_model: the housing letter is the front bezel's colour (the back can be grey on both)
  const fam = { H3: "Newton M3", H4: "Newton H4", F3: "F3 (Silabs)", F5: "F5 (Silabs)", F6: "F6 (Silabs)" }[m[2]] || m[2], ink = { R: "red", Y: "yellow", 4: "red and yellow" }[m[4]];
  const front = { B: "black", W: "white" }[m[3]];
  return `${+m[1] / 10}" ${fam}${ink ? ", " + ink : ""}${front ? ", " + front + " front" : ""}${m[5] ? ", revision " + m[5] : ""}`;
}

export const isM3 = t => (t.hw >= 0x28 && t.hw <= 0x44) || t.hw === 0xEF;

export function checkPairPopup() {
  if (current) return;
  const now = Date.now() / 1000;
  const open = S.pairing && S.pairing.open;  // a tag migrated from OEPL1 pops up even with pairing closed
  const t = [...S.tags.values()].find(x => x.state === "pending" && !dismissed.has(x.mac) && now - (x.last_seen || 0) < 60 &&
    (open || (x.note || "").startsWith("Migrated from OEPL1")));
  if (!t) return;
  dismissed.add(t.mac);
  const body = fromHTML(`<div class="stack">
    <div class="row"><span class="badge unpaired">new tag</span><span class="mono">${esc(t.mac)}</span></div>
    <div class="small muted">${esc(t.type)} · ${esc(t.board)} · heard by ${esc(t.ap_name || "?")} ${sigBars(t.signal, true)}</div>
    <label class="field">Code shown on the tag's screen
      <input class="input code" placeholder="xxxx-xxxx-xxxx-xxxx" autocomplete="off" spellcheck="false"></label>
    <div class="codestate"></div>
    ${isM3(t) ? `<label class="field">Model on the label <span class="muted small">(optional: the tag keeps it, write-once)</span>
      <input class="input code" data-model placeholder="EL075H3BRA" autocomplete="off" spellcheck="false" style="width:12em"
        value="${esc((t.model || {}).model || "")}"></label><div class="small muted" data-modeltext></div>` : ""}
    ${t.note ? `<div class="small" style="color:var(--poor)">${esc(t.note)}</div>` : ""}</div>`);
  const input = body.querySelector("input"), st = body.querySelector(".codestate");
  const mIn = body.querySelector("[data-model]"), mTx = body.querySelector("[data-modeltext]");
  if (mIn) {
    const upd = () => { mTx.textContent = mIn.value ? (decodeModel(mIn.value) || "not a model code like EL075H3BRA") : ""; };
    mIn.addEventListener("input", upd);
    upd();
  }
  current = modal({
    title: "A new tag wants to join", body, onClose: () => { current = null; setTimeout(checkPairPopup, 300); },
    buttons: [
      { text: "Not now" },
      { text: "Pair", cls: "go", id: "popPair", onClick: async (d, btn) => {
        btn.disabled = true;
        const model = mIn && mIn.value.trim();
        if (model && !decodeModel(model)) { toast("The model code looks like EL075H3BRA", "error"); btn.disabled = false; return; }
        try { await pairTag(t.mac, input.value, model || ""); d.close(); } catch (e) { toast(e.message, "error"); btn.disabled = false; }
      } },
    ],
  });
  const btn = current.querySelector("#popPair");
  btn.disabled = true;
  input.addEventListener("input", e => showCodeState(input, st, btn, e));
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !btn.disabled) btn.click(); });
  input.focus();
}
