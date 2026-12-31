// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Settings: quiet hours, users (add, remove, own password), API keys (create once-shown, revoke), about.
import { del, get, post, put } from "./api.js";
import { confirmDialog, formDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, esc, fromHTML, isExpert, setExpert, setHTML, toast, when } from "./util.js";

let users = [], keys = [], version = null, filled = false;

async function load() {
  try {
    [users, keys, version] = await Promise.all([get("/api/users"), get("/api/keys"), get("/api/version")]);
  } catch (e) { toast(e.message, "error"); }
  renderLists();
}

export function mount(el) {
  filled = false;
  el.innerHTML = `<div class="setgrid">
    <div class="panel"><header><h3>Quiet hours</h3><span id="qNow" class="small muted"></span></header>
      <form class="body stack" id="qForm">
        <p class="small muted" style="margin:0">In this window every tag checks in at most every <i>interval</i> seconds (capped at 30 min). Images and commands queued meanwhile wait for that check-in.</p>
        <label class="switch"><input type="checkbox" id="qOn"><span class="track"></span><span>Enabled</span></label>
        <div class="row"><label class="field">From<input class="input" id="qFrom" type="time" required></label>
          <label class="field">To<input class="input" id="qTo" type="time" required></label>
          <label class="field">Check-in interval<select class="input" id="qIv">${[300, 600, 900, 1200, 1800].map(v => `<option value="${v}">${v / 60} min</option>`).join("")}</select></label></div>
        <div class="row end"><button class="btn primary" type="submit">Save</button></div>
      </form></div>
    <div class="panel"><header><h3>Users</h3><span class="spacer"></span><button class="btn small" id="addUser">Add user</button><button class="btn small" id="myPw">Change my password</button></header>
      <div class="body flush" id="users"></div></div>
    <div class="panel"><header><h3>API keys</h3><span class="spacer"></span><button class="btn small" id="addKey">New key</button></header>
      <div class="body stack">
        <p class="small muted" style="margin:0">For scripts and integrations (e.g. Home Assistant): send <span class="mono">Authorization: Bearer &lt;key&gt;</span> with every request to <span class="mono">/api/…</span>. A key acts as the user who made it, and is shown only once.</p>
      </div><div class="body flush" id="keys"></div></div>
    <div class="panel"><header><h3>Firmware sources</h3><span class="spacer"></span><button class="btn small" id="fwCheck">Check now</button></header>
      <form class="body stack" id="fwForm">
        <p class="small muted" style="margin:0">Where to look for AP and tag firmware: a GitHub repository (its releases), a manifest <span class="mono">.json</span>
          or a <span class="mono">.bin</span> URL, one per line (https). Tag firmware is downloaded only for the boards in your network. Nothing installs by itself:
          a tag with newer firmware available shows an <b>Update</b> button.</p>
        <textarea class="input code" id="fwSrc" rows="3" placeholder="https://github.com/owner/repo" spellcheck="false"></textarea>
        <label class="switch"><input type="checkbox" id="fwAuto"><span class="track"></span><span>Check once a day</span></label>
        <div id="fwTagUrls"></div>
        <div class="small muted" id="fwLast"></div>
        <div class="row end"><button class="btn danger" type="button" id="fwRemoveAll" title="Delete every downloaded and uploaded firmware file (AP and tag)">Remove all firmware…</button><span class="spacer"></span><button class="btn primary" type="submit">Save</button></div>
      </form></div>
    <div class="panel"><header><h3>Tag firmware library</h3><span class="spacer"></span><button class="btn small" id="tfUp">Upload a .bin…</button><input type="file" id="tfFile" accept=".bin" hidden></header>
      <div class="body flush" id="tfList"></div></div>
    <div class="panel"><header><h3>Expert mode</h3><span class="small muted">this browser</span></header>
      <div class="body stack">
        <p class="small muted" style="margin:0">Shows the diagnostic tag commands (identify, scan for the best AP, reboot, redraw, change MAC, RF wake), the raw check-in and identify data on the tag page, and the access points' TX power, radio switch and link pause. Everyday use doesn't need them.</p>
        <label class="switch"><input type="checkbox" id="expertOn"><span class="track"></span><span>Show expert options</span></label>
      </div></div>
    <div class="panel"><header><h3>About</h3><span class="spacer"></span><a class="btn small" href="/api/debug-bundle" download title="Versions, APs, all tags, recent activity and log, keys removed: attach it to a bug report">Debug bundle</a></header><div class="body" id="about"></div></div>
  </div>`;
  $("#expertOn", el).checked = isExpert();
  $("#expertOn", el).addEventListener("change", e => setExpert(e.target.checked));
  $("#qForm", el).addEventListener("submit", async e => {
    e.preventDefault();
    try {
      await put("/api/settings", { quiet: { enabled: $("#qOn").checked, from: $("#qFrom").value, to: $("#qTo").value, interval: +$("#qIv").value } });
      toast("Quiet hours saved.");
      filled = false;
    } catch (err) { toast(err.message, "error"); }
  });
  get("/api/aps/firmware").then(lib => {
    $("#fwSrc").value = lib.sources.join("\n");
    if (lib.last_fetch) $("#fwLast").textContent = "Last checked " + when(lib.last_fetch.t);
  }).catch(() => {});
  const tagLib = () => get("/api/firmware/tag").then(lib => {
    $("#fwAuto").checked = lib.auto_check;
    const tagUrls = lib.tag_urls.filter(u => !u.in_sources);  // a URL that is a source already needs nothing
    setHTML($("#fwTagUrls"), tagUrls.length ? `<div class="small"><b>Suggested by your tags</b> (their own firmware URL). Fetching tells that server your address, so allow each domain once:</div>
      ${tagUrls.map(u => `<div class="row small"><span class="mono" style="flex:1;overflow-wrap:anywhere">${esc(u.url)}</span><span class="muted">${u.tags} tag(s)</span>
        <button type="button" class="btn small ${u.allowed ? "" : "primary"}" data-dom="${esc(u.domain)}" data-allow="${u.allowed ? 0 : 1}">${u.allowed ? "Stop allowing " : "Allow "}${esc(u.domain)}</button></div>`).join("")}` : "");
    const files = lib.files.filter(f => !f.error);
    setHTML($("#tfList"), files.length ? `<table class="table"><thead><tr><th>build</th><th>version</th><th>from</th><th></th></tr></thead><tbody>${files.map(f => `<tr>
        <td class="mono">${esc(f.build)} <span class="muted">${esc(f.chip)}</span></td><td class="mono">${esc(f.version_hex)}${f.blocked ? ` <span class="small" style="color:var(--poor)">${esc(f.blocked)}</span>` : ""}</td>
        <td class="small muted">${esc(f.source && f.source !== "upload" ? f.source.replace(/^https:\/\/(github\.com\/)?/, "") : "uploaded")}</td>
        <td style="text-align:right"><button type="button" class="btn small" data-tfdel="${esc(f.id)}" title="Remove from the library">×</button></td></tr>`).join("")}</tbody></table>`
      : `<p class="muted small" style="padding:0 16px">No tag firmware yet. It is downloaded from the sources for the boards in your network, or upload a file.</p>`);
  }).catch(() => {});
  tagLib();
  $("#fwAuto", el).addEventListener("change", e => put("/api/firmware/auto_check", { on: e.target.checked }).catch(err => toast(err.message, "error")));
  el.addEventListener("click", async e => {
    const dom = e.target.closest("[data-dom]"), rm = e.target.closest("[data-tfdel]");
    if (dom) {
      try { await put("/api/firmware/domains", { domain: dom.dataset.dom, allowed: dom.dataset.allow === "1" }); tagLib(); }
      catch (err) { toast(err.message, "error"); }
    } else if (rm) {
      try { await del("/api/firmware/tag/" + rm.dataset.tfdel); tagLib(); } catch (err) { toast(err.message, "error"); }
    }
  });
  $("#tfUp", el).addEventListener("click", () => $("#tfFile").click());
  $("#tfFile", el).addEventListener("change", async e => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const r = await post("/api/firmware/tag", fd);
      toast(`Added ${r.file.build} ${r.file.version.toString(16).padStart(4, "0").toUpperCase()}.`);
      tagLib();
    } catch (err) { toast(err.message, "error"); }
  });
  $("#fwForm", el).addEventListener("submit", async e => {
    e.preventDefault();
    try { await put("/api/aps/firmware/sources", { sources: $("#fwSrc").value.split("\n") }); toast("Firmware sources saved."); }
    catch (err) { toast(err.message, "error"); }
  });
  $("#fwRemoveAll", el).addEventListener("click", async () => {
    if (!await confirmDialog("Remove all firmware?", "Deletes every downloaded and uploaded firmware file, for APs and tags. Local builds stay, and so do the files an OEPL1 migration in progress still needs. The next check (now, or the daily one) downloads what your network needs again.", "Remove all")) return;
    try { const r = await del("/api/firmware"); toast(`Removed ${r.removed} file${r.removed === 1 ? "" : "s"}${r.kept ? `, kept ${r.kept} for a migration` : ""}.`); }
    catch (err) { toast(err.message, "error"); }
  });
  $("#fwCheck", el).addEventListener("click", async e => {
    e.target.disabled = true;
    try {
      await put("/api/aps/firmware/sources", { sources: $("#fwSrc").value.split("\n") });
      const r = await post("/api/aps/firmware/fetch");
      const errs = r.report.flatMap(x => x.errors);
      toast(r.report.reduce((n, x) => n + x.new.length, 0) + " new file(s)" + (errs.length ? "; " + errs.join("; ") : ""), errs.length ? "error" : "");
      $("#fwLast").textContent = "Last checked just now";
      tagLib();
    } catch (err) { toast(err.message, "error"); }
    e.target.disabled = false;
  });
  $("#addUser", el).addEventListener("click", async () => {
    const v = await formDialog("Add a user", [{ name: "name", label: "User name" }, { name: "password", label: "Password (8 characters or more)", type: "password" }],
      "Add", v => post("/api/users", v));
    if (v) { toast("User " + v.name + " added."); load(); }
  });
  $("#myPw", el).addEventListener("click", async () => {
    const v = await formDialog("Change your password", [{ name: "old", label: "Current password", type: "password" },
      { name: "new", label: "New password", type: "password" }, { name: "again", label: "New password again", type: "password" }], "Change",
      v => { if (v.new !== v.again) throw new Error("The new passwords differ."); return post("/api/users/me/password", { old: v.old, new: v.new }); });
    if (v) toast("Password changed. Your other sessions were signed out.");
  });
  $("#addKey", el).addEventListener("click", async () => {
    let made = null;
    const v = await formDialog("New API key", [{ name: "label", label: "What is it for?", placeholder: "home assistant" }], "Create",
      async v => { made = await post("/api/keys", { label: v.label }); });
    if (v && made) {
      modal({ title: "Your new API key", body: fromHTML(`<div class="stack"><p class="small" style="margin:0">Copy it now: it is not shown again.</p>
        <div class="keybox">${esc(made.key)}</div></div>`), buttons: [{ text: "Copy", cls: "", onClick: async () => {
          try { await navigator.clipboard.writeText(made.key); toast("Copied."); } catch (e) { toast("Select the key and copy it by hand.", "error"); }
        } }, { text: "Done", cls: "primary" }] });
      load();
    }
  });
  el.addEventListener("click", async e => {
    const u = e.target.closest("[data-deluser]");
    if (u) {
      const n = u.dataset.deluser;
      if (!(await confirmDialog("Remove user " + n + "?", "Their sessions end and their API keys stop working.", "Remove", true))) return;
      try { await del("/api/users/" + encodeURIComponent(n)); toast("Removed."); load(); } catch (err) { toast(err.message, "error"); }
    }
    const k = e.target.closest("[data-delkey]");
    if (k) {
      if (!(await confirmDialog("Revoke this key?", "Anything using it loses access at once.", "Revoke", true))) return;
      try { await del("/api/keys/" + k.dataset.delkey); toast("Revoked."); load(); } catch (err) { toast(err.message, "error"); }
    }
  });
  load();
}

