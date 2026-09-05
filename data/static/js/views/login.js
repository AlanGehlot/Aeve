// views/login.js — the login gate. Three sign-in methods: Google (placeholder),
// email/password (fully local, PBKDF2-hashed, encrypted at rest — see auth.py),
// and enterprise SSO (placeholder). On success it calls onDone() to boot the
// app; the session is saved server-side so it persists across restarts.
//
// The screen is also the first thing shown inside the frameless desktop shell,
// so it carries its own window chrome: a drag strip across the top (picked up
// by app.js's document-level drag handler) and min/close traffic lights —
// without them the window could not be moved or closed before signing in.
import { icon } from "../icons.js";
import { esc } from "../store.js";
import { api } from "../api.js";

const GOOGLE_G = `<svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
  <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
  <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
  <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
  <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>
</svg>`;
const BUILDING = `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <rect x="4" y="3" width="16" height="18" rx="1.5"/>
  <path d="M9 7.5h1M14 7.5h1M9 11.5h1M14 11.5h1M9 15.5h1M14 15.5h1M10 21v-3h4v3"/></svg>`;
const EYE = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/></svg>`;
const EYE_OFF = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M3 3l18 18M10.6 5.9A10.7 10.7 0 0 1 12 5.5c6.5 0 10 6.5 10 6.5a17.6 17.6 0 0 1-3.1 3.9M6.4 6.6A17 17 0 0 0 2 12s3.5 6.5 10 6.5c1.4 0 2.7-.3 3.8-.8"/>
  <path d="M9.9 10.1a2.6 2.6 0 0 0 3.6 3.6"/></svg>`;

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

