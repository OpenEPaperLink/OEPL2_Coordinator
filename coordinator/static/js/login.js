// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
// The splash screen: logo on the left, login (or first-account setup) on the right.
import { post } from "./api.js";
import { $ } from "./util.js";

export function showLogin(setup, onDone) {
  const root = $("#login");
  root.hidden = false;
  $("#app").hidden = true;
  const form = $("#loginForm");
  $("#loginTitle").textContent = setup ? "Create the first account" : "Sign in";
  $("#loginLead").textContent = setup
    ? "No users yet. This account can add more users later, under Settings."
    : "OEPL2 coordinator: e-paper tags and access points.";
  $("#loginPass2Row").hidden = !setup;
  $("#loginBtn").textContent = setup ? "Create account and sign in" : "Sign in";
  $("#loginErr").textContent = "";
  $("#loginUser").focus();
  form.onsubmit = async e => {
    e.preventDefault();
    const user = $("#loginUser").value.trim(), password = $("#loginPass").value;
    if (setup && password !== $("#loginPass2").value) { $("#loginErr").textContent = "The passwords differ."; return; }
    $("#loginBtn").disabled = true;
    try {
      const r = await post(setup ? "/api/auth/setup" : "/api/auth/login", { user, password });
      $("#loginPass").value = ""; $("#loginPass2").value = "";
      root.hidden = true;
      onDone(r.user);
    } catch (err) {
      $("#loginErr").textContent = err.message;
    } finally {
      $("#loginBtn").disabled = false;
    }
  };
}
