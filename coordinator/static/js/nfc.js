// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// NFC content for tags with an NFC chip (NTAG I2C): build NDEF records (URL, text, contact, Wi-Fi, phone, e-mail,
// SMS, location, Android app), check the size live, queue it. The tag writes it into its chip and verifies it.
import { post } from "./api.js";
import { modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, debounce, esc, fromHTML, tagName, toast } from "./util.js";

const KINDS = {
  url: { label: "Web link", fields: [["url", "URL", "https://example.com"]] },
  text: { label: "Text", fields: [["text", "Text", "Meeting room 2", "area"], ["lang", "Language code", "en"]] },
  contact: { label: "Contact card", fields: [["name", "Name", "Ann Example"], ["org", "Organisation", ""], ["title", "Title", ""],
    ["phone", "Phone", "+31 6 12345678"], ["email", "E-mail", "ann@example.com"], ["url", "Website", ""], ["address", "Address", ""], ["note", "Note", "", "area"]] },
  wifi: { label: "Wi-Fi network", fields: [["ssid", "Network name (SSID)", ""], ["password", "Password", "", "password"],
    ["auth", "Security", "wpa2", "select:wpa2=WPA2,wpa3=WPA3,wpa=WPA,open=Open (no password)"]] },
  phone: { label: "Phone call", fields: [["number", "Number", "+31 20 1234567"]] },
  email: { label: "E-mail", fields: [["to", "To", "info@example.com"], ["subject", "Subject", ""], ["body", "Message", "", "area"]] },
  sms: { label: "Text message (SMS)", fields: [["number", "Number", ""], ["body", "Message", "", "area"]] },
  geo: { label: "Location", fields: [["lat", "Latitude", "52.3731"], ["lon", "Longitude", "4.8922"], ["label", "Label", ""]] },
  app: { label: "Android app", fields: [["package", "Package name", "com.example.app"]] },
};

function fieldHTML(i, [name, label, ph, kind]) {
  const id = `n${i}_${name}`;
  if (kind && kind.startsWith("select:")) {
    const opts = kind.slice(7).split(",").map(o => o.split("="));
    return `<label class="field">${esc(label)}<select class="input" data-f="${name}" id="${id}">${opts.map(([v, t]) => `<option value="${v}">${esc(t)}</option>`).join("")}</select></label>`;
  }
  if (kind === "area") return `<label class="field">${esc(label)}<textarea class="input" rows="2" data-f="${name}" id="${id}" placeholder="${esc(ph)}"></textarea></label>`;
  return `<label class="field">${esc(label)}<input class="input" data-f="${name}" id="${id}" type="${kind === "password" ? "password" : "text"}" placeholder="${esc(ph)}" autocomplete="off" spellcheck="false"></label>`;
}

function recordHTML(i, kind) {
  return `<div class="panel nfcrec" data-i="${i}" data-kind="${kind}" style="padding:10px">
    <div class="row"><b>${esc(KINDS[kind].label)}</b><span class="spacer"></span><button class="btn small" type="button" data-rm>Remove</button></div>
    <div class="stack" style="margin-top:6px">${KINDS[kind].fields.map(f => fieldHTML(i, f)).join("")}</div></div>`;
}

function collect(d) {
  return [...d.querySelectorAll(".nfcrec")].map(r => {
    const rec = { kind: r.dataset.kind };
    r.querySelectorAll("[data-f]").forEach(e => { if (e.value.trim()) rec[e.dataset.f] = e.value.trim(); });
    return rec;
  });
}

export function openNfc(mac) {
  const t = S.tags.get(mac);
  const n = t.nfc_info || {};
  const last = n.last;
  const body = fromHTML(`<div class="stack">
    <p class="small muted" style="margin:0">${esc(n.chip || "NFC chip")}, ${n.ndef_bytes || 864} bytes for content. A phone that taps the tag acts on the first record;
      the tag writes the content into its chip at its next check-in and reads it back to verify.${last ? `<br>Now on the chip: <b>${esc(last.summary || "?")}</b> (${last.ok ? "verified" : "write failed"})` : ""}</p>
    <div class="row"><label class="field" style="flex:1">Add a record<select class="input" id="nKind">${Object.entries(KINDS).map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join("")}</select></label>
      <button class="btn" id="nAdd" type="button">Add</button></div>
    <form class="stack" id="nRecs" onsubmit="return false"></form>
    <div class="small" id="nSize"></div></div>`);
  let count = 0;
  const d = modal({
    title: "NFC content for " + tagName(t), body, wide: true,
    buttons: [{ text: "Cancel" }, { text: "Write to tag", cls: "primary", id: "nGo", onClick: async (dd, btn) => {
      btn.disabled = true;
      try {
        const r = await post(`/api/tags/${mac}/nfc`, { records: collect(dd) });
        toast(`NFC content queued (${r.bytes} bytes): ${r.summary}`);
        dd.close();
      } catch (e) { toast(e.message, "error"); btn.disabled = false; }
    } }],
  });
  const size = $("#nSize", d), go = $("#nGo", d);
  const check = debounce(async () => {
    try {
      const r = await post(`/api/tags/${mac}/nfc/preview`, { records: collect(d) });
      if (r.error) throw new Error(r.error);
      size.innerHTML = `${r.bytes} of ${r.capacity} bytes` + (r.fits ? "" : ` <b style="color:var(--bad)">: too large for this chip</b>`);
      size.style.color = "";
      go.disabled = !r.fits;
    } catch (e) { size.textContent = e.message; size.style.color = "var(--poor)"; go.disabled = true; }
  }, 300);
  const add = kind => {
    $("#nRecs", d).appendChild(fromHTML(recordHTML(count++, kind)));
    check();
  };
  $("#nAdd", d).addEventListener("click", () => add($("#nKind", d).value));
  $("#nRecs", d).addEventListener("click", e => { if (e.target.closest("[data-rm]")) { e.target.closest(".nfcrec").remove(); check(); } });
  $("#nRecs", d).addEventListener("input", check);
  $("#nRecs", d).addEventListener("change", check);
  add("url");
}
