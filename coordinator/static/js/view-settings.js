// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// Settings: quiet hours, users (add, remove, own password), API keys (create once-shown, revoke), about.
import { api, del, get, post, put } from "./api.js";
import { confirmDialog, formDialog, modal } from "./dialogs.js";
import { S } from "./store.js";
import { $, esc, fromHTML, icon, isExpert, setExpert, setHTML, toast, when } from "./util.js";

let users = [], keys = [], version = null, filled = false;

async function load() {
  try {
    [users, keys, version] = await Promise.all([get("/api/users"), get("/api/keys"), get("/api/version")]);
    await rightsList().catch(() => null);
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
        <p class="small muted" style="margin:0">For scripts and integrations (e.g. Home Assistant): send <span class="mono">Authorization: Bearer &lt;key&gt;</span> with every request to <span class="mono">/api/…</span>. A key acts as the user who made it, with the access you give it, and is shown only once.</p>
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
    <div class="panel"><header><h3>Tag firmware library</h3><span class="spacer"></span><button class="btn small" id="tfClean" title="Clean up: keep the newest version of each build (and the newest from the release sources); delete the older ones" aria-label="Clean up old versions">${icon("trash")}</button><button class="btn small" id="tfUp">Upload a .bin…</button><input type="file" id="tfFile" accept=".bin" hidden></header>
      <div class="body flush" id="tfList"></div></div>
    <div class="panel"><header><h3>Backup</h3></header>
      <div class="body stack">
        <p class="small muted" style="margin:0">One file with everything needed to bring this coordinator back, or to move it to another computer: the tags and
          their keys, the access points and their link keys, users and API keys, settings, and the pictures on the tags. It is encrypted with a password you
          choose: without it, nobody can open it (and neither can you). Firmware is not in it; the release sources fetch it again.</p>
        <div class="row"><button class="btn primary" id="bkOut">${icon("download")}Download a backup…</button>
          <button class="btn" id="bkIn">${icon("upload")}Restore…</button><input type="file" id="bkFile" accept=".oepl2backup" hidden></div>
      </div></div>
    <div class="panel"><header><h3>OEPL1 compatibility</h3></header>
      <div class="body stack">
        <p class="small muted" style="margin:0">For networks that still have, or had, OpenEPaperLink (OEPL1) tags and access points: the <i>Show OEPL1 tags</i>
          switch and the OEPL1 tag migration on the Tags page; the search for OEPL1 access points, their move to OEPL2 and the OEPL1 tags heard on the
          Access points page. Off: all of that is hidden, the APs don't answer OEPL1 tags, and the coordinator doesn't look for OEPL1 access points.</p>
        <label class="switch"><input type="checkbox" id="compatOn"><span class="track"></span><span>Enable OEPL1 compatibility</span></label>
      </div></div>
    <div class="panel"><header><h3>Expert mode</h3><span class="small muted">this browser</span></header>
      <div class="body stack">
        <p class="small muted" style="margin:0">Shows the diagnostic tag commands (identify, scan for the best AP, reboot, redraw, change MAC, RF wake), the raw check-in and identify data on the tag page, and the access points' TX power, radio switch and link pause. Everyday use doesn't need them.</p>
        <label class="switch"><input type="checkbox" id="expertOn"><span class="track"></span><span>Show expert options</span></label>
      </div></div>
    <div class="panel"><header><h3>About</h3><span class="spacer"></span><a class="btn small" href="/api/debug-bundle" download title="Versions, APs, all tags, recent activity and log, keys removed: attach it to a bug report">Debug bundle</a></header><div class="body" id="about"></div></div>
  </div>`;
  $("#bkOut", el).addEventListener("click", backupOut);
  $("#bkIn", el).addEventListener("click", () => $("#bkFile").click());
  $("#bkFile", el).addEventListener("change", e => { const f = e.target.files[0]; e.target.value = ""; if (f) backupIn(f); });
  $("#expertOn", el).checked = isExpert();
  $("#compatOn", el).checked = S.oepl1Compat !== false;
  $("#compatOn", el).addEventListener("change", async e => {
    try { const r = await put("/api/settings", { oepl1_compat: e.target.checked }); S.oepl1Compat = r.oepl1_compat; toast(r.oepl1_compat ? "OEPL1 compatibility on." : "OEPL1 compatibility off."); }
    catch (err) { toast(err.message, "error"); e.target.checked = S.oepl1Compat !== false; }
  });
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
  $("#tfClean", el).addEventListener("click", async () => {
    try {
      const r = await post("/api/firmware/tag/cleanup");
      toast(r.removed.length ? `Removed ${r.removed.length} older version${r.removed.length === 1 ? "" : "s"}.` : "Nothing to clean up: only the newest of each build is here.");
      tagLib();
    } catch (err) { toast(err.message, "error"); }
  });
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
    const made = await newKeyDialog();
    if (made) {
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

// ---- backups (coordinator backup.py)
function backupOut() {
  const body = fromHTML(`<div class="stack">
    <p class="small" style="margin:0">The backup holds every tag's and access point's key: keep it, and its password, somewhere safe.
      The password can't be recovered.</p>
    <label class="field">Password (8 characters or more)<input class="input" type="password" id="bkPw" autocomplete="new-password"></label>
    <label class="field">The same password again<input class="input" type="password" id="bkPw2" autocomplete="new-password"></label></div>`);
  modal({ title: "Download a backup", body, buttons: [{ text: "Cancel" }, { text: "Download", cls: "primary", onClick: async (d, btn) => {
    const pw = $("#bkPw", body).value;
    if (pw.length < 8) { toast("The password needs 8 characters or more.", "error"); return; }
    if (pw !== $("#bkPw2", body).value) { toast("The passwords differ.", "error"); return; }
    btn.disabled = true;
    btn.textContent = "Encrypting…";
    try {
      const r = await api("/api/backup/export", { method: "POST", body: { password: pw }, raw: true });
      const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [, "oepl2.oepl2backup"])[1];
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      toast("Backup downloaded: " + name);
      d.close();
    } catch (err) { toast(err.message, "error"); btn.disabled = false; btn.textContent = "Download"; }
  } }] });
}

function backupIn(file) {
  const body = fromHTML(`<div class="stack">
    <p class="small" style="margin:0"><b>${esc(file.name)}</b></p>
    <label class="field">Its password<input class="input" type="password" id="bkPw" autocomplete="off"></label>
    <div id="bkWhat" class="small"></div></div>`);
  let checked = false;
  const form = () => { const fd = new FormData(); fd.append("password", $("#bkPw", body).value); fd.append("file", file); return fd; };
  modal({ title: "Restore a backup", body, buttons: [{ text: "Cancel" }, { text: "Open", cls: "primary", onClick: async (d, btn) => {
    btn.disabled = true;
    try {
      if (!checked) {
        const r = await api("/api/backup/inspect", { method: "POST", body: form() });
        const b = r.backup;
        $("#bkWhat", body).innerHTML = `<dl class="kv"><dt>made</dt><dd>${esc(when(b.created))}, coordinator ${esc(b.coordinator || "?")}</dd>
          <dt>network</dt><dd>${esc(b.network)}${b.network === r.current_network ? " (this network)" : " <b>(another network than this one)</b>"}</dd>
          <dt>holds</dt><dd>${b.tags} tags, ${b.aps} access points, ${b.users} users, ${b.images} pictures</dd></dl>
          <p style="margin:8px 0 0;color:var(--bad)"><b>Everything here is replaced by the backup:</b> tags, access points, users, API keys and
          settings, including what changed since it was made. The coordinator restarts; you sign in with the backup's users.
          (What is here now is kept in the data folder, in <span class="mono">pre-restore-…</span>.)</p>`;
        checked = true;
        $("#bkPw", body).disabled = true;
        btn.textContent = "Restore and restart";
        btn.className = "btn danger solid";
        btn.disabled = false;
        return;
      }
      await api("/api/backup/restore", { method: "POST", body: form() });
      btn.textContent = "Restarting…";
      $("#bkWhat", body).insertAdjacentHTML("beforeend", `<p class="small muted">Restored. Waiting for the coordinator to come back…</p>`);
      // (it answers again after a few seconds; the Windows service starts it again after about 10)
      const t0 = Date.now();
      await new Promise(r => setTimeout(r, 3000));
      while (Date.now() - t0 < 90000) {
        try { const s = await fetch("/api/auth/status"); if (s.ok) break; } catch (_) { /* not yet */ }
        await new Promise(r => setTimeout(r, 1500));
      }
      location.reload();
    } catch (err) { toast(err.message, "error"); btn.disabled = false; }
  } }] });
}

// ---- API keys: what a new key may do
let rightsInfo = null;
async function rightsList() { return rightsInfo || (rightsInfo = await get("/api/keys/rights")); }

function accessText(rights) {
  if (rights == null) return "full access";
  if (!rights.length) return `<span class="muted">nothing</span>`;
  const p = rightsInfo && rightsInfo.presets.find(x => x.rights && x.rights.length === rights.length && x.rights.every(r => rights.includes(r)));
  if (p) return esc(p.label);
  const label = id => ((rightsInfo && rightsInfo.rights.find(r => r.id === id)) || { label: id }).label;
  return rights.map(r => `<span title="${esc(label(r))}" class="badge plain">${esc(r)}</span>`).join(" ");
}

async function newKeyDialog() {
  const info = await rightsList();
  const groups = [...new Set(info.rights.map(r => r.group))];
  const body = fromHTML(`<div class="stack">
    <label class="field">What is it for?<input class="input" id="kLabel" placeholder="picture frame in the hall" maxlength="60"></label>
    <label class="field">It may<select class="input" id="kPreset">${info.presets.map(p => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join("")}<option value="custom">Choose…</option></select></label>
    <div id="kRights" class="rights">${groups.map(g => `<fieldset><legend>${esc(g)}</legend>${info.rights.filter(r => r.group === g).map(r =>
      `<label class="check small"><input type="checkbox" value="${esc(r.id)}"> ${esc(r.label)}</label>`).join("")}</fieldset>`).join("")}
      <p class="small muted" style="margin:0">Users, API keys and passwords always need full access.</p></div></div>`);
  const sel = $("#kPreset", body), boxes = [...body.querySelectorAll("#kRights input")];
  const show = () => {
    const p = info.presets.find(x => x.id === sel.value);
    if (p) boxes.forEach(b => { b.checked = p.rights == null || p.rights.includes(b.value); b.disabled = true; });
    else boxes.forEach(b => { b.disabled = false; });
  };
  sel.addEventListener("change", show);
  show();
  return new Promise(resolve => {
    let made = null;
    modal({ title: "New API key", body, onClose: () => resolve(made), buttons: [{ text: "Cancel" }, { text: "Create", cls: "primary", onClick: async (d, btn) => {
      const p = info.presets.find(x => x.id === sel.value);
      const rights = p ? p.rights : boxes.filter(b => b.checked).map(b => b.value);
      if (rights && !rights.length) { toast("Tick at least one right.", "error"); return; }
      btn.disabled = true;
      try { made = await post("/api/keys", { label: $("#kLabel", body).value, rights }); d.close(); }
      catch (err) { toast(err.message, "error"); btn.disabled = false; }
    } }] });
  });
}

function renderLists() {
  if (!$("#users")) return;
  setHTML($("#users"), `<table class="list"><thead><tr><th>User</th><th>Created</th><th>Last sign-in</th><th>Keys</th><th></th></tr></thead><tbody>${users.map(u => `<tr>
    <td data-l="User" class="nm">${esc(u.name)}${u.name === S.user ? ' <span class="badge plain">you</span>' : ""}</td>
    <td data-l="Created" class="small">${esc(when(u.created))}${u.created_by ? `<div class="muted">by ${esc(u.created_by)}</div>` : ""}</td>
    <td data-l="Last sign-in" class="small">${esc(when(u.last_login))}</td><td data-l="Keys">${u.keys}</td>
    <td>${users.length > 1 ? `<button class="btn small danger" data-deluser="${esc(u.name)}">Remove</button>` : ""}</td></tr>`).join("")}</tbody></table>`);
  setHTML($("#keys"), keys.length ? `<table class="list"><thead><tr><th>Label</th><th>Access</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>${keys.map(k => `<tr>
    <td data-l="Label" class="nm">${esc(k.label || "–")}<div class="mono muted">${esc(k.prefix)}… · ${esc(k.user)}</div></td>
    <td data-l="Access" class="small">${accessText(k.rights)}</td>
    <td data-l="Created" class="small">${esc(when(k.created))}</td><td data-l="Last used" class="small">${esc(when(k.last_used))}</td>
    <td><button class="btn small danger" data-delkey="${esc(k.id)}">Revoke</button></td></tr>`).join("")}</tbody></table>` : `<div class="empty">No API keys.</div>`);
  if (version) setHTML($("#about"), `<dl class="kv"><dt>coordinator</dt><dd>${esc(version.version)}</dd><dt>API</dt><dd>v${esc(version.api)} (docs/api.md)</dd>
    <dt>protocol</dt><dd>v${esc(version.protocol)}</dd><dt>network id</dt><dd>${esc(version.network)}</dd>
    <dt>event stream</dt><dd>${S.live ? "connected" : "not connected"}</dd></dl>`);
}

export function update(ctx, what) {
  const co = $("#compatOn");
  if (co && document.activeElement !== co) co.checked = S.oepl1Compat !== false;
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