function renderLists() {
  if (!$("#users")) return;
  setHTML($("#users"), `<table class="list"><thead><tr><th>User</th><th>Created</th><th>Last sign-in</th><th>Keys</th><th></th></tr></thead><tbody>${users.map(u => `<tr>
    <td data-l="User" class="nm">${esc(u.name)}${u.name === S.user ? ' <span class="badge plain">you</span>' : ""}</td>
    <td data-l="Created" class="small">${esc(when(u.created))}${u.created_by ? `<div class="muted">by ${esc(u.created_by)}</div>` : ""}</td>
    <td data-l="Last sign-in" class="small">${esc(when(u.last_login))}</td><td data-l="Keys">${u.keys}</td>
    <td>${users.length > 1 ? `<button class="btn small danger" data-deluser="${esc(u.name)}">Remove</button>` : ""}</td></tr>`).join("")}</tbody></table>`);
  setHTML($("#keys"), keys.length ? `<table class="list"><thead><tr><th>Label</th><th>Key</th><th>User</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>${keys.map(k => `<tr>
    <td data-l="Label" class="nm">${esc(k.label || "–")}</td><td data-l="Key" class="mono">${esc(k.prefix)}…</td><td data-l="User">${esc(k.user)}</td>
    <td data-l="Created" class="small">${esc(when(k.created))}</td><td data-l="Last used" class="small">${esc(when(k.last_used))}</td>
    <td><button class="btn small danger" data-delkey="${esc(k.id)}">Revoke</button></td></tr>`).join("")}</tbody></table>` : `<div class="empty">No API keys.</div>`);
  if (version) setHTML($("#about"), `<dl class="kv"><dt>coordinator</dt><dd>${esc(version.version)}</dd><dt>API</dt><dd>v${esc(version.api)} (docs/api.md)</dd>
    <dt>protocol</dt><dd>v${esc(version.protocol)}</dd><dt>network id</dt><dd>${esc(version.network)}</dd>
    <dt>event stream</dt><dd>${S.live ? "connected" : "not connected"}</dd></dl>`);
}

export function update(ctx, what) {
  const q = S.quiet;
  if (!q || !$("#qForm")) return;
  $("#qNow").textContent = q.active ? "active now" : "";
  if (!filled) {  // fill the form once (and after saving): live updates don't overwrite what is being edited
    filled = true;
    $("#qOn").checked = q.enabled;
    $("#qFrom").value = q.from;
    $("#qTo").value = q.to;
    const iv = $("#qIv");
    if (![...iv.options].some(o => +o.value === q.interval)) iv.add(new Option(q.interval + " s", q.interval));
    iv.value = q.interval;
  }
  if (what === "conn") renderLists();
}
