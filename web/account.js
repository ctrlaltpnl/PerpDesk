// Perp Desk web: accounts (email + password, kept by Supabase).
// Signed in, the wallet list (names, pictures, favorites, name colors, muted wallets, settings) is saved to the account
// and comes back on any device. As a guest it stays in this browser only.
// It's on when the site is built with a Supabase project (web/build.mjs writes /config.js); without one everyone is a guest.
(() => {
  "use strict";
  const CFG = window.PD_SUPABASE || {};
  if (!CFG.url || !CFG.key || /chart/.test(location.pathname)) return;
  const BASE = CFG.url.replace(/\/+$/, ""), TABLE = "perp_desk_data";
  const SESSION = "pd.session", GUEST = "pd.guest", SYNC = "pd.sync";

  // Guest mode can be locked with an admin password (set with web/set-guest-password.mjs). The site only holds a
  // salted PBKDF2 hash of it. With no server this is a soft gate: guests only ever use this browser's own storage.
  const LOCK = CFG.guest && CFG.guest.hash ? CFG.guest : null;
  const guestMark = () => (LOCK ? "v-" + LOCK.hash.slice(0, 16) : "1");     // a new password locks everyone out again
  const guestOk = () => { const g = localStorage.getItem(GUEST); return !!g && (!LOCK || g === guestMark()); };
  async function guestPasswordOk(pw) {
    const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
    const salt = new Uint8Array(LOCK.salt.match(/../g).map(h => parseInt(h, 16)));
    const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(pw), "PBKDF2", false, ["deriveBits"]);
    const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: LOCK.iter }, key, 256);
    return hex(bits) === LOCK.hash;
  }
  const now = () => Math.floor(Date.now() / 1000);
  const load = k => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };
  const save = (k, v) => (v == null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)));
  const meta = () => load(SYNC) || {};
  const domReady = new Promise(r => (document.readyState === "loading" ? addEventListener("DOMContentLoaded", r) : r()));
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let session = load(SESSION), engine = null, pushT = null, pushing = Promise.resolve(), seq = 0;
  let saveState = { s: "", at: 0, err: "" }, started = false;

  // ---------- Supabase ----------
  async function call(path, { method = "GET", body, auth = false, headers = {} } = {}) {
    const h = { apikey: CFG.key, "Content-Type": "application/json", ...headers };
    if (auth) h.Authorization = "Bearer " + (await token());
    let r;
    try { r = await fetch(BASE + path, { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body) }); }
    catch { throw new Error("No connection to the account server. Check your internet and try again."); }
    const text = await r.text();
    let j = null;
    try { j = text ? JSON.parse(text) : null; } catch {}
    if (!r.ok) throw Object.assign(new Error(friendly(j, r.status)), { status: r.status });
    return j;
  }
  function friendly(j, status) {
    const m = String((j && (j.msg || j.error_description || j.message || j.error)) || ""), code = String((j && (j.error_code || j.code)) || "");
    const both = m + " " + code;
    if (/invalid login credentials|invalid_credentials|invalid_grant/i.test(both)) return "That email and password don't match. Check them, or reset your password.";
    if (/email not confirmed|email_not_confirmed/i.test(both)) return "Confirm your email first: open the link we sent you, then log in.";
    if (/already registered|user_already_exists|email_exists/i.test(both)) return "There's already an account with that email. Log in instead.";
    if (status === 429 || /rate limit/i.test(both)) return "Too many tries. Wait a minute, then try again.";
    if (status === 413) return "Your wallet list is too big to save (too many large pictures). Remove a few pictures and try again.";
    return m || `The account server answered ${status}. Try again in a moment.`;
  }

  function keep(s) {
    const md = s.user.user_metadata || {};
    session = { access_token: s.access_token, refresh_token: s.refresh_token,
      expires_at: s.expires_at || now() + (s.expires_in || 3600),
      user: { id: s.user.id, email: s.user.email || md.full_name || md.name || md.user_name || "your account" } };
    save(SESSION, session);
  }

  // Google / Discord sign-in: a button shows only for the ones switched on in Supabase.
  const PROVIDERS = [["google", "Google"], ["discord", "Discord"]];
  let enabled = null;
  const providers = () => (enabled = enabled || call("/auth/v1/settings").then(s => PROVIDERS.filter(([p]) => s.external && s.external[p])).catch(() => []));
  const signInWith = p => {
    location.href = `${BASE}/auth/v1/authorize?provider=${p}&redirect_to=${encodeURIComponent(location.origin + "/")}`;
  };
  let refreshing = null;
  async function token() {
    if (!session) throw Object.assign(new Error("You're signed out."), { status: 401 });
    if (session.expires_at - 60 > now()) return session.access_token;
    refreshing = refreshing || (async () => {
      try {
        keep(await call("/auth/v1/token?grant_type=refresh_token", { method: "POST", body: { refresh_token: session.refresh_token } }));
      } catch (e) {
        if (e.status && e.status < 500) { session = null; save(SESSION, null); }
        throw e;
      } finally { refreshing = null; }
    })();
    await refreshing;
    return session.access_token;
  }

  // A link from one of our emails (confirm sign-up, reset password) lands here with the sign-in in the address.
  async function fromLink() {
    const h = new URLSearchParams(location.hash.slice(1));
    if (!h.get("access_token") && !h.get("error_description")) return null;
    history.replaceState(null, "", location.pathname + location.search);
    if (h.get("error_description")) return { error: "That link didn't work: " + h.get("error_description").replace(/\+/g, " ") + ". Ask for a new one." };
    const tok = h.get("access_token");
    const user = await call("/auth/v1/user", { headers: { Authorization: "Bearer " + tok } });
    keep({ access_token: tok, refresh_token: h.get("refresh_token"), expires_at: +h.get("expires_at") || 0, expires_in: +h.get("expires_in") || 3600, user });
    localStorage.removeItem(GUEST);
    return { type: h.get("type") || "" };
  }

  // ---------- keeping the account and this browser the same ----------
  async function pull() {
    const rows = await call(`/rest/v1/${TABLE}?select=data,updated_at&user_id=eq.${session.user.id}`, { auth: true });
    return (rows && rows[0]) || null;
  }
  function push() {
    clearTimeout(pushT);
    pushing = pushing.then(async () => {
      if (!session || !engine) return;
      const mine = seq, data = engine.snapshot();
      setSave("saving");
      try {
        const rows = await call(`/rest/v1/${TABLE}?on_conflict=user_id&select=updated_at`, {
          method: "POST", auth: true, headers: { Prefer: "resolution=merge-duplicates,return=representation" },
          body: { user_id: session.user.id, data, updated_at: new Date().toISOString() } });
        save(SYNC, { user: session.user.id, at: rows[0].updated_at, dirty: seq !== mine });
        setSave(seq !== mine ? "pending" : "saved");
      } catch (e) { setSave("error", e.message); }
    });
    return pushing;
  }
  function changed() {
    if (!session || !engine) return;
    seq++;
    const m = meta();
    if (m.user === session.user.id && !m.dirty) save(SYNC, { ...m, dirty: true });
    clearTimeout(pushT);
    pushT = setTimeout(push, 2500);
    setSave("pending");
  }
  // Right after signing in, or on opening the site signed in.
  async function connect() {
    const me = session.user.id;
    if (meta().user && meta().user !== me) { await engine.wipe(); save(SYNC, null); }   // another account's leftovers: never mix them in
    const row = await pull(), m = meta();
    if (m.user !== me) {                                // guest wallets here join the account (the account wins on names)
      if (row) engine.apply(row.data, "merge");
      save(SYNC, { user: me, at: row ? row.updated_at : null, dirty: true });
      await push();
    } else if (m.dirty) {                               // changes here that never got saved: the account's copy, then these on top
      if (row) { const here = engine.snapshot(); engine.apply(row.data, "replace"); engine.apply(here, "merge"); }
      await push();
    } else if (row && row.updated_at !== m.at) {        // changed on another device
      engine.apply(row.data, "replace");
      save(SYNC, { user: me, at: row.updated_at, dirty: false });
      setSave("saved");
    } else setSave("saved");
  }
  document.addEventListener("visibilitychange", async () => {
    if (document.visibilityState !== "visible" || !session || !engine || meta().dirty) return;
    try {
      const row = await pull();
      if (row && row.updated_at !== meta().at && !meta().dirty) {
        engine.apply(row.data, "replace");
        save(SYNC, { user: session.user.id, at: row.updated_at, dirty: false });
      }
    } catch {}
  });
  addEventListener("pagehide", () => { if (session && meta().dirty) push(); });

  async function start(api) {
    engine = api;
    let link = null;
    try { link = await fromLink(); } catch (e) { link = { error: e.message }; }
    if (session) {
      try { await token(); await connect(); }
      catch (e) {
        if (!session) {                                  // the sign-in ran out: log in again
          if (meta().user) { await engine.wipe(); save(SYNC, null); }
          link = link || { error: "You were signed out. Log in again to get your wallets." };
        } else setSave("error", e.message);              // offline: keep going with this browser's copy
      }
    }
    domReady.then(() => {
      drawChip();
      started = true;
      if (link && link.type === "recovery" && session) show("newpass");
      else if (link && link.error) show("login", { error: link.error });
      else if (link && session) say("Signed in", session.user.email);
      else wall();
    });
  }
  // Profile pages (#/wallet/0x...) open without an account, so a shared link just works. Everything else still asks:
  // the page calls wall() whenever the section changes, and while visiting, clicks that lead elsewhere offer the sign-up.
  const visiting = () => !session && !guestOk() && /^#\/wallet\//.test(location.hash);
  function wall() {
    if (!started) return;
    const box = document.getElementById("acct");
    if (visiting()) { if (box && box.dataset.wall) box.remove(); }
    else if (!session && !guestOk() && !(box && box.dataset.wall)) show("signup", { first: true });
  }
  document.addEventListener("click", e => {
    const t = e.target;
    if (!started || !visiting() || t.closest("#acct, #acctBtn, #modal, #webNote")) return;
    if (t.closest("#tab-profile") && !t.closest("#wpBack, [data-track], [data-coingo], [data-heat]")) return;
    if (!t.closest("button, a, input, select, [data-track], [data-coingo], [data-heat], [data-tick]")) return;
    e.preventDefault(); e.stopPropagation();
    show("signup");
  }, true);
  window.PD_ACCOUNT = { start, changed, wall };

  async function signIn(email, password) {
    keep(await call("/auth/v1/token?grant_type=password", { method: "POST", body: { email, password } }));
    localStorage.removeItem(GUEST);
    await connect();
  }
  async function signUp(email, password) {
    const r = await call("/auth/v1/signup?redirect_to=" + encodeURIComponent(location.origin + "/"), { method: "POST", body: { email, password } });
    if (r && r.access_token) { keep(r); localStorage.removeItem(GUEST); await connect(); return true; }
    return false;                                        // an email is on its way to confirm the address
  }
  async function signOut() {
    clearTimeout(pushT);
    if (meta().dirty) { await push(); if (meta().dirty && !confirm("Your latest changes haven't reached your account yet. Log out anyway?")) return; }
    try { await call("/auth/v1/logout", { method: "POST", auth: true }); } catch {}
    session = null; save(SESSION, null); save(SYNC, null);
    await engine.wipe();
    location.reload();
  }

  // ---------- screens ----------
  const say = (t, b) => (typeof window.toast === "function" ? window.toast(t, b) : null);
  function setSave(s, err) { saveState = { s, at: s === "saved" ? Date.now() : saveState.at, err: err || "" }; drawChip(); }
  function ago(t) {
    if (!t) return "";
    const s = (Date.now() - t) / 1000;
    return s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  const css = document.createElement("style");
  css.textContent = `
#acctBtn .dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; background:var(--grey); vertical-align:1px; }
#acctBtn .dot.saved { background:var(--lime); } #acctBtn .dot.error { background:var(--pink); }
#acct { position:fixed; inset:0; z-index:10000; display:grid; place-items:center; padding:16px;
  background:color-mix(in srgb, var(--bg) 78%, transparent); backdrop-filter:blur(3px); }
#acct .modal { width:min(420px, 94vw); }
#acct .who { display:flex; align-items:center; gap:10px; margin-bottom:14px; font:800 16px var(--display); letter-spacing:.5px; }
#acct .who img { width:36px; height:36px; image-rendering:pixelated; }
#acct .tabs { display:flex; gap:8px; margin:0 0 6px; }
#acct .tabs .btn { flex:1; text-align:center; }
#acct .msg { min-height:18px; margin:10px 2px 0; font-size:12px; color:var(--pink); }
#acct .msg.ok { color:var(--lime); }
#acct .go { width:100%; margin-top:12px; padding:9px 12px; text-align:center; }
#acct .link { background:none; border:0; padding:0; color:var(--grey); text-decoration:underline; cursor:pointer; font-size:12px; }
#acct .link:hover { color:var(--ink); }
#acct .or { border-top:1px solid var(--line); margin:16px 0 12px; }
#acct .guest { width:100%; text-align:center; }
#acct .row-end { display:flex; gap:8px; justify-content:flex-end; margin-top:14px; }
#acct .prov { display:grid; gap:8px; margin:12px 0 4px; }
#acct .prov .btn { width:100%; text-align:center; padding:9px 12px; }
#acct .withmail { display:flex; align-items:center; gap:10px; color:var(--grey); font:700 11px var(--mono); margin:14px 0 2px; }
#acct .withmail::before, #acct .withmail::after { content:""; flex:1; border-top:1px solid var(--line); }`;
  document.head.appendChild(css);

  function drawChip() {
    let b = document.getElementById("acctBtn");
    if (!b) {
      const before = document.getElementById("toastBtn");
      if (!before) return;
      b = document.createElement("button");
      b.className = "icon-btn"; b.id = "acctBtn";
      b.onclick = () => show(session ? "account" : "signup");
      before.parentNode.insertBefore(b, before);
    }
    if (!session) { b.innerHTML = "Sign up"; b.title = "You're a guest: your wallets are saved in this browser only. Sign up to keep them on any device."; return; }
    const st = saveState.s === "error" ? "error" : saveState.s === "saved" ? "saved" : "";
    b.innerHTML = `<span class="dot ${st}"></span>${esc(session.user.email.split("@")[0].slice(0, 16))}`;
    b.title = st === "error" ? "Not saved to your account: " + saveState.err
      : st === "saved" ? "Saved to your account " + ago(saveState.at) : "Saving to your account…";
  }

  function show(view, opt = {}) {
    let wrap = document.getElementById("acct");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "acct";
      wrap.setAttribute("role", "dialog"); wrap.setAttribute("aria-modal", "true");
      document.body.appendChild(wrap);
    }
    const closable = !opt.first;
    wrap.dataset.wall = opt.first ? "1" : "";
    const close = () => wrap.remove();
    wrap.onclick = e => { if (e.target === wrap && closable) close(); };
    wrap.onkeydown = e => { if (e.key === "Escape" && closable) close(); };
    const head = `<div class="who"><img src="/icon.png" alt="">Perp Desk</div>`;
    const tabs = `<div class="tabs"><button type="button" class="btn ${view === "signup" ? "primary" : ""}" data-v="signup">Sign up</button>
      <button type="button" class="btn ${view === "login" ? "primary" : ""}" data-v="login">Log in</button></div>`;
    const guest = !opt.first ? "" : `<div class="or"></div><button type="button" class="btn guest" id="aGuest">Continue as guest</button>
      <form id="aGuestForm" hidden>
        <label for="aGuestPw">Admin password</label><input class="field" id="aGuestPw" type="password" autocomplete="off" required>
        <p class="msg" id="aGuestMsg" role="alert"></p>
        <button class="btn primary go" type="submit">Unlock guest mode</button></form>
      <p class="hint">${LOCK ? "Guest mode needs the admin password. Everyone else: sign up, it's free."
        : "As a guest your wallets are saved in this browser only. You can sign up any time from the top bar."}</p>`;
    const msg = `<p class="msg" id="aMsg" role="alert">${esc(opt.error || "")}</p>`;
    const email = (opt.email || "");
    const box = {
      signup: `${head}${tabs}<p class="hint">Save your wallets, names, pictures and favorites to an account, so they're there on any device.</p>
        <div id="aProv"></div><form id="aForm">
        <label for="aEmail">Email</label><input class="field" id="aEmail" type="email" autocomplete="email" required value="${esc(email)}">
        <label for="aPass">Password</label><input class="field" id="aPass" type="password" autocomplete="new-password" minlength="8" required>
        <p class="hint">At least 8 characters.</p>${msg}
        <button class="btn primary go" type="submit">Create account</button></form>${guest}`,
      login: `${head}${tabs}<div id="aProv"></div><form id="aForm">
        <label for="aEmail">Email</label><input class="field" id="aEmail" type="email" autocomplete="email" required value="${esc(email)}">
        <label for="aPass">Password</label><input class="field" id="aPass" type="password" autocomplete="current-password" required>
        ${msg}<button class="btn primary go" type="submit">Log in</button></form>
        <p class="hint"><button type="button" class="link" data-v="reset">Forgot your password?</button></p>${guest}`,
      reset: `${head}<h3>Reset your password</h3><form id="aForm">
        <p class="hint">We'll email you a link. Open it on this device to set a new password.</p>
        <label for="aEmail">Email</label><input class="field" id="aEmail" type="email" autocomplete="email" required value="${esc(email)}">
        ${msg}<button class="btn primary go" type="submit">Send reset link</button></form>
        <p class="hint"><button type="button" class="link" data-v="login">Back to log in</button></p>${guest}`,
      check: `${head}<h3>Check your email</h3>
        <p>We sent a link to <b>${esc(email)}</b>. Open it on this device to finish signing up.</p>
        <p class="hint">No email after a few minutes? Check your spam folder.</p>
        <div class="row-end"><button type="button" class="btn" data-v="login">Back to log in</button></div>${guest}`,
      newpass: `${head}<h3>Set a new password</h3><form id="aForm">
        <label for="aPass">New password</label><input class="field" id="aPass" type="password" autocomplete="new-password" minlength="8" required>
        <p class="hint">At least 8 characters.</p>${msg}
        <button class="btn primary go" type="submit">Save password</button></form>`,
      account: () => `${head}<h3>Your account</h3>
        <p>Signed in as <b>${esc(session.user.email)}</b></p>
        <p class="hint">${saveState.s === "error" ? "Not saved to your account: " + esc(saveState.err)
          : saveState.s === "saved" ? "Your wallets, names, pictures, favorites and settings are saved to your account (" + ago(saveState.at) + ")."
          : "Saving your changes to your account…"}</p>
        <p class="hint">Alert sounds you added stay in this browser.</p>
        <div class="row-end"><button type="button" class="btn" data-v="newpass">Change password</button>
          <button type="button" class="btn" id="aOut">Log out</button><button type="button" class="btn primary" id="aClose">Done</button></div>`,
    }[view];
    wrap.innerHTML = `<div class="modal">${typeof box === "function" ? box() : box}</div>`;

    const $ = id => wrap.querySelector("#" + id);
    if ($("aProv")) providers().then(list => {
      const box = $("aProv");
      if (!box || !list.length) return;
      box.innerHTML = `<div class="prov">${list.map(([p, name]) => `<button type="button" class="btn" data-p="${p}">Continue with ${name}</button>`).join("")}</div>
        <div class="withmail">or with email</div>`;
      box.querySelectorAll("[data-p]").forEach(b => (b.onclick = () => { b.disabled = true; b.textContent = "Opening " + b.textContent.slice(14) + "…"; signInWith(b.dataset.p); }));
    });
    const keepEmail = () => ($("aEmail") ? $("aEmail").value.trim() : email);
    wrap.querySelectorAll("[data-v]").forEach(b => (b.onclick = () => show(b.dataset.v, { first: opt.first, email: keepEmail() })));
    if ($("aGuest")) $("aGuest").onclick = () => {
      if (!LOCK) { localStorage.setItem(GUEST, guestMark()); close(); return; }
      $("aGuest").hidden = true; $("aGuestForm").hidden = false; $("aGuestPw").focus();
    };
    if ($("aGuestForm")) $("aGuestForm").onsubmit = async e => {
      e.preventDefault();
      const go = $("aGuestForm").querySelector(".go"), m = $("aGuestMsg");
      go.disabled = true; m.textContent = "";
      try {
        if (await guestPasswordOk($("aGuestPw").value)) { localStorage.setItem(GUEST, guestMark()); close(); }
        else { m.textContent = "That's not the admin password."; $("aGuestPw").select(); }
      } catch { m.textContent = "This browser can't check the password. Sign up instead."; }
      finally { go.disabled = false; }
    };
    if ($("aClose")) $("aClose").onclick = close;
    if ($("aOut")) $("aOut").onclick = async () => { $("aOut").disabled = true; $("aOut").textContent = "Logging out…"; await signOut(); };
    const form = $("aForm");
    if (form) {
      (form.querySelector("input:not([value]), input[value='']") || form.querySelector("input")).focus();
      form.onsubmit = async e => {
        e.preventDefault();
        const go = form.querySelector(".go"), label = go.textContent, m = $("aMsg");
        const em = $("aEmail") ? $("aEmail").value.trim() : "", pw = $("aPass") ? $("aPass").value : "";
        go.disabled = true; go.textContent = "One moment…"; m.className = "msg"; m.textContent = "";
        try {
          if (view === "signup") {
            if (await signUp(em, pw)) { close(); drawChip(); say("Account created", "Your wallets are saved to " + em); }
            else show("check", { first: opt.first, email: em });
          } else if (view === "login") {
            await signIn(em, pw); close(); drawChip(); say("Signed in", em);
          } else if (view === "reset") {
            await call("/auth/v1/recover?redirect_to=" + encodeURIComponent(location.origin + "/"), { method: "POST", body: { email: em } });
            m.className = "msg ok"; m.textContent = "If there's an account for that email, a reset link is on its way.";
          } else if (view === "newpass") {
            await call("/auth/v1/user", { method: "PUT", auth: true, body: { password: pw } });
            close(); say("Password changed", session.user.email);
          }
        } catch (err) {
          m.className = "msg"; m.textContent = err.message;
        } finally {
          if (go.isConnected) { go.disabled = false; go.textContent = label; }
        }
      };
    } else (wrap.querySelector(".btn.primary") || wrap.querySelector("button")).focus();
  }
  setInterval(drawChip, 30000);   // keeps "saved 2 min ago" current
})();
