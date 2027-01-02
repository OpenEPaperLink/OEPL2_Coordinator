// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// App entry: login gate, shell (navigation, search, connection state), hash router, live updates.
import { get, post, setAuthLost } from "./api.js";
import { S, changed, connect, disconnect, onChange } from "./store.js";
import { $, esc, icon, tickAgo } from "./util.js";
import { showLogin } from "./login.js";
import { checkPairPopup } from "./pairing.js";
import { updateDrawer } from "./tagdetail.js";
import { updateApDrawer } from "./apdetail.js";
import * as dashboard from "./view-dashboard.js";
import * as tags from "./view-tags.js";
import * as aps from "./view-aps.js";
import * as activity from "./view-activity.js";
import * as settings from "./view-settings.js";

const VIEWS = { dashboard, tags, aps, activity, settings };
const NAV = [["dashboard", "Dashboard", "dash"], ["aps", "Access points", "ap"], ["tags", "Tags", "tag"],
             ["activity", "Activity", "act"], ["settings", "Settings", "cog"]];
export const ctx = { q: "", params: new URLSearchParams(), view: null, go };
// the search box filters the page it is on; each page keeps its own search (switching pages doesn't carry it over)
const SEARCHABLE = { tags: "Search tags by name, MAC, type or AP", aps: "Search access points by name, MAC, path or chip",
  activity: "Search activity" };
const qBy = {};

export function go(name, params) {
  const qs = params ? "?" + new URLSearchParams(params).toString() : "";
  const h = "#/" + name + qs;
  if (location.hash === h) route(); else location.hash = h;
}

function parseHash() {
  const h = location.hash.replace(/^#\/?/, "");
  const i = h.indexOf("?");
  const path = i < 0 ? h : h.slice(0, i);
  return { name: path.split("/")[0] || "dashboard", params: new URLSearchParams(i < 0 ? "" : h.slice(i + 1)) };
}

function route() {
  const r = parseHash();
  const name = VIEWS[r.name] ? r.name : "dashboard";
  const v = VIEWS[name];
  ctx.params = r.params;
  if (ctx.view !== name) {
    const search = $("#search");
    if (SEARCHABLE[ctx.view]) qBy[ctx.view] = search.value;
    search.value = qBy[name] || "";
    ctx.q = search.value.trim().toLowerCase();
    search.placeholder = SEARCHABLE[name] || SEARCHABLE.tags;
    ctx.view = name;
    // a fresh element for each page: listeners a page adds to it don't outlive the page (they piled up: one
    // click on Revoke in Settings opened one dialog per visit)
    const old = $("#content"), el = old.cloneNode(false);
    old.replaceWith(el);
    v.mount(el, ctx);
    window.scrollTo(0, 0);
  }
  $("#pageTitle").textContent = NAV.find(n => n[0] === name)[1];
  $("#app").classList.remove("navopen");
  renderNav();
  v.update(ctx, "all");
}

function renderNav() {
  const s = S.summary;
  const counts = {
    tags: s ? `<span class="count">${s.tags_total}</span>` : "",
    aps: s ? `<span class="count">${s.aps_total}</span>` : "",
    dashboard: s && s.alerts.length ? `<span class="count alert">${s.alerts.length}</span>` : "",
  };
  const html = NAV.map(([id, label, ic]) =>
    `<li><a href="#/${id}" class="${ctx.view === id ? "active" : ""}">${icon(ic)}<span>${esc(label)}</span>${counts[id] || ""}</a></li>`).join("");
  const ul = $("#navlist");
  if (ul._h !== html) { ul.innerHTML = html; ul._h = html; }
}

function renderConn() {
  const c = $("#conn");
  c.classList.toggle("live", S.live);
  c.querySelector("span").textContent = S.live ? "live" : "reconnecting…";
}

let started = false;
function startApp(user) {
  S.user = user;
  $("#login").hidden = true;
  $("#app").hidden = false;
  $("#whoami").textContent = user;
  connect();
  if (!started) {
    started = true;
    onChange(what => {
      renderConn();
      renderNav();
      const v = VIEWS[ctx.view];
      if (v) v.update(ctx, what);
      updateDrawer();
      updateApDrawer();
      checkPairPopup();
    });
    setInterval(() => tickAgo(document), 1000);
    window.addEventListener("hashchange", route);
  }
  route();
}

function loginAgain() {
  if (!$("#login").hidden) return;
  disconnect();
  showLogin(false, startApp);
}

async function init() {
  $("#burger").innerHTML = icon("menu");
  $("#searchIcon").outerHTML = icon("search");
  $("#burger").addEventListener("click", () => $("#app").classList.toggle("navopen"));
  $("#scrim").addEventListener("click", () => $("#app").classList.remove("navopen"));
  $("#logout").addEventListener("click", async () => {
    try { await post("/api/auth/logout"); } catch (e) { /* gone anyway */ }
    disconnect();
    S.user = null;
    showLogin(false, startApp);
  });
  const search = $("#search");
  // on a page without its own search (the dashboard): wait for a pause (or Enter), then open the page that has
  // matches, tags first (a first letter used to jump to Tags at once, where an AP's name finds nothing)
  let pending = null;
  const elsewhere = () => {
    clearTimeout(pending);
    const q = search.value.trim().toLowerCase();
    if (!q || SEARCHABLE[ctx.view]) return;
    const apHit = [...S.aps.values()].some(a => [a.name, a.mac, a.path, a.chip].some(v => v && String(v).toLowerCase().includes(q)));
    const page = !tags.matchesAny(q) && apHit ? "aps" : "tags";
    qBy[page] = search.value;
    go(page);
  };
  search.addEventListener("input", () => {
    ctx.q = search.value.trim().toLowerCase();
    if (!SEARCHABLE[ctx.view]) { clearTimeout(pending); pending = setTimeout(elsewhere, 700); }
    else VIEWS[ctx.view].update(ctx, "search");
  });
  search.addEventListener("keydown", e => { if (e.key === "Enter" && !SEARCHABLE[ctx.view]) elsewhere(); });
  search.addEventListener("keydown", e => { if (e.key === "Escape") { search.value = ""; search.dispatchEvent(new Event("input")); } });
  setAuthLost(loginAgain);
  let st;
  try { st = await get("/api/auth/status"); } catch (e) { st = { setup_needed: false, user: null }; }
  if (st.user) startApp(st.user);
  else showLogin(st.setup_needed, startApp);
}

init();