export function renderLogin(host, onDone) {
  let mode = "signin";                        // "signin" | "signup"
  let busy = false;                           // double-submit guard

  host.innerHTML = `
    <div class="login-wrap">
      <div class="login-chrome pywebview-drag-region" id="login-chrome" hidden>
        <div class="traffic login-traffic">
          <span class="tl min" data-lwin="min" title="Minimize"></span>
          <span class="tl max" data-lwin="max" title="Full screen"></span>
          <span class="tl close" data-lwin="close" title="Close"></span>
        </div>
      </div>
      <div class="login-card" id="login-card">
        <div class="login-brand"><div class="login-logo">A</div><h1>Aeve</h1></div>
        <p class="login-sub" id="login-sub">Sign in to continue</p>
        <div class="login-err" id="login-err" role="alert" hidden></div>
        <div class="login-note" id="login-note" hidden></div>

        <button class="login-oauth" id="login-google" type="button">${GOOGLE_G}<span>Continue with Google</span></button>
        <button class="login-oauth" id="login-ent" type="button">${BUILDING}<span>Enterprise SSO</span></button>

        <div class="login-or"><span>or</span></div>

        <form class="login-form" id="login-form" novalidate>
          <div class="login-field">
            <input class="input" id="login-email" type="email" placeholder="Email"
                   autocomplete="username" autocapitalize="none" spellcheck="false">
            <div class="field-hint" id="hint-email" hidden></div>
          </div>
          <div class="login-field">
            <div class="login-passwrap">
              <input class="input" id="login-pass" type="password" placeholder="Password"
                     autocomplete="current-password">
              <button class="login-eye" id="login-eye" type="button" tabindex="-1"
                      title="Show password" aria-label="Show password">${EYE}</button>
            </div>
            <div class="field-hint" id="hint-pass" hidden></div>
            <div class="field-hint caps" id="hint-caps" hidden>Caps Lock is on</div>
          </div>
          <div class="login-field" id="login-confirm-row" hidden>
            <input class="input" id="login-confirm" type="password"
                   placeholder="Confirm password" autocomplete="new-password">
            <div class="field-hint" id="hint-confirm" hidden></div>
          </div>
          <label class="login-remember">
            <input type="checkbox" id="login-remember" checked>
            <span>Remember this device</span>
          </label>
          <button class="login-submit" id="login-submit" type="submit"><span>Sign in</span></button>
        </form>

        <div class="login-toggle">
          <span id="login-toggle-text">New here?</span>
          <a href="#" id="login-toggle">Create an account</a>
        </div>
        <button class="login-skip" id="login-skip" type="button">Skip for now →</button>
        <div class="login-foot">${icon.key}<span id="login-enc">Encrypted &amp; stored on this device</span></div>
      </div>
    </div>`;

  const $ = (s) => host.querySelector(s);
  const card = $("#login-card");
  const errEl = $("#login-err");
  const noteEl = $("#login-note");
  const submit = $("#login-submit");
  const email = $("#login-email");
  const pass = $("#login-pass");
  const confirm = $("#login-confirm");

  // ---- window chrome (frameless desktop shell only) ------------------------
  const wireChrome = () => {
    if (!window.pywebview?.api) return;
    const chrome = $("#login-chrome");
    if (!chrome || !chrome.hidden) return;
    chrome.hidden = false;
    const call = (fn) => { try { window.pywebview.api[fn](); } catch {} };
    chrome.querySelector('[data-lwin="min"]').onclick = () => call("minimize");
    chrome.querySelector('[data-lwin="max"]').onclick = () => call("maximize");
    chrome.querySelector('[data-lwin="close"]').onclick = () => call("close");
  };
  wireChrome();
  window.addEventListener("pywebviewready", wireChrome, { once: true });

  // ---- messaging -----------------------------------------------------------
  const showErr = (m) => {
    noteEl.hidden = true;
    errEl.hidden = !m; errEl.textContent = m || "";
    if (m) {                                   // shake so the eye lands on it
      card.classList.remove("login-shake");
      void card.offsetWidth;
      card.classList.add("login-shake");
    }
  };
  const showNote = (m) => {                    // neutral info, not an error
    errEl.hidden = true;
    noteEl.hidden = !m; noteEl.textContent = m || "";
  };
  const fieldHint = (id, m) => {
    const el = $(id);
    el.hidden = !m; el.textContent = m || "";
  };
  const clearHints = () => {
    fieldHint("#hint-email", ""); fieldHint("#hint-pass", "");
    fieldHint("#hint-confirm", "");
    email.classList.remove("invalid"); pass.classList.remove("invalid");
    confirm.classList.remove("invalid");
  };

  // ---- busy state that survives icons --------------------------------------
  // The old code restored btn.textContent, which flattened the <svg> icons on
  // the OAuth buttons to plain text after one click. Save/restore innerHTML,
  // and capture it BEFORE any busy label is written.
  const run = async (btn, busyLabel, fn) => {
    if (busy) return;
    busy = true;
    showErr("");
    const saved = btn.innerHTML;
    btn.disabled = true; btn.classList.add("loading");
    if (busyLabel) btn.innerHTML = `<span class="spinner"></span><span>${esc(busyLabel)}</span>`;
    try {
      const r = await fn();
      if (r && r.ok) {
        card.classList.add("login-done");     // brief success fade, then boot
        setTimeout(onDone, 160);
        return;                                // keep the button busy till unmount
      }
      if (r && r.placeholder) showNote(r.error || "This sign-in method isn't configured yet.");
      else showErr((r && r.error) || "Something went wrong.");
    } catch (e) {
      showErr(e?.message || "Request failed — is the server running?");
    } finally {
      busy = false;
      btn.disabled = false; btn.classList.remove("loading");
      btn.innerHTML = saved;
    }
  };

  // ---- validation ----------------------------------------------------------
  const validate = () => {
    clearHints();
    let ok = true;
    const em = email.value.trim();
    if (!em) { fieldHint("#hint-email", "Enter your email."); email.classList.add("invalid"); ok = false; }
    else if (!EMAIL_RE.test(em)) { fieldHint("#hint-email", "That doesn't look like an email address."); email.classList.add("invalid"); ok = false; }
    if (!pass.value) { fieldHint("#hint-pass", "Enter your password."); pass.classList.add("invalid"); ok = false; }
    else if (mode === "signup" && pass.value.length < 8) {
      fieldHint("#hint-pass", "Use at least 8 characters."); pass.classList.add("invalid"); ok = false;
    }
    if (mode === "signup" && pass.value && confirm.value !== pass.value) {
      fieldHint("#hint-confirm", "Passwords don't match."); confirm.classList.add("invalid"); ok = false;
    }
    if (!ok) {
      card.classList.remove("login-shake"); void card.offsetWidth;
      card.classList.add("login-shake");
    }
    return ok;
  };
  // live-clear a field's error as soon as the user edits it
  [email, pass, confirm].forEach(el => el.addEventListener("input", () => {
    el.classList.remove("invalid");
    const map = { "login-email": "#hint-email", "login-pass": "#hint-pass", "login-confirm": "#hint-confirm" };
    fieldHint(map[el.id], "");
  }));

  // ---- show / hide password ------------------------------------------------
  const eye = $("#login-eye");
  eye.onclick = () => {
    const show = pass.type === "password";
    pass.type = show ? "text" : "password";
    eye.innerHTML = show ? EYE_OFF : EYE;
    eye.title = eye.ariaLabel = show ? "Hide password" : "Show password";
    pass.focus();
  };

  // ---- caps-lock hint ------------------------------------------------------
  const capsCheck = (e) => {
    const on = e.getModifierState && e.getModifierState("CapsLock");
    $("#hint-caps").hidden = !on;
  };
  pass.addEventListener("keydown", capsCheck);
  pass.addEventListener("keyup", capsCheck);
  pass.addEventListener("blur", () => { $("#hint-caps").hidden = true; });

  // ---- submit --------------------------------------------------------------
  $("#login-form").onsubmit = (e) => {
    e.preventDefault();
    if (busy || !validate()) return;
    const em = email.value.trim(), pw = pass.value;
    const remember = $("#login-remember").checked;
    run(submit,
        mode === "signup" ? "Creating account…" : "Signing in…",
        () => mode === "signup" ? api.authEmailSignup(em, pw, remember)
                                : api.authEmailLogin(em, pw, remember));
  };

  $("#login-google").onclick = (e) => run(e.currentTarget, null, () => api.authGoogle(null));
  $("#login-ent").onclick = (e) => run(e.currentTarget, null, () => api.authEnterprise(null));
  // Skip: enter the app without signing in. Nothing is persisted, so the login
  // screen returns on the next launch until a real session is created.
  $("#login-skip").onclick = () => { if (!busy) onDone(); };

  // ---- signin / signup toggle ----------------------------------------------
  const applyMode = () => {
    const up = mode === "signup";
    $("#login-sub").textContent = up ? "Create your account" : "Sign in to continue";
    submit.innerHTML = `<span>${up ? "Create account" : "Sign in"}</span>`;
    $("#login-toggle-text").textContent = up ? "Already have an account?" : "New here?";
    $("#login-toggle").textContent = up ? "Sign in" : "Create an account";
    $("#login-confirm-row").hidden = !up;
    confirm.value = "";
    pass.setAttribute("autocomplete", up ? "new-password" : "current-password");
    pass.setAttribute("placeholder", up ? "Password (8+ characters)" : "Password");
    showErr(""); showNote(""); clearHints();
  };
  $("#login-toggle").onclick = (e) => {
    e.preventDefault();
    if (busy) return;
    mode = mode === "signin" ? "signup" : "signin";
    applyMode();
    email.focus();
  };

  email.focus();

  // Reflect real encryption state, and on a fresh install start in "create
  // account" mode so the very first user isn't stuck at a sign-in with no users.
  api.authStatus().then((s) => {
    const enc = $("#login-enc");
    if (enc && s && s.encrypted_at_rest === false) {
      enc.textContent = "Stored on this device (install ‘cryptography’ to encrypt)";
    }
    if (s && s.has_users === false && mode === "signin") { mode = "signup"; applyMode(); email.focus(); }
  }).catch(() => {});
}
