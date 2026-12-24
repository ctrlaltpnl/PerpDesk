// Perp Desk in the browser (the Vercel version).
// Stands in for server.py: the page's requests to /api/... are answered right here, straight from Hyperliquid's public API.
// Wallets, settings, alerts history and recordings are saved in this browser (IndexedDB), nowhere else.
// Everything runs while a Perp Desk tab is open; the desktop app is the one that watches 24/7.
(() => {
  "use strict";
  const API = "https://api.hyperliquid.xyz/info";
  const LB_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard";
  const LITE = /chart/.test(location.pathname);          // the trade chart page only reads; no background work there
  const now = () => Date.now() / 1000;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const ADDR_RE = /^0x[0-9a-f]{40}$/;

  // ---------- storage: IndexedDB key/value, mirrored in memory ----------
  const mem = {}, dirty = new Set();
  let db = null, flushT = null;
  function openDb() {
    return new Promise(res => {
      try {
        const r = indexedDB.open("perp-desk", 1);
        r.onupgradeneeded = () => r.result.createObjectStore("kv");
        r.onsuccess = () => res(r.result);
        r.onerror = () => res(null);
      } catch { res(null); }
    });
  }
  async function loadAll() {
    db = await openDb();
    if (!db) return;
    await new Promise(res => {
      const req = db.transaction("kv").objectStore("kv").openCursor();
      req.onsuccess = () => { const c = req.result; if (c) { mem[c.key] = c.value; c.continue(); } else res(); };
      req.onerror = () => res();
    });
  }
  const get = (k, d) => (k in mem ? mem[k] : d);
  // what a signed-in account keeps (account.js saves these to the account whenever one changes)
  const ACCOUNT_KEYS = ["wallets", "favorites", "nameStyles", "avatars", "muted", "config"];
  function put(k, v) {
    mem[k] = v; dirty.add(k); clearTimeout(flushT); flushT = setTimeout(flush, 600);
    if (ACCOUNT_KEYS.includes(k) && !applying && window.PD_ACCOUNT) window.PD_ACCOUNT.changed();
  }
  let applying = false;
  function flush() {
    if (!db || !dirty.size) return Promise.resolve();
    return new Promise(res => {
      try {
        const tx = db.transaction("kv", "readwrite"), st = tx.objectStore("kv");
        for (const k of dirty) st.put(mem[k], k);
        dirty.clear();
        tx.oncomplete = tx.onerror = tx.onabort = () => res();
      } catch { res(); }
    });
  }
  addEventListener("pagehide", () => { if (!LITE) mxSave(); flush(); });

  // ---------- Hyperliquid ----------
  async function post(body, retries = 3) {
    for (let i = 0; ; i++) {
      try {
        const r = await fetch(API, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        if (!r.ok) throw new Error("Hyperliquid answered " + r.status);
        return await r.json();
      } catch (e) {
        if (i >= retries - 1) throw e;
        await sleep(1500 * (i + 1));
      }
    }
  }

  // ---------- saved state ----------
  const DEFAULTS = { poll_seconds: 20, min_position_usd: 5000, min_change_pct: 25, toast: true,
                     sound_long: "beep", sound_short: "beep", sound_volume: 0.6, pinterest_board: "" };
  let wallets, events, muted, favorites, nameStyles, avatars, sounds, styles;
  const cfg = () => Object.assign({}, DEFAULTS, get("config", {}));
  const saveCfg = c => put("config", c);
  const saveWallets = () => put("wallets", wallets);
  const saveEvents = () => put("events", events.slice(-1000));
  const snapshots = {};                       // addr -> {value, positions, upnl, updated, lastActive, opens, error}
  const status = { lastPoll: 0, polling: false, error: "" };

  function parseWalletLines(text) {
    const out = {};
    for (let line of (text || "").split(/\r?\n/)) {
      line = line.split("#")[0].trim();
      if (!line) continue;
      const i = line.indexOf(" ");
      const addr = (i < 0 ? line : line.slice(0, i)).trim().toLowerCase();
      const label = i < 0 ? "" : line.slice(i + 1).trim();
      if (addr.startsWith("0x") && addr.length === 42) out[addr] = label || addr.slice(0, 8);
    }
    return out;
  }

  // ---------- reading accounts ----------
  async function readPositions(addr) {
    const st = await post({ type: "clearinghouseState", user: addr });
    const pos = {};
    for (const ap of st.assetPositions || []) {
      const p = ap.position, size = +p.szi;
      if (!size) continue;
      pos[p.coin] = { side: size > 0 ? "LONG" : "SHORT", size: Math.abs(size), value: Math.abs(+p.positionValue),
        entry: +(p.entryPx || 0), lev: (p.leverage || {}).value, upnl: +(p.unrealizedPnl || 0),
        liq: p.liquidationPx ? +p.liquidationPx : null, roe: +(p.returnOnEquity || 0), margin: +(p.marginUsed || 0) };
    }
    return pos;
  }
  // The whole account as Hyperliquid adds it up (same as server.py's account_value). Reused for 10 minutes.
  const acctValue = {};
  async function accountValue(addr, maxAge = 600) {
    const hit = acctValue[addr];
    if (hit && now() - hit[0] <= maxAge) return hit[1];
    const hist = ((Object.fromEntries(await post({ type: "portfolio", user: addr }, 2)).day || {}).accountValueHistory) || [];
    acctValue[addr] = [now(), hist.length ? +hist[hist.length - 1][1] : 0];
    return acctValue[addr][1];
  }
  const recentFills = addr => post({ type: "userFills", user: addr }).catch(() => null);

  function positionOpens(fills, positions) {
    const out = {};
    for (const [coin, p] of Object.entries(positions)) {
      const fs = fills.filter(f => f.coin === coin).sort((a, b) => b.time - a.time);
      const longNow = p.side === "LONG";
      const hit = fs.find(f => +(f.startPosition || 0) === 0 || (+(f.startPosition || 0) > 0) !== longNow);
      const f = hit || (fs.length ? fs[fs.length - 1] : fills.reduce((m, x) => (!m || x.time < m.time ? x : m), null));
      out[coin] = { side: p.side, t: f ? f.time / 1000 : null, px: f && fs.length ? +f.px : null, exact: !!hit };
    }
    return out;
  }
  async function closedPnl(addr, coin, sinceMs) {
    try {
      const fills = (await post({ type: "userFillsByTime", user: addr, startTime: sinceMs })).filter(f => f.coin === coin);
      return fills.length ? fills.reduce((s, f) => s + +(f.closedPnl || 0), 0) : null;
    } catch { return null; }
  }

  // ---------- alerts ----------
  const money = x => { const s = x < 0 ? "-" : ""; x = Math.abs(x);
    return x >= 1e6 ? `${s}$${(x / 1e6).toFixed(2)}M` : x >= 1e3 ? `${s}$${(x / 1e3).toFixed(1)}K` : `${s}$${x.toFixed(0)}`; };
  function notify(title, body) {
    // the page shows its own pop-up and sound; a system notification is for when this tab is in the background
    if (typeof Notification === "undefined" || Notification.permission !== "granted" || !document.hidden) return;
    try { new Notification(title, { body, icon: "/icon.png", tag: "pd-" + Date.now() }); } catch {}
  }
  function emit(c, ev) {
    ev.id = events.length ? events[events.length - 1].id + 1 : 1;
    events.push(ev);
    if (events.length > 1200) events = events.slice(-1000);
    saveEvents();
    const title = `${ev.label}: ${ev.kind} ${ev.side} ${ev.coin}`;
    let body;
    if (ev.kind === "CLOSED") body = `was ${money(ev.value)}` + (ev.pnl != null ? `, realized ${money(ev.pnl)}` : "");
    else if (ev.kind === "ADDED" || ev.kind === "CUT") body = `${ev.changePct > 0 ? "+" : ""}${ev.changePct.toFixed(0)}% size, now ${money(ev.value)}`;
    else body = `${money(ev.value)} at ${Number(ev.entry).toPrecision(4)}, ${ev.lev}x`;
    if (!muted.has(ev.addr) && c.toast) notify(title, body);
  }
  async function diff(c, addr, label, old, nw) {
    const big = p => p.value >= c.min_position_usd;
    const t = now(), since = Math.floor((t - Math.max(c.poll_seconds * 3, 120)) * 1000);
    const base = { addr, label, t };
    for (const [coin, p] of Object.entries(nw)) {
      const o = old[coin];
      if (!o || o.side !== p.side) {
        if (big(p)) emit(c, { ...base, kind: o ? "FLIPPED" : "OPENED", coin, side: p.side, value: p.value, margin: p.margin,
                              entry: p.entry, lev: p.lev, liq: p.liq });
      } else {
        const ch = o.size ? (p.size - o.size) / o.size * 100 : 0;
        if (Math.abs(ch) >= c.min_change_pct && (big(p) || big(o)))
          emit(c, { ...base, kind: ch > 0 ? "ADDED" : "CUT", coin, side: p.side, value: p.value, margin: p.margin,
                    entry: p.entry, lev: p.lev, changePct: ch, upnl: p.upnl });
      }
    }
    for (const [coin, o] of Object.entries(old))
      if (!(coin in nw) && big(o))
        emit(c, { ...base, kind: "CLOSED", coin, side: o.side, value: o.value, margin: o.margin, entry: o.entry,
                  lev: o.lev, pnl: await closedPnl(addr, coin, since), upnl: o.upnl });
  }

  async function pollOnce() {
    const c = cfg();
    for (const [addr, label] of Object.entries({ ...wallets })) {
      let value, pos;
      try { pos = await readPositions(addr); }
      catch (e) { (snapshots[addr] = snapshots[addr] || {}).error = String(e.message || e).slice(0, 120); continue; }
      try { value = await accountValue(addr); } catch { value = (acctValue[addr] || [0, null])[1]; }      // keep the last total; alerts carry on without it
      if (!(addr in wallets)) continue;                 // removed while we were reading it
      const prev = snapshots[addr];
      let changed = false;
      if (prev && prev.positions) { const before = events.length; await diff(c, addr, label, prev.positions, pos); changed = events.length > before; }
      const snap = snapshots[addr] = snapshots[addr] || {};
      const opens = {};
      for (const [cn, o] of Object.entries(snap.opens || {})) if (pos[cn] && o.side === pos[cn].side) opens[cn] = o;
      const first = !("lastActive" in snap);
      const need = {};
      for (const [cn, p] of Object.entries(pos)) if (!opens[cn]) need[cn] = p;
      let fills = first || Object.keys(need).length ? await recentFills(addr) : null;
      if (fills && Object.keys(need).length) {
        const found = positionOpens(fills, need);
        let older = fills.slice();
        for (let i = 0; i < 4; i++) {   // positions older than the newest 2000 fills: look back 30 days at a time
          const missing = {};
          for (const [cn, o] of Object.entries(found)) if (!o.exact) missing[cn] = need[cn];
          if (!Object.keys(missing).length || !older.length) break;
          const end = Math.min(...older.map(f => f.time)) - 1;
          try { older = await post({ type: "userFillsByTime", user: addr, startTime: end - 30 * 86400000, endTime: end }); }
          catch { break; }
          if (older.length >= 2000) break;
          fills = fills.concat(older);
          for (const [cn, o] of Object.entries(positionOpens(fills, missing))) if (o.t) found[cn] = o;
        }
        Object.assign(opens, found);
      }
      snap.opens = opens;
      if (first) snap.lastActive = (fills || []).reduce((m, f) => Math.max(m, f.time), 0) / 1000;
      if (changed) snap.lastActive = now();
      Object.assign(snap, { value, positions: pos, upnl: Object.values(pos).reduce((s, p) => s + p.upnl, 0), updated: now(), error: "" });
      await sleep(250);
    }
    status.lastPoll = now();
  }
  async function poller() {
    for (;;) {
      status.polling = true;
      try { await pollOnce(); status.error = ""; } catch (e) { status.error = String(e.message || e).slice(0, 200); }
      status.polling = false;
      // wait for the next round; adding a wallet cuts the wait short so it shows up right away
      await new Promise(r => { pollKick = () => { pollKick = null; r(); }; setTimeout(r, Math.max(5, cfg().poll_seconds | 0) * 1000); });
    }
  }

  // ---------- leaderboard ----------
  const lb = { rows: null, fetched: 0, loading: false, error: "" };
  let lbLast = [];
  async function loadLeaderboard(force = false) {
    if (lb.loading) return;
    if (!force && lb.rows && now() - lb.fetched < 3600) return;
    lb.loading = true;
    try {
      const saved = get("leaderboard");
      if (!force && saved && now() - saved.fetched < 3600) Object.assign(lb, { rows: saved.rows, fetched: saved.fetched });
      else {
        const raw = await (await fetch(LB_URL)).json();
        const rows = raw.leaderboardRows.map(r => {
          const perf = {};
          for (const [n, p] of r.windowPerformances) { perf[n] = {}; for (const [k, v] of Object.entries(p)) perf[n][k] = +v; }
          return { address: r.ethAddress.toLowerCase(), name: r.displayName || "", value: +r.accountValue, perf };
        });
        Object.assign(lb, { rows, fetched: now() });
        put("leaderboard", { rows, fetched: lb.fetched });
      }
      lb.error = "";
    } catch (e) { lb.error = String(e.message || e).slice(0, 200); }
    finally { lb.loading = false; }
  }
  function leaderboardQuery(q) {
    if (!lb.rows) { loadLeaderboard(); return { loading: true, rows: [], error: lb.error }; }
    const win = q.window || "month";
    const f = (k, d) => +(q[k] || d);
    const minV = f("minValue", 0), maxV = f("maxValue", 1e15), minS = f("minStart", -1e15), maxS = f("maxStart", 1e15), minP = f("minPnl", -1e15);
    const active = (q.active || "1") === "1";
    let out = [];
    for (const r of lb.rows) {
      const v = r.value;
      if (v < minV || v > maxV) continue;
      const p = r.perf[win] || {}, allp = r.perf.allTime.pnl, start = v - allp;
      if (start < minS || start > maxS || (p.pnl || 0) < minP) continue;
      if (active && r.perf.month.vlm <= 0) continue;
      out.push({ address: r.address, name: r.name, value: v, pnl: p.pnl || 0, roi: p.roi || 0, volume: p.vlm || 0, allPnl: allp,
                 estStart: start, growth: start > 0 ? v / start : null, tracked: r.address in wallets });
    }
    const key = q.sort || "pnl";
    out.sort((a, b) => (b[key] || 0) - (a[key] || 0));
    out = out.slice(0, +(q.limit || 200));
    let pending = 0;
    lbLast = out.map(x => x.address);
    for (const x of out) {
      const st = styles[x.address];
      x.style = st ? Object.fromEntries(Object.entries(st).filter(([k]) => k !== "heat" && k !== "coins")) : null;
      x.coins = (st || {}).coins;
      if (st && st.heat) x.hours = Array.from({ length: 24 }, (_, h) => { let s = 0; for (let d = 0; d < 7; d++) s += st.heat.n[d * 24 + h]; return s; });
      if (!st || !st.heat || !st.coins || now() - (st.at || 0) > STYLE_TTL) { pending++; queueStyle(x.address); }
    }
    const want = q.style || "", coin = q.coin || "", minShare = +(q.minShare || 0.2);
    const matches = out.filter(x => (!want || (x.style || {}).style === want) && (!coin || ((x.coins || {})[coin] || 0) >= minShare));
    if (coin) matches.sort((a, b) => ((b.coins || {})[coin] || 0) - ((a.coins || {})[coin] || 0));
    return { loading: false, count: matches.length, shown: out.length, pending, rows: matches, fetched: lb.fetched, error: lb.error };
  }

  // ---------- traders from apps (pump.fun, fomo) ----------
  // Same as server.py: apps tag their Hyperliquid orders with a builder address, and Hyperliquid publishes each
  // app's trades once a day. pump.fun's address is Flowscan's label for it, fomo's is the one DefiLlama tracks.
  // fomo has two addresses (the newer one carries most of its perps); "rev" renames saved days when the list changes.
  const APPS = { pump: { name: "pump.fun", rev: "", builders: ["0x95985ed24b5d1047cd09c380c7d9cb7d6f2c22ae"] },
                 fomo: { name: "fomo", rev: "2", builders: ["0x2a2b6b093a9813fbd8cddae800c3d17d46460d17", "0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb"] } };
  const APP_WINDOWS = { day: 1, week: 7, month: 30 };
  const appMissing = {}, appViews = {}, appLoading = new Set();
  let appError = "";
  function lz4Frame(data) {          // Hyperliquid's daily files are LZ4 frames
    let out = new Uint8Array(data.length * 5), o = 0, i = 0;
    const need = n => { if (o + n > out.length) { const b = new Uint8Array(Math.max(out.length * 2, o + n)); b.set(out.subarray(0, o)); out = b; } };
    const u32 = k => (data[k] | (data[k + 1] << 8) | (data[k + 2] << 16) | (data[k + 3] << 24)) >>> 0;
    while (i < data.length) {
      const magic = u32(i);
      if (magic >= 0x184D2A50 && magic <= 0x184D2A5F) { i += 8 + u32(i + 4); continue; }
      if (magic !== 0x184D2204) throw new Error("not an LZ4 file");
      const flg = data[i + 4];
      i += 7 + (flg & 8 ? 8 : 0) + (flg & 1 ? 4 : 0);
      for (;;) {
        let size = u32(i); i += 4;
        if (!size) break;
        const raw = size & 0x80000000; size &= 0x7fffffff;
        const end = i + size;
        if (raw) { need(size); out.set(data.subarray(i, end), o); o += size; }
        else {
          let j = i;
          while (j < end) {
            const tok = data[j++];
            let lit = tok >> 4;
            if (lit === 15) { let b; do { b = data[j++]; lit += b; } while (b === 255); }
            need(lit); out.set(data.subarray(j, j + lit), o); o += lit; j += lit;
            if (j >= end) break;
            const off = data[j] | (data[j + 1] << 8); j += 2;
            let ml = tok & 15;
            if (ml === 15) { let b; do { b = data[j++]; ml += b; } while (b === 255); }
            ml += 4; need(ml);
            for (let s = o - off, k = 0; k < ml; k++) out[o++] = out[s + k];
          }
        }
        i = end + (flg & 16 ? 4 : 0);
      }
      if (flg & 4) i += 4;
    }
    return out.subarray(0, o);
  }
  function summarizeAppDay(text) {
    const lines = text.split("\n"), head = lines[0].split(","), col = n => head.indexOf(n);
    const T = col("time"), U = col("user"), C = col("coin"), PX = col("px"), SZ = col("sz"), PNL = col("closed_pnl");
    const users = {};
    for (let k = 1; k < lines.length; k++) {
      if (!lines[k]) continue;
      const r = lines[k].split(","), a = r[U].toLowerCase(), vol = +r[PX] * +r[SZ], hr = r[T].slice(11, 13);
      const u = users[a] || (users[a] = { v: 0, p: 0, n: 0, t: 0, c: {}, h: {} });
      u.v += vol; u.p += +r[PNL] || 0; u.n++;
      u.c[r[C]] = (u.c[r[C]] || 0) + vol;
      u.h[hr] = (u.h[hr] || 0) + 1;
      u.t = Math.max(u.t, Date.parse(r[T]) / 1000);
    }
    for (const u of Object.values(users)) {   // keep it small: it's saved in this browser
      u.v = Math.round(u.v * 100) / 100; u.p = Math.round(u.p * 100) / 100;
      u.c = Object.fromEntries(Object.entries(u.c).sort((x, y) => y[1] - x[1]).slice(0, 6).map(([c, v]) => [c, Math.round(v)]));
    }
    return users;
  }
  async function appDay(app, day) {
    const key = `app:${app}${APPS[app].rev}:${day}`, saved = get(key);
    if (saved) return saved;
    if (now() - (appMissing[key] || 0) < 3600) return null;
    let text = "";
    for (const [n, builder] of APPS[app].builders.entries()) {
      const r = await fetch(`https://stats-data.hyperliquid.xyz/Mainnet/builder_fills/${builder}/${day}.csv.lz4`);
      if (r.status === 403 || r.status === 404) {
        if (n === 0) { appMissing[key] = now(); return null; }   // the main address's day isn't out yet
        continue;                                                 // a second address with no trades that day
      }
      if (!r.ok) throw new Error("Hyperliquid answered " + r.status);
      const part = new TextDecoder().decode(lz4Frame(new Uint8Array(await r.arrayBuffer())));
      text += !text ? part : part.slice(part.indexOf("\n") + 1);
    }
    const users = summarizeAppDay(text);
    put(key, users);
    return users;
  }
  const ymd = t => new Date(t * 1000).toISOString().slice(0, 10).replace(/-/g, "");
  async function loadApp(app, days) {
    const id = app + days;
    if (appLoading.has(id)) return;
    appLoading.add(id);
    try {
      const got = [], merged = {}, t = now();
      for (let back = 1; back < days + 4 && got.length < days; back++) {   // today's file never exists yet
        const day = ymd(t - back * 86400), users = await appDay(app, day);
        if (!users) continue;
        got.push(day);
        for (const [a, u] of Object.entries(users)) {
          const m = merged[a] || (merged[a] = { v: 0, p: 0, n: 0, t: 0, c: {}, h: {} });
          m.v += u.v; m.p += u.p; m.n += u.n; m.t = Math.max(m.t, u.t);
          for (const [k, v] of Object.entries(u.c)) m.c[k] = (m.c[k] || 0) + v;
          for (const [k, v] of Object.entries(u.h)) m.h[k] = (m.h[k] || 0) + v;
        }
      }
      appViews[id] = { users: merged, days: got, at: now() };
      appError = "";
      const keep = ymd(t - 40 * 86400);      // keep about 40 days
      for (const k of Object.keys(mem)) if (k.startsWith("app:") && (k.split(":")[2] < keep || (k.startsWith("app:fomo:")))) { delete mem[k]; if (db) try { db.transaction("kv", "readwrite").objectStore("kv").delete(k); } catch {} }
    } catch (e) { appError = String(e.message || e).slice(0, 200); }
    finally { appLoading.delete(id); }
  }
  const acctValues = {}, acctQ = [], acctQueued = new Set();
  let acctWake = null;
  function queueAcct(a) {
    if (acctQueued.has(a)) return;
    acctQueued.add(a); acctQ.push(a);
    if (acctWake) { acctWake(); acctWake = null; }
  }
  async function acctWorker() {
    for (;;) {
      if (!acctQ.length) await new Promise(r => (acctWake = r));
      const a = acctQ.shift();
      try { acctValues[a] = [await accountValue(a), now()]; } catch {}   // the whole account, like the Wallets tab
      acctQueued.delete(a);
      await sleep(500);
    }
  }
  function appTradersQuery(q) {
    const app = q.app || "";
    if (!APPS[app]) return { error: "unknown app" };
    // the website keeps 30 days at most (all of history is too much for a browser); All time is in the desktop app
    const days = APP_WINDOWS[q.window] || (q.window === "allTime" ? 30 : 7), view = appViews[app + days];
    const note = q.window === "allTime" ? "the website shows the last 30 days; All time is in the desktop app" : "";
    if (!view || now() - view.at > 3 * 3600) loadApp(app, days);
    if (!view) return { loading: true, rows: [], days, error: appError };
    const minVol = +(q.minVolume || 0), minPnl = q.minPnl === "" || q.minPnl == null ? -1e15 : +q.minPnl, name = APPS[app].name;
    let out = [];
    for (const [a, u] of Object.entries(view.users)) {
      if (u.v < minVol || u.p < minPnl) continue;
      const av = acctValues[a];
      out.push({ address: a, app: name, volume: u.v, pnl: u.p, trades: u.n, last: u.t, value: av ? av[0] : null, tracked: a in wallets, _u: u });
    }
    const key = { pnl: "pnl", trades: "trades", last: "last", value: "value" }[q.sort] || "volume";
    out.sort((x, y) => (y[key] ?? -1e18) - (x[key] ?? -1e18));
    const coin = q.coin || "", want = q.style || "", minShare = +(q.minShare || 0.2), limit = +(q.limit || 200);
    let pending = 0;
    const rows = [];
    for (const x of out) {
      const u = x._u; delete x._u;
      const tot = Object.values(u.c).reduce((s, v) => s + v, 0) || 1;
      x.coins = Object.fromEntries(Object.entries(u.c).sort((p, r) => r[1] - p[1]).map(([c, v]) => [c, v / tot]));
      if (coin && (x.coins[coin] || 0) < minShare) continue;
      x.hours = Array.from({ length: 24 }, (_, h) => u.h[String(h).padStart(2, "0")] || 0);
      const st = styles[x.address];
      x.style = st ? Object.fromEntries(Object.entries(st).filter(([k]) => k !== "heat" && k !== "coins")) : null;
      if (want && (x.style || {}).style !== want) { if (!st && pending < 60) { pending++; queueStyle(x.address); } continue; }
      rows.push(x);
      if (rows.length >= limit) break;
    }
    for (const x of rows.slice(0, 60)) {      // styles and account values for the top of the list (Hyperliquid's rate limit)
      if (!x.style) { pending++; queueStyle(x.address); }
      const av = acctValues[x.address];
      if (!av || now() - av[1] > 600) queueAcct(x.address);
    }
    if (coin) rows.sort((x, y) => (y.coins[coin] || 0) - (x.coins[coin] || 0));
    lbLast = rows.map(x => x.address);
    return { loading: false, count: rows.length, traders: Object.keys(view.users).length, days: view.days, note, pending, rows, fetched: view.at, error: appError };
  }

  // ---------- trading style, hours and coin mix ----------
  const STYLE_TTL = 3 * 24 * 3600, HEAT_TTL = 6 * 3600;
  const styleQ = [], styleQueued = new Set();
  let styleWake = null;
  function classifyFills(fills) {
    fills = fills.slice().sort((a, b) => a.time - b.time);
    const opened = {}, holds = [];
    for (const f of fills) {
      const start = +(f.startPosition || 0);
      let end = start + +f.sz * (f.side === "B" ? 1 : -1);
      if (Math.abs(end) < 1e-12) end = 0;
      if (start === 0 && end !== 0) opened[f.coin] = f.time;
      else if (start !== 0 && (end === 0 || (end > 0) !== (start > 0))) {
        if (f.coin in opened) { holds.push((f.time - opened[f.coin]) / 60000); delete opened[f.coin]; }
        if (end !== 0) opened[f.coin] = f.time;
      }
    }
    const spanDays = fills.length ? Math.max((fills[fills.length - 1].time - fills[0].time) / 86400000, 1 / 24) : 0;
    let hold;
    if (holds.length) hold = holds.slice().sort((a, b) => a - b)[Math.floor(holds.length / 2)];
    else if (Object.keys(opened).length && fills.length) hold = (Date.now() - Math.min(...Object.values(opened))) / 60000;
    else return null;
    let style = hold < 60 ? "scalper" : hold < 1440 ? "day" : hold < 14 * 1440 ? "swing" : "position";
    if (!holds.length && hold < 1440) style = "";
    return { style, holdMin: Math.round(hold * 10) / 10, trips: holds.length,
             perDay: spanDays ? Math.round(holds.length / spanDays * 10) / 10 : 0, at: now() };
  }
  function tradeHours(fills) {
    const first = {};
    for (const f of fills) {
      const k = f.oid || f.hash || f.time;
      if (!(k in first) || f.time < first[k][0]) first[k] = [f.time, (first[k] || [0, 0])[1]];
      first[k][1] += Math.abs(+f.sz * +f.px);
    }
    const n = new Array(168).fill(0), usd = new Array(168).fill(0);
    for (const [t, v] of Object.values(first)) {
      const d = new Date(t);
      const i = ((d.getUTCDay() + 6) % 7) * 24 + d.getUTCHours();   // Monday 00:00 UTC = 0
      n[i]++; usd[i] += v;
    }
    const times = fills.map(f => f.time);
    return { n, usd: usd.map(Math.round), orders: Object.keys(first).length,
             from: times.length ? Math.min(...times) / 1000 : null, to: times.length ? Math.max(...times) / 1000 : null };
  }
  function coinMix(fills) {
    const vol = {};
    for (const f of fills) {
      if (f.coin.startsWith("@") || f.coin.includes("/")) continue;      // spot trades: perps only here
      vol[f.coin] = (vol[f.coin] || 0) + Math.abs(+f.sz * +f.px);
    }
    const total = Object.values(vol).reduce((s, v) => s + v, 0) || 1;
    return Object.fromEntries(Object.entries(vol).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([c, v]) => [c, Math.round(v / total * 1000) / 1000]));
  }
  function queueStyle(addr, front = false) {
    if (styleQueued.has(addr)) return;
    styleQueued.add(addr);
    front ? styleQ.unshift(addr) : styleQ.push(addr);
    if (styleWake) { styleWake(); styleWake = null; }
  }
  async function styleWorker() {
    for (;;) {
      if (!styleQ.length) await new Promise(r => (styleWake = r));
      const addr = styleQ.shift();
      try {
        const fills = await post({ type: "userFills", user: addr });
        const res = classifyFills(fills) || { style: "", holdMin: null, trips: 0, perDay: 0, at: now() };
        res.heat = tradeHours(fills);
        res.coins = coinMix(fills);
        styles[addr] = res;
        put("styles", styles);
      } catch {}
      styleQueued.delete(addr);
      await sleep(9000);   // a full trade history is heavy on Hyperliquid's limit; this pace leaves room for the rest
    }
  }

  // ---------- markets, prices, profile ----------
  const BUILDER_GROUP = "Stocks, indices & commodities";
  let groupsRaw = {};
  const coinGroups = () => {
    const order = Object.keys(groupsRaw).filter(g => !g.startsWith("_"));
    const map = {};
    for (const g of order) for (const c of groupsRaw[g]) map[c] = g;
    return [map, order];
  };
  const mk = { at: 0, rows: [], dexs: [], dexsAt: 0, byDex: {}, building: null };
  function allMarkets() {
    if (now() - mk.at < 20 && mk.rows.length) return Promise.resolve(mk.rows);
    return mk.building || (mk.building = buildMarkets().finally(() => (mk.building = null)));
  }
  async function buildMarkets() {
    if (now() - mk.dexsAt > 3600 || !mk.dexs.length) {
      try { mk.dexs = (await post({ type: "perpDexs" })).filter(Boolean).map(d => d.name); mk.dexsAt = now(); } catch {}
    }
    const [groups] = coinGroups();
    await Promise.all(["", ...mk.dexs].map(async dex => {
      const age = now() - ((mk.byDex[dex] || [0])[0]);
      if (age < (dex === "" ? 20 : 60)) return;
      let meta, ctxs;
      try { [meta, ctxs] = await post(dex ? { type: "metaAndAssetCtxs", dex } : { type: "metaAndAssetCtxs" }, 1); } catch { return; }
      const rows = [];
      (meta.universe || []).forEach((u, i) => {
        const c = ctxs[i] || {};
        if (u.isDelisted) return;
        const px = +(c.markPx || 0), prev = +(c.prevDayPx || 0);
        rows.push({ coin: u.name, dex, px, chg: prev ? (px / prev - 1) * 100 : null, vol: +(c.dayNtlVlm || 0), funding: +(c.funding || 0),
                    oi: +(c.openInterest || 0) * px, oic: +(c.openInterest || 0), maxLev: u.maxLeverage,
                    group: dex ? BUILDER_GROUP : groups[u.name] || "Other" });
      });
      mk.byDex[dex] = [now(), rows];
      (mk.settles = mk.settles || {})[dex] = meta.collateralToken || 0;      // the token it settles in (0 = USDC)
    }));
    const rows = ["", ...mk.dexs].flatMap(d => (mk.byDex[d] || [0, []])[1]);
    if (rows.length) Object.assign(mk, { at: now(), rows });
    return mk.rows;
  }
  const mids = { at: 0, data: {} }, meta = { at: 0, maxLev: {} };
  async function allMids() { if (now() - mids.at > 3) Object.assign(mids, { at: now(), data: await post({ type: "allMids" }) }); return mids.data; }
  async function coinPrice(coin) {
    await allMids();
    if (now() - meta.at > 3600) {
      const uni = (await post({ type: "meta" })).universe || [];
      Object.assign(meta, { at: now(), maxLev: Object.fromEntries(uni.map(u => [u.name, u.maxLeverage])) });
    }
    const mid = mids.data[coin];
    return { coin, mid: mid ? +mid : null, maxLev: meta.maxLev[coin] };
  }
  const profiles = {};
  async function profile(addr) {
    const hit = profiles[addr];
    if (hit && now() - hit[0] < 60) return hit[1];
    const data = Object.fromEntries(await post({ type: "portfolio", user: addr }));
    const day = data.day || {}, month = data.month || {};
    const pts = h => (h || []).map(p => [p[0] / 1000, +p[1]]);
    const pd = pts(day.pnlHistory), pm = pts(month.pnlHistory), av = pts(day.accountValueHistory);
    const out = { address: addr, pnlDay: pd.length ? pd[pd.length - 1][1] : null, pnlMonth: pm.length ? pm[pm.length - 1][1] : null,
                  monthCurve: pm, weekCurve: pts((data.week || {}).pnlHistory), accountValue: av.length ? av[av.length - 1][1] : null,
                  volMonth: +(month.vlm || 0) };
    if (!(addr in wallets)) {
      let pos = {};
      try { pos = await readPositions(addr); } catch {}
      const l = (lb.rows || []).find(r => r.address === addr);
      const ps = Object.values(pos);
      Object.assign(out, { name: (l || {}).name || "", value: out.accountValue, positions: pos,
        long: ps.filter(p => p.side === "LONG").reduce((s, p) => s + p.value, 0),
        short: ps.filter(p => p.side === "SHORT").reduce((s, p) => s + p.value, 0), style: styles[addr] || null });
    }
    profiles[addr] = [now(), out];
    return out;
  }

  // ---------- profile page (#/wallet/0x...): the same payload as server.py's wallet_page ----------
  const wpCache = new Map(), wpPrices = { at: 0, px: {}, pairs: {} }, WP_ROWS = 200;
  async function wpPart(addr, part, ttl, fetchIt) {
    const key = addr + "|" + part, hit = wpCache.get(key);
    if (hit && now() - hit[0] < ttl) return hit;
    if (wpCache.size > 600) [...wpCache.keys()].slice(0, 200).forEach(k => wpCache.delete(k));
    const row = [now(), await fetchIt()];
    wpCache.delete(key); wpCache.set(key, row);
    return row;
  }
  async function spotPrices() {
    if (now() - wpPrices.at > 60) {
      const [m, ctxs] = await post({ type: "spotMetaAndAssetCtxs" }, 2);
      const mark = Object.fromEntries(ctxs.map(c => [c.coin, +(c.markPx || 0)])), names = Object.fromEntries(m.tokens.map(t => [t.index, t.name]));
      const px = { 0: 1 }, pairs = {};
      for (const u of m.universe.slice().sort((a, b) => (a.tokens[1] !== 0) - (b.tokens[1] !== 0))) {      // USDC pairs first
        const [base, quote] = u.tokens;
        pairs[u.name] = `${names[base] || "?"}/${names[quote] || "?"}`;
        if (!(base in px) && quote in px && mark[u.name]) px[base] = mark[u.name] * px[quote];
      }
      Object.assign(wpPrices, { at: now(), px, pairs });
    }
    return wpPrices;
  }
  async function wpTransfers(user) {       // oldest first and capped at 2000 rows: shorten the window until the newest fit
    let rows = [];
    for (const days of [90, 14, 2, 0.25]) {
      rows = await post({ type: "userNonFundingLedgerUpdates", user, startTime: Math.floor((now() - days * 86400) * 1000) }, 2);
      if (rows.length < 2000) break;
    }
    return rows.sort((a, b) => b.time - a.time).slice(0, WP_ROWS);
  }
  async function walletPage(addr) {
    if (!mk.dexs.length) await allMarkets();
    const ask = body => post({ ...body, user: addr }, 2);
    const top = (rows, key) => ({ n: rows.length, rows: rows.sort((a, b) => b[key] - a[key]).slice(0, WP_ROWS) });
    const parts = {
      mode: [300, () => ask({ type: "userAbstraction" })],
      spot: [20, () => ask({ type: "spotClearinghouseState" })],
      portfolio: [120, async () => Object.fromEntries(await ask({ type: "portfolio" }))],
      staking: [300, () => ask({ type: "delegatorSummary" })],
      vaults: [300, () => ask({ type: "userVaultEquities" })],
      lending: [300, () => ask({ type: "borrowLendUserState" })],
      orders: [45, async () => top(await ask({ type: "frontendOpenOrders", dex: "ALL_DEXS" }), "timestamp")],
      fills: [90, async () => top(await ask({ type: "userFills", aggregateByTime: true }), "time")],
      transfers: [180, () => wpTransfers(addr)],
    };
    const dexs = ["", ...mk.dexs], got = {}, errors = [];
    for (const dex of dexs) parts["dex:" + dex] = [20, () => ask(dex ? { type: "clearinghouseState", dex } : { type: "clearinghouseState" })];
    let prices = { px: {}, pairs: {} };
    await Promise.all([
      ...Object.entries(parts).map(([k, [ttl, fn]]) => wpPart(addr, k, ttl, fn).then(r => (got[k] = r), () => errors.push(k))),
      spotPrices().then(p => (prices = p), () => errors.push("prices")),
    ]);
    const data = k => (got[k] ? got[k][1] : null);
    if (!dexs.some(d => data("dex:" + d)) && !data("portfolio")) throw Object.assign(new Error("Couldn't load this wallet. Hyperliquid didn't respond. Try again."), { code: 502 });
    if (!mk.dexs.length) errors.push("dexs");
    const coins = new Set(["orders", "fills"].flatMap(k => (data(k) ? data(k).rows.map(r => r.coin) : [])));
    const held = new Set([0, 150, ...((data("spot") || {}).balances || []).map(b => b.token),
      ...((data("lending") || {}).tokenToState || []).map(x => x[0])]);             // 150 = HYPE, for staking
    const st = styles[addr], l = (lb.rows || []).find(r => r.address === addr);
    if (!st) queueStyle(addr, true);
    const ats = Object.keys(got).filter(k => k === "spot" || k.startsWith("dex:")).map(k => got[k][0]);
    return { address: addr, name: wallets[addr] || (l || {}).name || "", at: ats.length ? Math.min(...ats) : null,
      dexs: Object.fromEntries(dexs.map(d => [d, data("dex:" + d)])), settles: mk.settles || {},
      prices: Object.fromEntries(Object.entries(prices.px).filter(([t]) => held.has(+t))),
      pairs: Object.fromEntries([...coins].filter(c => prices.pairs[c]).map(c => [c, prices.pairs[c]])),
      style: st ? { style: st.style, holdMin: st.holdMin, trips: st.trips, perDay: st.perDay } : null, errors,
      ...Object.fromEntries(["mode", "spot", "portfolio", "staking", "vaults", "lending", "orders", "fills", "transfers"].map(k => [k, data(k)])) };
  }

  // ---------- profile pictures from your Pinterest board ----------
  async function avatarCatalog(refresh) {
    const c = cfg();
    let board = (c.pinterest_board || "").trim().replace(/^\/+|\/+$/g, "");
    if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(board)) {
      const ans = prompt("Pinterest board to pick profile pictures from, written as username/board-name");
      board = (ans || "").trim().replace(/^https?:\/\/[^/]+\//, "").replace(/^\/+|\/+$/g, "");
      if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(board)) throw new Error("Add a Pinterest board as username/board-name to use the picture catalog.");
      saveCfg({ ...c, pinterest_board: board });
    }
    let cat = get("avatarCatalog", { board, items: [] });
    if (cat.board !== board) cat = { board, items: [] };
    if (refresh || !cat.items.length) {
      const r = await fetch(`/pinterest/boards/${board}/pins/`);     // Vercel passes this on to Pinterest's public board feed
      if (!r.ok) throw new Error("Pinterest answered " + r.status);
      const pins = (await r.json()).data.pins;
      const known = new Set(cat.items.map(i => i.id));
      const fresh = [];
      for (const p of pins) {
        const im = p.images || {};
        const thumb = (im["236x"] || im["237x"] || {}).url, full = (im["564x"] || {}).url;
        if (p.id && thumb && full && !known.has(String(p.id))) fresh.push({ id: String(p.id), thumb, full });
      }
      cat = { board, items: fresh.concat(cat.items), fetched: now() };
      put("avatarCatalog", cat);
    }
    return cat;
  }

  // ---------- Matrix: price, OI, CVD and funding, liquidation map, whale lean ----------
  const MX_KEEP = 3 * 24 * 3600, MX_MAX_COINS = 20, WHALE_MIN = 1e6, WHALE_MAX = 1500;
  let mx = { coins: ["BTC", "ETH", "SOL", "HYPE"], hist: {}, flow: {}, histSince: {}, flowSince: {}, wsError: "", wsLive: false };
  const mxSeen = {};
  let whales = { pos: {}, value: {}, sweepStart: 0, sweepDone: 0, done: 0, total: 0 };
  let mxWs = null;
  function mxSave() {
    if (!wallets) return;
    put("matrix", { coins: mx.coins, hist: mx.hist, histSince: mx.histSince, flowSince: mx.flowSince, flow: mx.flow, saved: now() });
  }
  function mxLoad() {
    const d = get("matrix");
    if (d) {
      mx.coins = d.coins || mx.coins; mx.hist = d.hist || {}; mx.flow = d.flow || {};
      if (now() - (d.saved || 0) < 600) { mx.histSince = d.histSince || {}; mx.flowSince = d.flowSince || {}; }   // a quick reload still counts as continuous
    }
    const w = get("whales");
    if (w) Object.assign(whales, { pos: w.pos || {}, value: w.value || {}, sweepDone: w.sweepDone || 0 });
  }
  async function mxSampler() {
    let lastSave = now();
    for (;;) {
      try {
        const rows = Object.fromEntries((await allMarkets()).map(r => [r.coin, r]));
        const t = now();
        for (const c of mx.coins) {
          const r = rows[c];
          if (!r || !r.px) continue;
          const h = mx.hist[c] = mx.hist[c] || [];
          h.push([Math.round(t), r.px, r.oic || 0, r.funding]);
          if (!(c in mx.histSince)) mx.histSince[c] = t;
          while (h.length && h[0][0] < t - MX_KEEP) h.shift();
          const fl = mx.flow[c] || {};
          for (const k of Object.keys(fl)) if (+k < Math.floor((t - MX_KEEP) / 60)) delete fl[k];
        }
        if (now() - lastSave > 300) { mxSave(); lastSave = now(); }
      } catch {}
      await sleep((61 - now() % 60) * 1000);
    }
  }
  function mxTrades() {
    let backoff = 2, subs = new Set(), pingT = null;
    const connect = () => {
      let ws;
      try { ws = new WebSocket("wss://api.hyperliquid.xyz/ws"); } catch (e) { mx.wsError = String(e.message || e); return retry(); }
      mxWs = ws; subs = new Set();
      ws.onopen = () => { mx.wsLive = true; mx.wsError = ""; backoff = 2; syncSubs(); pingT = setInterval(() => ws.readyState === 1 && ws.send('{"method":"ping"}'), 40000); };
      ws.onmessage = m => {
        if (typeof m.data !== "string" || !m.data.startsWith('{"channel":"trades"')) return;
        const want = new Set(mx.coins);
        for (const t of JSON.parse(m.data).data || []) {
          const c = t.coin;
          if (!want.has(c)) continue;
          const s = mxSeen[c] = mxSeen[c] || { q: [], set: new Set() };
          if (s.set.has(t.tid)) continue;
          s.q.push(t.tid); s.set.add(t.tid);
          if (s.q.length > 5000) s.set.delete(s.q.shift());
          const k = Math.floor(t.time / 60000), fl = mx.flow[c] = mx.flow[c] || {};
          const b = fl[k] = fl[k] || [0, 0];
          b[t.side === "B" ? 0 : 1] += +t.px * +t.sz;
        }
      };
      ws.onclose = ws.onerror = () => {
        if (mxWs !== ws) return;
        mxWs = null; clearInterval(pingT);
        mx.wsLive = false; mx.wsError = mx.wsError || "feed disconnected"; mx.flowSince = {};   // a gap: CVD coverage restarts
        retry();
      };
    };
    const retry = () => { setTimeout(connect, backoff * 1000); backoff = Math.min(60, backoff * 2); };
    function syncSubs() {
      const ws = mxWs;
      if (!ws || ws.readyState !== 1) return;
      const want = new Set(mx.coins);
      for (const c of want) if (!subs.has(c)) {
        ws.send(JSON.stringify({ method: "subscribe", subscription: { type: "trades", coin: c } }));
        if (!(c in mx.flowSince)) mx.flowSince[c] = now();
      }
      for (const c of subs) if (!want.has(c)) ws.send(JSON.stringify({ method: "unsubscribe", subscription: { type: "trades", coin: c } }));
      subs = want;
    }
    mxTrades.sync = syncSubs;
    connect();
  }
  async function whaleWorker() {
    for (;;) {
      if (!lb.rows) { await sleep(30000); continue; }
      const cand = lb.rows.filter(r => r.value >= WHALE_MIN && ((r.perf.month || {}).vlm || 0) > 0 && !/HLP|Liquidat|Hyperliquidity/i.test(r.name || ""))
        .sort((a, b) => b.value - a.value).slice(0, WHALE_MAX);
      Object.assign(whales, { sweepStart: now(), done: 0, total: cand.length });
      for (let i = 0; i < cand.length; i++) {
        const a = cand[i].address;
        if (!(a in wallets)) {             // tracked wallets come from the live poller instead
          try {
            const st = await post({ type: "clearinghouseState", user: a }, 1);
            const pos = {};
            for (const ap of st.assetPositions || []) {
              const p = ap.position, sz = +p.szi;
              if (sz) pos[p.coin] = [sz > 0 ? 1 : -1, Math.abs(+p.positionValue), p.liquidationPx ? +p.liquidationPx : null];
            }
            whales.pos[a] = pos;
            whales.value[a] = +((st.marginSummary || {}).accountValue || cand[i].value);
          } catch { await sleep(10000); }
          await sleep(1200);
        }
        whales.done = i + 1;
        if (i % 25 === 24) put("whales", { pos: whales.pos, value: whales.value, sweepDone: whales.sweepDone });
      }
      const keep = new Set(cand.map(r => r.address));
      for (const a of Object.keys(whales.pos)) if (!keep.has(a)) { delete whales.pos[a]; delete whales.value[a]; }
      whales.sweepDone = now();
      put("whales", { pos: whales.pos, value: whales.value, sweepDone: whales.sweepDone });
      await sleep(60000);
    }
  }
  // Everyone who traded through pump.fun or fomo in the last 7 days, whatever their size, for the liquidation map (as in
  // server.py): one account per second in turns, never-read first (busiest first), then the longest-unread, with open
  // positions counting 6x. Starts the first time Order Flow or the Matrix asks, so other visits don't download the lists.
  const appSweep = { started: false, total: 0, read: 0 };
  let appPos = {}, appVal = {}, appRead = {};
  function appTradersAll() {
    const vols = {};
    for (const app of Object.keys(APPS)) for (const [a, u] of Object.entries((appViews[app + 7] || {}).users || {})) vols[a] = (vols[a] || 0) + u.v;
    return vols;
  }
  async function appSweepWorker() {
    const saved = get("appPositions", {});
    appPos = saved.pos || {}; appVal = saved.value || {}; appRead = saved.read || {};
    for (;;) {
      for (const app of Object.keys(APPS)) { const v = appViews[app + 7]; if (!v || now() - v.at > 3 * 3600) await loadApp(app, 7); }
      const vols = appTradersAll();
      const cand = Object.keys(vols).filter(a => !(a in whales.pos) && !(a in wallets));
      appSweep.total = cand.length;
      appSweep.read = cand.filter(a => a in appRead).length;
      if (!cand.length) { await sleep(60000); continue; }
      const t = now(), prio = a => !(a in appRead) ? 1e12 + vols[a] : (t - appRead[a]) * (a in appPos ? 6 : 1);
      for (const a of cand.sort((x, y) => prio(y) - prio(x)).slice(0, 200)) {
        try {
          const st = await post({ type: "clearinghouseState", user: a }, 1), pos = {};
          for (const ap of st.assetPositions || []) {
            const p = ap.position, sz = +p.szi;
            if (sz) pos[p.coin] = [sz > 0 ? 1 : -1, Math.abs(+p.positionValue), p.liquidationPx ? +p.liquidationPx : null];
          }
          if (Object.keys(pos).length) appPos[a] = pos; else delete appPos[a];
          appVal[a] = +((st.marginSummary || {}).accountValue || 0);
          if (!(a in appRead)) appSweep.read++;
          appRead[a] = now();
        } catch { await sleep(10000); }
        await sleep(1000);
      }
      const keep = new Set(cand);
      for (const d of [appPos, appVal, appRead]) for (const a of Object.keys(d)) if (!keep.has(a)) delete d[a];
      appSweep.read = cand.filter(a => a in appRead).length;
      put("appPositions", { pos: appPos, value: appVal, read: appRead });
    }
  }
  // Ourbit: which Hyperliquid coin is which Ourbit future (same as server.py's ourbit_map; Ourbit's list comes through
  // the site's /ourbit-api rewrite because Ourbit doesn't allow other sites to read it)
  const OURBIT_ALIAS = { GOLD: ["XAU", "XAUT"], SP500: ["SPX500", "SPX"], PLATINUM: ["XPT"], PALLADIUM: ["XPD"],
    PUMP: ["PUMPFUN"], TRUMP: ["TRUMPSOL", "TRUMPOFFICIAL"], NEIRO: ["NEIROCTO"], CL: ["WTI", "USOIL"] };
  const ourbit = { at: 0, map: {} };
  async function ourbitMap() {
    if (now() - ourbit.at < 3600) return ourbit.map;
    try {
      const get = async p => (await (await fetch("/ourbit-api/" + p)).json()).data;
      const [markets, contracts, tickers] = await Promise.all([allMarkets(), get("detail"), get("ticker")]);
      const price = Object.fromEntries(tickers.map(t => [t.symbol, t.lastPrice])), byBase = {};
      for (const c of contracts) if (c.settleCoin === "USDT" && c.quoteCoin === "USDT" && !c.isHidden && c.state === 0)
        (byBase[String(c.baseCoin || "").toUpperCase()] ||= []).push(c.symbol);
      const out = {};
      for (const m of markets) {
        let name = m.coin.split(":").pop(), k = 1;
        if (/^k[A-Z]/.test(name)) { name = name.slice(1); k = 1000; }
        name = name.toUpperCase();
        for (const base of [name, ...(OURBIT_ALIAS[name] || []), "1000" + name]) {
          const mult = base.startsWith("1000") && base !== name ? 1000 : 1;
          const sym = (byBase[base] || []).find(x => price[x] && m.px && (m.px / k) / (price[x] / mult) > 0.8 && (m.px / k) / (price[x] / mult) < 1.25);
          if (sym) { out[m.coin] = sym; break; }
        }
      }
      Object.assign(ourbit, { at: now(), map: out });
    } catch { ourbit.at = now() - 3000; }
    return ourbit.map;
  }
  // find whoever holds a position like the one on a share card (same as server.py's find_position)
  async function findPosition(q) {
    startAppSweep();
    const coin = (q.coin || "").trim(), side = (q.side || "LONG").toUpperCase() === "LONG" ? 1 : -1;
    const size = +(q.size || 0), cardPx = +(q.price || 0), lev = +(q.lev || 0);
    if (!coin || !(size > 0)) return { error: "Fill in the coin and the size." };
    let mid = null;
    try { mid = +((await allMids())[coin] || 0) || null; } catch {}
    const want = mid && cardPx ? size * mid / cardPx : size, norm = c => c.split(":").pop().toUpperCase(), known = {};
    for (const book of [whales.pos, appPos]) for (const [a, ps] of Object.entries(book))
      for (const [c, p] of Object.entries(ps)) if (norm(c) === norm(coin) && p[0] === side) known[a] = p[1];
    for (const a of Object.keys(wallets)) for (const [c, p] of Object.entries((snapshots[a] || {}).positions || {}))
      if (norm(c) === norm(coin) && (p.side === "LONG" ? 1 : -1) === side) known[a] = p.value;
    const near = Object.keys(known).sort((a, b) => Math.abs(known[a] - want) - Math.abs(known[b] - want)).slice(0, 8)
      .filter(a => Math.abs(known[a] - want) / want < 0.35);
    const tags = {};
    for (const [app, info] of Object.entries(APPS)) for (const a of Object.keys((appViews[app + 7] || {}).users || {})) (tags[a] ||= []).push(info.name);
    const rows = [];
    for (const a of near) {
      let st; try { st = await post({ type: "clearinghouseState", user: a }, 1); } catch { continue; }
      for (const ap of st.assetPositions || []) {
        const p = ap.position, szi = +p.szi;
        if (norm(p.coin) !== norm(coin) || !szi || (szi > 0) !== (side > 0)) continue;
        const val = Math.abs(+p.positionValue), l = (p.leverage || {}).value;
        const off = cardPx ? Math.abs(Math.abs(szi) - size / cardPx) / (size / cardPx) : Math.abs(val - want) / want;
        rows.push({ address: a, coin: p.coin, apps: tags[a] || [], tracked: a in wallets, value: val, size: Math.abs(szi), entry: +p.entryPx,
                    lev: l, levType: (p.leverage || {}).type, off, levMatch: !!(lev && l && Math.abs(l - lev) < 0.5) });
      }
    }
    rows.sort((x, y) => (lev ? (y.levMatch - x.levMatch) : 0) || x.off - y.off);
    return { coin, want, searched: Object.keys(known).length, rows, appScan: { total: appSweep.total, read: appSweep.read } };
  }
  function startAppSweep() { if (!appSweep.started && !LITE) { appSweep.started = true; appSweepWorker(); } }
  async function appTags() {
    startAppSweep();
    const apps = {};
    for (const [app, info] of Object.entries(APPS)) apps[info.name] = Object.keys((appViews[app + 7] || {}).users || {});
    return { apps, ready: Object.keys(APPS).every(app => appViews[app + 7]) };
  }

  const mxCache = {};
  async function cached(key, ttl, fn) {
    const hit = mxCache[key];
    if (hit && now() - hit[0] < ttl) return hit[1];
    try { const d = await fn(); mxCache[key] = [now(), d]; return d; } catch { return hit ? hit[1] : null; }
  }
  const thin = (arr, n = 120) => {
    if (arr.length <= n) return arr;
    const step = arr.length / n;
    return Array.from({ length: n - 1 }, (_, i) => arr[Math.floor(i * step)]).concat([arr[arr.length - 1]]);
  };
  const fundingLevel = f => f >= 5e-5 ? "very positive" : f > 1.5e-5 ? "positive" : f < -5e-6 ? "negative" : "neutral";
  const MX_TH = { 60: [0.4, 0.5, 0.03], 240: [0.8, 1.0, 0.03], 1440: [2.0, 2.5, 0.02] };
  const MX_ROWS = [
    { id: 1, name: "Healthy uptrend", need: { p: "up", oi: "up", cvd: "up", f: "neutral" }, lean: 1, leanText: "Bullish", meaning: "New longs are aggressive, room to run." },
    { id: 2, name: "Short squeeze / covering", need: { p: "up", oi: "down", ft: "falling" }, lean: -1, leanText: "Weak rally", meaning: "Shorts covering, not new buyers: often fades." },
    { id: 3, name: "Limit sellers absorbing", need: { p: "up", oi: "up", cvd: "down" }, lean: 0, leanText: "May stall", meaning: "Passive sellers soak up the buying: the rally may stall at this level." },
    { id: 4, name: "Crowded longs", need: { p: "flat", oih: "high", f: "very positive" }, lean: -1, leanText: "Long squeeze risk", meaning: "Longs paying up while price stalls: watch the liquidation levels below." },
    { id: 5, name: "Aggressive new shorts", need: { p: "down", oi: "up", cvd: "down", f: "negative" }, lean: -1, leanText: "Bearish (squeeze fuel)", meaning: "Trend down, but shorts paying funding build squeeze fuel." },
    { id: 6, name: "Longs capitulating", need: { p: "down", oi: "down" }, lean: 1, leanText: "Bottoming", meaning: "Longs flushing out: often near a bottom once OI is cleared." },
  ];

  async function mxCoin(c, win, mkt) {
    const t = now(), start = t - win * 60;
    const [thP, thOi, thCvd] = MX_TH[win];
    const m = mkt[c] || {}, px = m.px;
    const hist = (mx.hist[c] || []).slice(), fl = mx.flow[c] || {};
    const hSince = mx.histSince[c], fSince = mx.flowSince[c];
    const hWin = hist.filter(h => h[0] >= start);
    const hCover = hSince && hWin.length ? (t - Math.max(hSince, hWin[0][0])) / 60 : 0;
    const hOk = hCover >= win * 0.9;
    let pSeries;
    if (hOk) pSeries = hWin.map(h => [h[0], h[1]]);
    else {
      const iv = { 60: "1m", 240: "5m", 1440: "15m" }[win];
      const cs = (await cached(`candles|${c}|${win}`, 120, () => post({ type: "candleSnapshot", req: { coin: c, interval: iv, startTime: Math.floor(start * 1000), endTime: Math.floor(t * 1000) } }, 1))) || [];
      pSeries = cs.map(k => [k.t / 1000, +k.o]).concat(px && cs.length ? [[t, px]] : []);
    }
    const p0 = pSeries.length ? pSeries[0][1] : null;
    const pChg = px && p0 ? (px / p0 - 1) * 100 : null;
    const pDir = pChg == null ? null : pChg >= thP ? "up" : pChg <= -thP ? "down" : "flat";
    const oic = m.oic;
    const oiChg = hOk && oic && hWin[0][2] ? (oic / hWin[0][2] - 1) * 100 : null;
    const oiDir = oiChg == null ? null : oiChg >= thOi ? "up" : oiChg <= -thOi ? "down" : "flat";
    const fullSpan = hSince && hist.length ? (t - hSince) / 3600 : 0;
    let oih = null;
    if (fullSpan >= 12 && oic) {
      const top = Math.max(...hist.filter(h => h[0] >= hSince).map(h => h[2]));
      const day = hist.filter(h => h[0] >= t - 86400);
      const dChg = fullSpan >= 23 && day.length && day[0][2] ? (oic / day[0][2] - 1) * 100 : 0;
      oih = oic >= top * 0.97 || dChg >= 8 ? "high" : "normal";
    }
    const fNow = m.funding;
    let f0;
    if (hOk) f0 = hWin[0][3];
    else {
      const fh = (await cached(`funding|${c}`, 900, () => post({ type: "fundingHistory", coin: c, startTime: Math.floor((t - 26 * 3600) * 1000) }, 1))) || [];
      const older = fh.filter(x => x.time / 1000 <= start + 1800).map(x => +x.fundingRate);
      f0 = older.length ? older[older.length - 1] : fh.length ? +fh[0].fundingRate : null;
    }
    const fLvl = fNow != null ? fundingLevel(fNow) : null;
    const fTr = fNow == null || f0 == null ? null : fNow - f0 < -4e-6 ? "falling" : fNow - f0 > 4e-6 ? "rising" : "steady";
    const m0 = Math.floor(start / 60), m1 = Math.floor(t / 60);
    const mins = [];
    for (let k = m0; k <= m1; k++) if (fl[k]) mins.push([k, fl[k]]);
    const buy = mins.reduce((s, [, v]) => s + v[0], 0), sell = mins.reduce((s, [, v]) => s + v[1], 0);
    const fCover = fSince ? (t - Math.max(fSince, start)) / 60 : 0;
    const cvdOk = fSince != null && fCover >= win * 0.9;
    const cvd = buy - sell, vol = buy + sell;
    const cvdDir = !cvdOk || !vol ? null : cvd / vol >= thCvd ? "up" : cvd / vol <= -thCvd ? "down" : "flat";
    let run = 0;
    const cvdSeries = mins.map(([k, v]) => { run += v[0] - v[1]; return [k * 60, Math.round(run)]; });
    const have = { p: pDir, oi: oiDir, cvd: cvdDir, f: fLvl, ft: fTr, oih };
    let best = null, partial = null;
    for (const row of MX_ROWS) {
      const need = row.need, keys = Object.keys(need);
      const ok = keys.filter(k => have[k] === need[k]).length;
      const unknown = keys.filter(k => have[k] == null);
      const bad = keys.length - ok - unknown.length;
      if (bad === 0 && !unknown.length) { if (!best || keys.length > Object.keys(best.need).length) best = row; }
      else if (have.p === need.p && bad + unknown.length === 1 && ok >= 2) { if (!partial || ok > partial[1]) partial = [row, ok, unknown]; }
    }
    let signal;
    if (best) signal = { ...best, match: "full" };
    else if (partial) signal = { ...partial[0], match: partial[2].length ? "waiting" : "partial", missing: partial[2] };
    else signal = { id: 0, name: "No clear setup", lean: 0, leanText: "Neutral", match: "none", meaning: "Price, OI, CVD and funding don't line up with any row right now." };
    delete signal.need;
    // liquidation map from the positions we can see: $1M+ accounts plus your tracked wallets
    const pos = [];
    for (const ps of Object.values(whales.pos)) { const p = ps[c]; if (p) pos.push([p[0], p[1], p[2], true]); }
    for (const [a, ps] of Object.entries(appPos)) { const p = ps[c]; if (p && !(a in whales.pos) && !(a in wallets)) pos.push([p[0], p[1], p[2], (appVal[a] || 0) >= WHALE_MIN]); }
    let tLong = 0, tShort = 0;
    for (const a of Object.keys(wallets)) {
      const s = snapshots[a];
      const p = s && (s.positions || {})[c];
      if (!p) continue;
      const sgn = p.side === "LONG" ? 1 : -1;
      pos.push([sgn, p.value, p.liq, (s.value || 0) >= WHALE_MIN]);
      if (sgn > 0) tLong += p.value; else tShort += p.value;
    }
    const buckets = {};
    for (const [sgn, val, liq] of pos) {
      if (!liq || !px) continue;
      const pct = (liq / px - 1) * 100;
      if (Math.abs(pct) > 30) continue;
      const k = Math.round(pct / 0.25), b = buckets[k] = buckets[k] || [0, 0];
      b[sgn > 0 ? 0 : 1] += val;
    }
    const liq = Object.keys(buckets).map(Number).sort((a, b) => a - b).map(k => [k * 0.25, Math.round(buckets[k][0]), Math.round(buckets[k][1])]);
    const magnet = (side, lo, hi) => {
      const agg = {};
      for (const [pct, lv, sv] of liq) if (pct >= lo && pct <= hi) { const k = Math.round(pct * 2) / 2; agg[k] = (agg[k] || 0) + (side === "long" ? lv : sv); }
      const ks = Object.keys(agg);
      if (!ks.length) return null;
      const k = ks.reduce((a, b) => (agg[b] > agg[a] ? b : a));
      const floor = Math.max(250000, 0.0002 * (m.oi || 0));
      return agg[k] >= floor ? { pct: +k, px: px * (1 + k / 100), usd: Math.round(agg[k]) } : null;
    };
    const below = magnet("long", -10, 0), above = magnet("short", 0, 10);
    const wLong = pos.filter(p => p[3] && p[0] > 0).reduce((s, p) => s + p[1], 0);
    const wShort = pos.filter(p => p[3] && p[0] < 0).reduce((s, p) => s + p[1], 0);
    const wN = pos.filter(p => p[3]).length;
    const vMx = signal.match === "full" || signal.match === "partial" ? signal.lean : 0;
    let vMag = 0;
    if (above || below) vMag = ((above || {}).usd || 0) > ((below || {}).usd || 0) ? 1 : -1;
    const gross = wLong + wShort;
    const vWh = wN < 5 || !gross || Math.abs(wLong - wShort) < 0.1 * gross ? 0 : wLong > wShort ? 1 : -1;
    let lean, why;
    if (vMx && vMx === vMag) [lean, why] = [vMx, "matrix and liquidation magnet agree"];
    else if (vWh && (vMx !== vMag || !vMx)) [lean, why] = [vWh, "whales break the tie"];
    else [lean, why] = [vMx || vMag, vMx ? "matrix" : vMag ? "liquidation magnet" : "no lean"];
    return { coin: c, px, chg24: m.chg, oiUsd: m.oi, maxLev: m.maxLev,
      price: { chg: pChg, dir: pDir, series: thin(pSeries.map(([tt, v]) => [Math.round(tt), v])) },
      oi: { chg: oiChg, dir: oiDir, high: oih, coverMin: Math.round(hCover), spanH: Math.round(fullSpan * 10) / 10, series: thin(hWin.map(h => [h[0], h[2]])) },
      cvd: { value: cvd, vol, buy, sell, dir: cvdDir, coverMin: Math.round(fCover), series: thin(cvdSeries) },
      funding: { now: fNow, start: f0, level: fLvl, trend: fTr }, signal, have,
      liq: { buckets: liq, above, below, positions: pos.length, seenUsd: Math.round(pos.reduce((s, p) => s + p[1], 0)) },
      whales: { long: wLong, short: wShort, n: wN }, tracked: { long: tLong, short: tShort },
      votes: { matrix: vMx, magnet: vMag, whales: vWh, lean, why } };
  }
  async function matrixView(win) {
    win = MX_TH[win] ? win : 240;
    const mkt = Object.fromEntries((await allMarkets()).map(r => [r.coin, r]));
    const rows = [];
    for (const c of mx.coins) {
      try { rows.push(await mxCoin(c, win, mkt)); } catch (e) { rows.push({ coin: c, error: String(e.message || e).slice(0, 150) }); }
    }
    return { window: win, coins: mx.coins.slice(), rows,
      table: MX_ROWS.map(({ id, name, need, lean, leanText, meaning }) => ({ id, name, need, lean, leanText, meaning })),
      whaleScan: { done: whales.done, total: whales.total, sweepDone: whales.sweepDone, accounts: Object.keys(whales.pos).length },
      appScan: { total: appSweep.total, read: appSweep.read, accounts: Object.keys(appPos).length },
      feed: { live: mx.wsLive, error: mx.wsError }, now: now() };
  }

  // ---------- what the page asks for ----------
  function positionsWithOpens(s) {
    const opens = s.opens || {}, out = {};
    for (const [c, p] of Object.entries(s.positions || {})) out[c] = { ...p, opened: (opens[c] || {}).t, openExact: (opens[c] || {}).exact || false };
    return out;
  }
  function statePayload() {
    const c = cfg();
    const ws = Object.entries(wallets).map(([a, label]) => {
      const s = snapshots[a] || {}, pos = positionsWithOpens(s), ps = Object.values(pos);
      const st = styles[a];
      return { address: a, label, value: s.value, upnl: s.upnl, positions: pos,
        long: ps.filter(p => p.side === "LONG").reduce((x, p) => x + p.value, 0),
        short: ps.filter(p => p.side === "SHORT").reduce((x, p) => x + p.value, 0),
        lastActive: s.lastActive, updated: s.updated, error: s.error || "", muted: muted.has(a), avatar: avatars[a] || null,
        fav: favorites.has(a), nameColor: (nameStyles[a] || {}).color, nameEffect: (nameStyles[a] || {}).effect,
        style: st ? Object.fromEntries(Object.entries(st).filter(([k]) => k !== "heat")) : null };
    });
    const settings = {};
    for (const k of ["poll_seconds", "min_position_usd", "min_change_pct", "toast", "sound_long", "sound_short", "sound_volume"]) settings[k] = c[k];
    return { wallets: ws, events: events.slice(-300), status: { ...status }, settings, telegram: false, now: now() };
  }

  const NAME_COLOR_RE = /^(#[0-9a-fA-F]{6}|var\(--(lime|pink|violet|long|short|warn|ink)\))$/;
  const SOUND_RE = /^(beep|pop|ping|pistol|windows|none|file:[A-Za-z0-9 _().-]{1,80})$/;
  const SOUND_EXT = [".mp3", ".wav", ".ogg", ".m4a"];
  const soundList = () => Object.keys(sounds).sort();

  // A backup holds the whole wallet list: names, pictures, favorites, name colors and muted wallets.
  // The desktop app's backup script writes the same shape, so both import here.
  function backup() {
    const own = obj => Object.fromEntries(Object.entries(obj).filter(([a]) => a in wallets));
    return { perpDesk: "backup", version: 1, wallets, favorites: [...favorites], nameStyles: own(nameStyles),
      avatars: own(avatars), muted: [...muted] };
  }
  function restore(data) {
    if (!data || data.perpDesk !== "backup" || typeof data.wallets !== "object")
      throw Object.assign(new Error("That file isn't a Perp Desk backup."), { code: 400 });
    let n = 0;
    for (const [a, l] of Object.entries(data.wallets)) {
      const addr = a.toLowerCase();
      if (!/^0x[0-9a-f]{40}$/.test(addr)) continue;
      wallets[addr] = String(l || "").trim().slice(0, 60) || addr.slice(0, 8);
      n++;
    }
    for (const a of data.favorites || []) if (a.toLowerCase() in wallets) favorites.add(a.toLowerCase());
    for (const a of data.muted || []) if (a.toLowerCase() in wallets) muted.add(a.toLowerCase());
    for (const [a, s] of Object.entries(data.nameStyles || {})) {
      const style = {};
      if (s && NAME_COLOR_RE.test(s.color || "")) style.color = s.color;
      if (s && s.effect === "rainbow") style.effect = "rainbow";
      if (a.toLowerCase() in wallets && Object.keys(style).length) nameStyles[a.toLowerCase()] = style;
    }
    for (const [a, img] of Object.entries(data.avatars || {})) {
      const ok = typeof img === "string" && (/^data:image\/(png|jpeg|jpg|gif|webp);base64,/.test(img) && img.length <= 4100000
        || /^https:\/\/i\.pinimg\.com\//.test(img));
      if (ok && a.toLowerCase() in wallets) avatars[a.toLowerCase()] = img;
    }
    put("favorites", [...favorites]); put("muted", [...muted]); put("nameStyles", nameStyles); put("avatars", avatars);
    return n;
  }

  // ---------- accounts (account.js) ----------
  // Everything is changed in place, so the background loops keep seeing the same objects.
  function clearAccountData() {
    for (const a of Object.keys(wallets)) delete wallets[a];
    for (const o of [nameStyles, avatars]) for (const a of Object.keys(o)) delete o[a];
    favorites.clear(); muted.clear();
  }
  const accountApi = {
    snapshot: () => ({ ...backup(), config: get("config", {}) }),
    // replace: this browser takes the account's copy. merge: the account's copy is added to what's here (the account wins on names).
    apply(data, mode) {
      applying = true;
      try {
        if (mode === "replace") clearAccountData();
        if (data && data.perpDesk === "backup") restore(data);
        if (data && data.config && typeof data.config === "object")
          put("config", mode === "replace" ? data.config : Object.assign(get("config", {}), data.config));
        saveWallets(); flush();
      } finally { applying = false; }
      kickPoll();
    },
    // signing out leaves nothing of the account in this browser
    async wipe() {
      applying = true;
      try {
        clearAccountData();
        events.length = 0;
        saveWallets(); put("nameStyles", nameStyles); put("avatars", avatars); put("config", {});
        put("favorites", []); put("muted", []); put("events", []);
      } finally { applying = false; }
      clearTimeout(flushT);
      await flush();
    },
  };

  async function handleGet(path, q) {
    switch (path) {
      case "/api/state": return statePayload();
      case "/api/sounds": return { files: soundList() };
      case "/api/wallet": {
        const addr = (q.address || "").toLowerCase();
        let fills = [];
        try { fills = (await post({ type: "userFills", user: addr })).slice(0, 60); } catch {}
        const s = snapshots[addr] || {};
        return { address: addr, label: wallets[addr] || "", value: s.value, positions: positionsWithOpens(s), fills };
      }
      case "/api/ourbit-map": return { map: await ourbitMap() };
      case "/api/markets": {
        const [, order] = coinGroups();
        return { markets: await allMarkets(), groups: order.concat([BUILDER_GROUP, "Other"].filter(g => !order.includes(g))) };
      }
      case "/api/mids": return allMids();
      case "/api/price": return coinPrice(q.coin || "");
      case "/api/activity": {
        const want = (q.address || "all").toLowerCase();
        const addrs = want === "all" ? Object.keys(wallets) : want === "lb" ? lbLast.slice() : ADDR_RE.test(want) ? [want] : [];
        const out = {};
        let pending = 0;
        for (const a of addrs) {
          const st = styles[a];
          if (!st || !st.heat || now() - (st.at || 0) > (a in wallets ? HEAT_TTL : STYLE_TTL)) { pending++; queueStyle(a, true); }
          if (st && st.heat) out[a] = st.heat;
        }
        return { wallets: out, pending, total: addrs.length, addrs };
      }
      case "/api/profile": {
        const addr = (q.address || "").toLowerCase();
        if (!ADDR_RE.test(addr)) throw Object.assign(new Error("bad address"), { code: 400 });
        return profile(addr);
      }
      case "/api/wallet-page": {
        const addr = (q.address || "").toLowerCase();
        if (!ADDR_RE.test(addr)) throw Object.assign(new Error("That isn't a valid wallet address."), { code: 400 });
        return walletPage(addr);
      }
      case "/api/candles": {
        const iv = q.interval || "15m";
        if (!["1m", "5m", "15m", "1h", "4h", "1d"].includes(iv)) throw Object.assign(new Error("bad interval"), { code: 400 });
        return post({ type: "candleSnapshot", req: { coin: q.coin || "", interval: iv, startTime: Math.floor(+q.start), endTime: Math.floor(+q.end) } });
      }
      case "/api/trade-fills": {      // newest first, then older pages back to start (same as server.py)
        const start = Math.floor(+q.start), user = (q.address || "").toLowerCase();
        let fills = await post({ type: "userFills", user });
        if (fills.length >= 2000 && fills[fills.length - 1].time > start) {
          let s0 = start; const stop = fills[fills.length - 1].time - 1;
          for (let i = 0; i < 4; i++) {
            let page; try { page = await post({ type: "userFillsByTime", user, startTime: s0, endTime: stop }); } catch { break; }
            fills = fills.concat(page);
            if (page.length < 2000) break;
            s0 = page[page.length - 1].time + 1;
          }
        }
        const seen = new Set();
        return fills.filter(f => f.coin === q.coin && f.time >= start && !seen.has(f.tid) && seen.add(f.tid)).sort((a, b) => a.time - b.time);
      }
      case "/api/avatar-catalog": return avatarCatalog(q.refresh === "1");
      case "/api/leaderboard": return leaderboardQuery(q);
      case "/api/app-traders": return appTradersQuery(q);
      case "/api/app-tags": return appTags();
      case "/api/find-position": return findPosition(q);
      case "/api/matrix": startAppSweep(); return matrixView(+(q.window || 240));
      case "/api/info": return { localUrl: location.origin, remoteUrl: "" };
      case "/api/trade": return { web: true };      // trading needs the key on your own computer: desktop app only
      case "/api/update": return { web: true };      // the website is always the newest version
      case "/api/export": return new Response(JSON.stringify(backup()), { headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    throw Object.assign(new Error("not found"), { code: 404 });
  }

  async function handlePost(path, b) {
    const addr = (b.address || "").trim().toLowerCase();
    const known = () => { if (!(addr in wallets)) throw Object.assign(new Error("Unknown wallet."), { code: 404 }); };
    switch (path) {
      case "/api/matrix/coins": {
        const known = new Set((await allMarkets()).map(r => r.coin));
        const coins = [];
        for (const c of b.coins || []) if (typeof c === "string" && known.has(c) && !coins.includes(c)) coins.push(c);
        coins.splice(MX_MAX_COINS);
        for (const c of mx.coins) if (!coins.includes(c)) for (const k of ["hist", "flow", "histSince", "flowSince"]) delete mx[k][c];
        mx.coins = coins;
        mxSave();
        if (mxTrades.sync) mxTrades.sync();
        return { ok: true, coins };
      }
      case "/api/wallets/avatar-from-catalog": {
        known();
        const item = (await avatarCatalog(false)).items.find(i => i.id === String(b.id || ""));
        if (!item || !item.full.startsWith("https://i.pinimg.com/")) throw Object.assign(new Error("That picture isn't in the catalog."), { code: 400 });
        avatars[addr] = item.full; put("avatars", avatars);
        return { ok: true };
      }
      case "/api/wallets/add": {
        if (!(addr.startsWith("0x") && addr.length === 42)) throw Object.assign(new Error("That doesn't look like a Hyperliquid address (0x + 40 characters)."), { code: 400 });
        wallets[addr] = (b.label || "").trim() || addr.slice(0, 8);
        saveWallets(); kickPoll();
        return { ok: true };
      }
      case "/api/wallets/remove":
        delete wallets[addr]; delete snapshots[addr]; muted.delete(addr);
        saveWallets(); put("muted", [...muted]);
        return { ok: true };
      case "/api/wallets/rename":
        if (addr in wallets) { wallets[addr] = (b.label || "").trim() || wallets[addr]; saveWallets(); }
        return { ok: true };
      case "/api/wallets/avatar": {
        known();
        const img = b.image;
        if (img) {
          const m = /^data:image\/(png|jpeg|jpg|gif|webp);base64,/.exec(img);
          if (!m) throw Object.assign(new Error("Use a PNG, JPG, GIF or WebP picture."), { code: 400 });
          if (img.length > 4100000) throw Object.assign(new Error("That picture is too big (3 MB max)."), { code: 400 });
          avatars[addr] = img;
        } else delete avatars[addr];
        put("avatars", avatars);
        return { ok: true };
      }
      case "/api/wallets/fav":
        known();
        b.fav ? favorites.add(addr) : favorites.delete(addr);
        put("favorites", [...favorites]);
        return { ok: true };
      case "/api/wallets/namestyle": {
        known();
        const color = (b.color || "").trim(), effect = b.effect === "rainbow" ? "rainbow" : null;
        if (color && !NAME_COLOR_RE.test(color)) throw Object.assign(new Error("Pick a color from the list or a #rrggbb color."), { code: 400 });
        const style = {};
        if (color) style.color = color;
        if (effect) style.effect = effect;
        if (Object.keys(style).length) nameStyles[addr] = style; else delete nameStyles[addr];
        put("nameStyles", nameStyles);
        return { ok: true };
      }
      case "/api/wallets/mute":
        b.muted ? muted.add(addr) : muted.delete(addr);
        put("muted", [...muted]);
        return { ok: true };
      case "/api/import": {
        const text = String(b.text || "").trim();
        if (text.startsWith("{")) {
          let data;
          try { data = JSON.parse(text); } catch { throw Object.assign(new Error("That backup file is damaged. Export it again and retry."), { code: 400 }); }
          const n = restore(data);
          saveWallets(); kickPoll();
          return { ok: true, added: n };
        }
        const added = parseWalletLines(text);
        Object.assign(wallets, added);
        saveWallets(); kickPoll();
        return { ok: true, added: Object.keys(added).length };
      }
      case "/api/settings": {
        const c = cfg();
        for (const k of ["poll_seconds", "min_position_usd", "min_change_pct"])
          if (k in b) c[k] = k === "poll_seconds" ? Math.max(5, b[k] | 0) : Math.max(1, +b[k]);
        if ("toast" in b) c.toast = !!b.toast;
        for (const k of ["sound_long", "sound_short"]) if (k in b && SOUND_RE.test(String(b[k]))) c[k] = String(b[k]);
        if ("sound_volume" in b) c.sound_volume = Math.min(1, Math.max(0, +b.sound_volume));
        saveCfg(c);
        return { ok: true };
      }
      case "/api/shutdown": return { ok: true };
      case "/api/test-toast":
        if (typeof Notification !== "undefined" && Notification.permission === "granted")
          try { new Notification("Perp Desk: test", { body: "If you can see this, notifications work.", icon: "/icon.png" }); } catch {}
        return { ok: true };
      case "/api/sounds/upload": {
        const name = String(b.name || ""), dot = name.lastIndexOf(".");
        const ext = dot >= 0 ? name.slice(dot).toLowerCase() : "";
        const stem = (dot >= 0 ? name.slice(0, dot) : name).replace(/[^A-Za-z0-9 _().-]/g, "").trim().slice(0, 60) || "sound";
        if (!/^data:audio\/[a-z0-9.+-]+;base64,/.test(b.data || "") || !SOUND_EXT.includes(ext)) throw Object.assign(new Error("Use an MP3, WAV, OGG or M4A file."), { code: 400 });
        if (b.data.length > 4100000) throw Object.assign(new Error("That sound is too big (3 MB max)."), { code: 400 });
        sounds[stem + ext] = b.data; put("sounds", sounds);
        return { ok: true, name: stem + ext, files: soundList() };
      }
      case "/api/sounds/delete": {
        delete sounds[b.name]; put("sounds", sounds);
        const c = cfg();
        for (const k of ["sound_long", "sound_short"]) if (c[k] === "file:" + b.name) c[k] = "beep";
        saveCfg(c);
        return { ok: true, files: soundList() };
      }
      case "/api/leaderboard/refresh": loadLeaderboard(true); return { ok: true };
    }
    throw Object.assign(new Error("not found"), { code: 404 });
  }

  let pollKick = null;
  const kickPoll = () => { if (pollKick) pollKick(); };

  // ---------- start ----------
  const ready = (async () => {
    await loadAll();
    wallets = get("wallets", {});
    events = get("events", []);
    muted = new Set(get("muted", []));
    favorites = new Set(get("favorites", []));
    nameStyles = get("nameStyles", {});
    avatars = get("avatars", {});
    sounds = get("sounds", {});
    styles = get("styles", {});
    for (const st of Object.values(styles)) if (st.style && !st.trips && (st.holdMin || 0) < 1440) st.style = "";
    try { groupsRaw = await (await fetch("/coin-groups.json")).json(); } catch {}
    if (LITE) return;
    // signed in: get the account's wallets before anything starts (a slow connection waits 8 s at most, then they arrive when ready)
    if (window.PD_ACCOUNT) await Promise.race([window.PD_ACCOUNT.start(accountApi).catch(() => {}), sleep(8000)]);
    mxLoad();
    poller();
    loadLeaderboard();
    styleWorker();
    acctWorker();
    allMarkets().catch(() => {});
    mxSampler(); mxTrades(); whaleWorker();
    for (const a of Object.keys(wallets)) {
      const st = styles[a];
      if (!st || !st.heat || now() - (st.at || 0) > HEAT_TTL) queueStyle(a);
    }
  })();

  // ---------- answer the page's /api/... requests here ----------
  const realFetch = window.fetch.bind(window);
  const json = (body, code = 200) => new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
  window.fetch = function (input, init) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return realFetch(input, init);
    const method = ((init && init.method) || (typeof input !== "string" && input.method) || "GET").toUpperCase();
    let body = {};
    if (method === "POST") try { body = JSON.parse((init && init.body) || "{}"); } catch {}
    // turning alerts on asks the browser for notification permission (it has to happen right on the click)
    if (method === "POST" && url.pathname === "/api/settings" && body.toast && typeof Notification !== "undefined" && Notification.permission === "default")
      try { Notification.requestPermission(); } catch {}
    return ready.then(async () => {
      try {
        const out = method === "POST" ? await handlePost(url.pathname, body) : await handleGet(url.pathname, Object.fromEntries(url.searchParams));
        return out instanceof Response ? out : json(out);
      } catch (e) {
        return json({ error: String(e.message || e).slice(0, 200) }, e.code || 502);
      }
    });
  };

  // uploaded alert sounds live in this browser
  window.PD_SOUND = name => sounds && sounds[name] ? sounds[name] : "";

  // a one-line note about what the web version can't do, until it's closed
  if (!LITE) addEventListener("DOMContentLoaded", () => {
    if (localStorage.getItem("pd.webNote") === "closed") return;
    const n = document.createElement("div");
    n.id = "webNote";
    n.style.cssText = "position:fixed;left:12px;bottom:calc(var(--ftr,0px) + 12px);z-index:9999;max-width:min(420px,calc(100vw - 24px));padding:10px 34px 10px 12px;border-radius:10px;" +
      "background:var(--soft,#111);color:var(--ink,#ddd);border:1px solid var(--line,#333);font:12px/1.45 system-ui,sans-serif;box-shadow:0 8px 24px #0008";
    n.innerHTML = "<b>Perp Desk web.</b> Alerts only come while this tab is open. " +
      "For alerts around the clock, use the desktop app." +
      '<button title="Close" style="position:absolute;right:8px;top:6px;border:0;background:none;color:inherit;font-size:16px;cursor:pointer">×</button>';
    n.querySelector("button").onclick = () => { localStorage.setItem("pd.webNote", "closed"); n.remove(); };
    document.body.appendChild(n);
  });
})();
