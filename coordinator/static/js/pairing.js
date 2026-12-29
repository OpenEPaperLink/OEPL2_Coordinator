// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// While the pairing window is open, a tag that asks to join pops up in the middle of the screen for its code.
import { post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { esc, fromHTML, showCodeState, sigBars, toast } from "./util.js";

const dismissed = new Set();
let current = null;

export async function pairTag(mac, code) {
  await post(`/api/tags/${mac}/code`, { code });
  toast("Code sent: the tag confirms within a few seconds.");
}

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
    ${t.note ? `<div class="small" style="color:var(--poor)">${esc(t.note)}</div>` : ""}</div>`);
  const input = body.querySelector("input"), st = body.querySelector(".codestate");
  current = modal({
    title: "A new tag wants to join", body, onClose: () => { current = null; setTimeout(checkPairPopup, 300); },
    buttons: [
      { text: "Not now" },
      { text: "Pair", cls: "go", id: "popPair", onClick: async (d, btn) => {
        btn.disabled = true;
        try { await pairTag(t.mac, input.value); d.close(); } catch (e) { toast(e.message, "error"); btn.disabled = false; }
      } },
    ],
  });
  const btn = current.querySelector("#popPair");
  btn.disabled = true;
  input.addEventListener("input", e => showCodeState(input, st, btn, e));
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !btn.disabled) btn.click(); });
  input.focus();
}
