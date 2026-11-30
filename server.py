"""Perp Desk: a local Hyperliquid wallet tracker with a browser UI.

Run:  python -X utf8 server.py        then open http://localhost:8787
Nothing to install. Uses only Hyperliquid's public API.

- Shares its wallet list and settings with Perp Pings (../perp-pings/wallets.txt, config.json),
  so both always watch the same wallets. Run one or the other, not both, or you'll get double pings.
- Polls every wallet's positions, turns changes into events (opened / closed / added / cut / flipped),
  pops a Windows notification for each, and serves everything to the page.
"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
# wallets.txt and config.json live outside the app folder (shared with Perp Pings); PERP_DESK_CONFIG_DIR moves them
PINGS = Path(os.environ.get("PERP_DESK_CONFIG_DIR") or (HERE.parent / "perp-pings"))
WALLETS_FILE = PINGS / "wallets.txt"
CONFIG_FILE = PINGS / "config.json"
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)
EVENTS_FILE = DATA / "events.json"
MUTED_FILE = DATA / "muted.json"
LB_FILE = DATA / "leaderboard.json"
AVATARS = DATA / "avatars"     # profile pictures: <address>.png/.jpg/.gif/.webp
AVATARS.mkdir(exist_ok=True)
NAMESTYLE_FILE = DATA / "name-styles.json"   # per-wallet name color / rainbow effect
FAVORITES_FILE = DATA / "favorites.json"     # starred wallets
NAME_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}|var\(--(lime|pink|violet|long|short|warn|ink)\)")
COINS = DATA / "coins"         # cached coin logos from Hyperliquid
COINS.mkdir(exist_ok=True)
ADDR_RE = re.compile(r"0x[0-9a-f]{40}")
IMG_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}

API = "https://api.hyperliquid.xyz/info"
LB_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
PORT = int(os.environ.get("PERP_DESK_PORT", "8787"))

DEFAULTS = {"poll_seconds": 20, "min_position_usd": 5000, "min_change_pct": 25, "toast": True,
            "telegram_bot_token": "", "telegram_chat_id": "",
            "sound_long": "beep", "sound_short": "beep", "sound_volume": 0.6}

lock = threading.RLock()
wallets = {}        # addr -> label
snapshots = {}      # addr -> {value, positions{coin: {...}}, upnl, updated, lastActive, error}
events = []         # newest last
muted = set()
status = {"lastPoll": 0, "polling": False, "error": ""}
lb_cache = {"rows": None, "fetched": 0, "loading": False, "error": ""}
lb_last = []        # addresses from the latest Leaderboard search (for the Heatmap tab)
name_styles = {}    # addr -> {"color": "#ff4d4d" or "var(--lime)", "effect": "rainbow"}
favorites = set()   # starred wallet addresses


# ---------- files ----------

def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update(read_json(CONFIG_FILE, {}))
    return cfg


def save_config(cfg):
    PINGS.mkdir(exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def parse_wallet_lines(text):
    out = {}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        addr, _, label = line.partition(" ")
        addr = addr.strip().lower()
        if addr.startswith("0x") and len(addr) == 42:
            out[addr] = label.strip() or addr[:8]
    return out


def load_wallets():
    if WALLETS_FILE.exists():
        return parse_wallet_lines(WALLETS_FILE.read_text(encoding="utf-8-sig"))
    return {}


def save_wallets():
    PINGS.mkdir(exist_ok=True)
    lines = ["# Hyperliquid wallets to watch: address, a space, then the name you want in the ping.",
             "# Edited by Perp Desk and Perp Pings. One wallet per line."]
    lines += [f"{a} {l}" for a, l in wallets.items()]
    WALLETS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_events():
    EVENTS_FILE.write_text(json.dumps(events[-1000:]), encoding="utf-8")


# ---------- Hyperliquid ----------

def post(body, timeout=20, retries=3):
    data = json.dumps(body).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(API, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))


def read_account(addr):
    st = post({"type": "clearinghouseState", "user": addr})
    pos = {}
    for ap in st.get("assetPositions", []):
        p = ap["position"]
        size = float(p["szi"])
        if size == 0:
            continue
        pos[p["coin"]] = {
            "side": "LONG" if size > 0 else "SHORT",
            "size": abs(size),
            "value": abs(float(p["positionValue"])),
            "entry": float(p["entryPx"] or 0),
            "lev": (p.get("leverage") or {}).get("value"),
            "upnl": float(p.get("unrealizedPnl") or 0),
            "liq": float(p["liquidationPx"]) if p.get("liquidationPx") else None,
            "roe": float(p.get("returnOnEquity") or 0),
            "margin": float(p.get("marginUsed") or 0),
        }
    value = float((st.get("marginSummary") or {}).get("accountValue") or 0)
    # Spot balances count too (the leaderboard includes them). Stablecoins at face value,
    # other tokens at what was paid for them (good enough for a rough total).
    try:
        for b in post({"type": "spotClearinghouseState", "user": addr}).get("balances", []):
            total = float(b.get("total") or 0)
            value += total if b.get("coin", "").upper().startswith(("USD", "USDT")) else float(b.get("entryNtl") or 0)
    except Exception:
        pass
    return value, pos


def recent_fills(addr):
    try:
        return post({"type": "userFills", "user": addr})   # newest 2000 fills
    except Exception:
        return None


def position_opens(fills, positions):
    """When (and at what price) each open position was opened: the newest fill on that coin that started
    from flat, or from the other side. exact=False means it was opened before the oldest fill we can see."""
    out = {}
    for coin, p in positions.items():
        fs = sorted((f for f in fills if f.get("coin") == coin), key=lambda f: -f["time"])
        long_now = p["side"] == "LONG"
        hit = next((f for f in fs if float(f.get("startPosition") or 0) == 0
                    or (float(f.get("startPosition") or 0) > 0) != long_now), None)
        f = hit or (fs[-1] if fs else min(fills, key=lambda x: x["time"], default=None))
        out[coin] = {"side": p["side"], "t": f["time"] / 1000 if f else None,
                     "px": float(f["px"]) if f and fs else None, "exact": hit is not None}
    return out


def closed_pnl(addr, coin, since_ms):
    try:
        fills = [f for f in post({"type": "userFillsByTime", "user": addr, "startTime": since_ms}) if f.get("coin") == coin]
        return sum(float(f.get("closedPnl") or 0) for f in fills) if fills else None
    except Exception:
        return None


# ---------- alerts ----------

TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
function Esc($s) { [System.Security.SecurityElement]::Escape($s) }
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$(Esc $env:PP_TITLE)</text><text>$(Esc $env:PP_BODY)</text></binding></visual>$($env:PP_AUDIO)</toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def windows_toast(title, body, silent=False):
    """Windows notification. silent=True when an open Perp Desk window plays its own alert sound."""
    if os.name != "nt":
        return
    audio = "<audio silent='true'/>" if silent else "<audio src='ms-winsoundevent:Notification.Default'/>"
    env = dict(os.environ, PP_TITLE=title, PP_BODY=body, PP_AUDIO=audio)
    subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", TOAST_PS], env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


# ---------- alert sounds ----------
# Built-in sounds are made in the page (beep, pop, ping, pistol). "windows" = the normal Windows notification sound,
# "none" = silent, "file:<name>" = a sound file you uploaded (kept in data/sounds, never in git).
SOUNDS = DATA / "sounds"
SOUND_RE = re.compile(r"beep|pop|ping|pistol|windows|none|file:[A-Za-z0-9 _().-]{1,80}")
SOUND_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
last_local_poll = {"t": 0}   # when a Perp Desk page on this PC last asked for updates


def page_plays_sound(cfg, side):
    """True when an open Perp Desk window on this PC will play the alert sound itself (so the toast stays quiet)."""
    choice = cfg.get("sound_long" if side == "LONG" else "sound_short", "beep")
    return choice != "windows" and time.time() - last_local_poll["t"] < 15


def sound_list():
    SOUNDS.mkdir(exist_ok=True)
    return sorted(p.name for p in SOUNDS.iterdir() if p.suffix.lower() in SOUND_TYPES)


def telegram(cfg, text):
    if not (cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id")):
        return
    try:
        url = f"https://api.telegram.org/bot{cfg['telegram_bot_token']}/sendMessage"
        body = json.dumps({"chat_id": cfg["telegram_chat_id"], "text": text}).encode()
        urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=10)
    except Exception:
        pass


def money(x):
    s = "-" if x < 0 else ""
    x = abs(x)
    return f"{s}${x/1e6:.2f}M" if x >= 1e6 else f"{s}${x/1e3:.1f}K" if x >= 1e3 else f"{s}${x:.0f}"


def emit(cfg, ev):
    with lock:
        ev["id"] = (events[-1]["id"] + 1) if events else 1
        events.append(ev)
        save_events()
    title = f"{ev['label']}: {ev['kind']} {ev['side']} {ev['coin']}"
    if ev["kind"] == "CLOSED":
        body = f"was {money(ev['value'])}" + (f", realized {money(ev['pnl'])}" if ev.get("pnl") is not None else "")
    elif ev["kind"] in ("ADDED", "CUT"):
        body = f"{ev['changePct']:+.0f}% size, now {money(ev['value'])}"
    else:
        body = f"{money(ev['value'])} at {ev['entry']:,.4g}, {ev.get('lev')}x"
    print(time.strftime("%H:%M:%S"), title, "|", body, flush=True)
    if ev["addr"] not in muted:
        if cfg.get("toast"):
            windows_toast(title, body, silent=page_plays_sound(cfg, ev["side"]))
        telegram(cfg, f"{title}\n{body}")


def diff(cfg, addr, label, old, new):
    big = lambda p: p["value"] >= cfg["min_position_usd"]
    now = time.time()
    since = int((now - max(cfg["poll_seconds"] * 3, 120)) * 1000)
    base = {"addr": addr, "label": label, "t": now}
    for coin, p in new.items():
        o = old.get(coin)
        if o is None or o["side"] != p["side"]:
            if big(p):
                emit(cfg, dict(base, kind="FLIPPED" if o else "OPENED", coin=coin, side=p["side"], value=p["value"], margin=p.get("margin"),
                               entry=p["entry"], lev=p["lev"], liq=p["liq"]))
        else:
            ch = (p["size"] - o["size"]) / o["size"] * 100 if o["size"] else 0
            if abs(ch) >= cfg["min_change_pct"] and (big(p) or big(o)):
                emit(cfg, dict(base, kind="ADDED" if ch > 0 else "CUT", coin=coin, side=p["side"], value=p["value"], margin=p.get("margin"),
                               entry=p["entry"], lev=p["lev"], changePct=ch, upnl=p["upnl"]))
    for coin, o in old.items():
        if coin not in new and big(o):
            emit(cfg, dict(base, kind="CLOSED", coin=coin, side=o["side"], value=o["value"], margin=o.get("margin"), entry=o["entry"],
                           lev=o["lev"], pnl=closed_pnl(addr, coin, since), upnl=o["upnl"]))


def poll_once():
    cfg = load_config()
    with lock:
        todo = dict(wallets)
    for addr, label in todo.items():
        try:
            value, pos = read_account(addr)
        except Exception as e:
            with lock:
                snapshots.setdefault(addr, {})["error"] = str(e)[:120]
            continue
        with lock:
            prev = snapshots.get(addr)
        if prev and "positions" in prev:
            before = len(events)
            diff(cfg, addr, label, prev["positions"], pos)
            changed = len(events) > before
        else:
            changed = False
        with lock:
            snap = snapshots.setdefault(addr, {})
            opens = {c: o for c, o in snap.get("opens", {}).items() if c in pos and o["side"] == pos[c]["side"]}
            first = "lastActive" not in snap
        need = {c: p for c, p in pos.items() if c not in opens}
        fills = recent_fills(addr) if (first or need) else None
        if fills is not None and need:
            found = position_opens(fills, need)
            # positions older than the newest 2000 fills: look further back, 30 days at a time (up to ~120 days)
            older = list(fills)
            for _ in range(4):
                missing = {c: need[c] for c, o in found.items() if not o["exact"]}
                if not missing or not older:
                    break
                end = min(f["time"] for f in older) - 1
                try:
                    older = post({"type": "userFillsByTime", "user": addr, "startTime": end - 30 * 86400_000, "endTime": end})
                except Exception:
                    break
                if len(older) >= 2000:     # window too busy to read fully; keep the rough answer
                    break
                fills = fills + older
                found.update({c: o for c, o in position_opens(fills, missing).items() if o["t"]})
            opens.update(found)
        with lock:
            snap["opens"] = opens
            if first:
                snap["lastActive"] = max((f["time"] for f in fills or []), default=0) / 1000
            if changed:
                snap["lastActive"] = time.time()
            snap.update(value=value, positions=pos, upnl=sum(p["upnl"] for p in pos.values()),
                        updated=time.time(), error="")
        time.sleep(0.25)
    with lock:
        status["lastPoll"] = time.time()


def poller():
    while True:
        status["polling"] = True
        try:
            poll_once()
            status["error"] = ""
        except Exception as e:
            status["error"] = str(e)[:200]
        status["polling"] = False
        time.sleep(max(5, int(load_config()["poll_seconds"])))


# ---------- leaderboard ----------

def load_leaderboard(force=False):
    if lb_cache["loading"]:
        return
    if not force and lb_cache["rows"] is not None and time.time() - lb_cache["fetched"] < 3600:
        return
    lb_cache["loading"] = True
    try:
        if not force and LB_FILE.exists() and time.time() - LB_FILE.stat().st_mtime < 3600:
            raw = LB_FILE.read_bytes()
        else:
            with urllib.request.urlopen(LB_URL, timeout=180) as r:
                raw = r.read()
            LB_FILE.write_bytes(raw)
        rows = []
        for r in json.loads(raw)["leaderboardRows"]:
            perf = {n: {k: float(v) for k, v in p.items()} for n, p in r["windowPerformances"]}
            rows.append({"address": r["ethAddress"].lower(), "name": r.get("displayName") or "",
                         "value": float(r["accountValue"]), "perf": perf})
        lb_cache.update(rows=rows, fetched=time.time(), error="")
    except Exception as e:
        lb_cache["error"] = str(e)[:200]
    finally:
        lb_cache["loading"] = False


def leaderboard_query(q):
    if lb_cache["rows"] is None:
        threading.Thread(target=load_leaderboard, daemon=True).start()
        return {"loading": True, "rows": [], "error": lb_cache["error"]}
    win = q.get("window", "month")
    f = lambda k, d: float(q.get(k) or d)
    min_v, max_v = f("minValue", 0), f("maxValue", 1e15)
    min_s, max_s = f("minStart", -1e15), f("maxStart", 1e15)
    min_p = f("minPnl", -1e15)
    active = q.get("active", "1") == "1"
    out = []
    for r in lb_cache["rows"]:
        v = r["value"]
        if not (min_v <= v <= max_v):
            continue
        p = r["perf"].get(win, {})
        allp = r["perf"]["allTime"]["pnl"]
        start = v - allp
        if not (min_s <= start <= max_s) or p.get("pnl", 0) < min_p:
            continue
        if active and r["perf"]["month"]["vlm"] <= 0:
            continue
        out.append({"address": r["address"], "name": r["name"], "value": v, "pnl": p.get("pnl", 0),
                    "roi": p.get("roi", 0), "volume": p.get("vlm", 0), "allPnl": allp, "estStart": start,
                    "growth": (v / start) if start > 0 else None,
                    "tracked": r["address"] in wallets})
    key = q.get("sort", "pnl")
    out.sort(key=lambda x: -(x.get(key) or 0))
    out = out[:int(q.get("limit", 200))]
    # trading style, worked out in the background from each trader's real trades
    pending = 0
    lb_last[:] = [x["address"] for x in out]
    for x in out:
        st = styles.get(x["address"])
        x["style"] = {k: v for k, v in st.items() if k not in ("heat", "coins")} if st else None
        x["coins"] = (st or {}).get("coins")      # share of their volume per coin
        if st and "heat" in st:   # orders per hour of the day (UTC), for the little heatmap in the row
            x["hours"] = [sum(st["heat"]["n"][d * 24 + h] for d in range(7)) for h in range(24)]
        if not st or "heat" not in st or "coins" not in st or time.time() - st.get("at", 0) > STYLE_TTL:
            pending += 1
            queue_style(x["address"])
    want = q.get("style", "")
    coin = q.get("coin", "")
    min_share = float(q.get("minShare") or 0.2)   # "trades it most": at least 20% of their volume by default
    matches = [x for x in out if (not want or (x["style"] or {}).get("style") == want)
               and (not coin or (x["coins"] or {}).get(coin, 0) >= min_share)]
    if coin:
        matches.sort(key=lambda x: -(x["coins"] or {}).get(coin, 0))
    return {"loading": False, "count": len(matches), "shown": len(out), "pending": pending, "rows": matches,
            "fetched": lb_cache["fetched"], "error": lb_cache["error"]}


# ---------- trading style (scalper / day / swing / position) ----------

STYLES_FILE = DATA / "styles.json"
STYLE_TTL = 3 * 24 * 3600     # trading styles change slowly; re-check every 3 days
styles = {}            # addr -> {style, holdMin, trips, perDay, at}
style_q, style_queued = [], set()
style_cv = threading.Condition()


def classify_fills(fills):
    """Median hold time of completed round trips (flat -> position -> flat/flip) in these fills."""
    fills = sorted(fills, key=lambda f: f["time"])
    opened, holds = {}, []
    for f in fills:
        coin = f.get("coin")
        start = float(f.get("startPosition") or 0)
        end = start + float(f["sz"]) * (1 if f.get("side") == "B" else -1)
        if abs(end) < 1e-12:
            end = 0.0
        if start == 0 and end != 0:
            opened[coin] = f["time"]
        elif start != 0 and (end == 0 or (end > 0) != (start > 0)):
            if coin in opened:
                holds.append((f["time"] - opened.pop(coin)) / 60000)
            if end != 0:
                opened[coin] = f["time"]
    span_days = max((fills[-1]["time"] - fills[0]["time"]) / 86400000, 1 / 24) if fills else 0
    if holds:
        hold = sorted(holds)[len(holds) // 2]
    elif opened and fills:   # nothing closed in this window: they've been holding at least this long
        hold = (time.time() * 1000 - min(opened.values())) / 60000
    else:
        return None
    style = "scalper" if hold < 60 else "day" if hold < 1440 else "swing" if hold < 14 * 1440 else "position"
    if not holds and hold < 1440:   # only a still-open position a few hours old: too early to tell
        style = ""
    return {"style": style, "holdMin": round(hold, 1), "trips": len(holds),
            "perDay": round(len(holds) / span_days, 1) if span_days else 0, "at": time.time()}


def trade_hours(fills):
    """When they trade: orders (not individual fills) per hour of the week, in UTC (Mon 00:00 = 0 ... Sun 23:00 = 167)."""
    first = {}
    for f in fills:
        k = f.get("oid") or f.get("hash") or f["time"]
        if k not in first or f["time"] < first[k][0]:
            first[k] = (f["time"], 0.0)
        first[k] = (first[k][0], first[k][1] + abs(float(f["sz"]) * float(f["px"])))
    n, usd = [0] * 168, [0.0] * 168
    for t, v in first.values():
        g = time.gmtime(t / 1000)
        i = g.tm_wday * 24 + g.tm_hour
        n[i] += 1
        usd[i] += v
    times = [f["time"] for f in fills]
    return {"n": n, "usd": [round(x) for x in usd], "orders": len(first),
            "from": min(times) / 1000 if times else None, "to": max(times) / 1000 if times else None}


def coin_mix(fills):
    """Share of their trading volume per coin (top 6), e.g. {"BTC": 0.64, "ETH": 0.2}."""
    vol = {}
    for f in fills:
        if f["coin"].startswith("@") or "/" in f["coin"]:      # spot trades (e.g. @107, PURR/USDC): perps only here
            continue
        vol[f["coin"]] = vol.get(f["coin"], 0) + abs(float(f["sz"]) * float(f["px"]))
    total = sum(vol.values()) or 1
    return {c: round(v / total, 3) for c, v in sorted(vol.items(), key=lambda kv: -kv[1])[:6]}


HEAT_TTL = 6 * 3600   # tracked wallets' trading hours are refreshed every 6 hours


def queue_style(addr, front=False):
    with style_cv:
        if addr not in style_queued:
            style_queued.add(addr)
            style_q.insert(0, addr) if front else style_q.append(addr)
            style_cv.notify()


def style_worker():
    while True:
        with style_cv:
            while not style_q:
                style_cv.wait()
            addr = style_q.pop(0)
        try:
            fills = post({"type": "userFills", "user": addr})
            res = classify_fills(fills) or {"style": "", "holdMin": None, "trips": 0, "perDay": 0, "at": time.time()}
            res["heat"] = trade_hours(fills)
            res["coins"] = coin_mix(fills)
            styles[addr] = res
            STYLES_FILE.write_text(json.dumps(styles), encoding="utf-8")
        except Exception:
            pass
        finally:
            with style_cv:
                style_queued.discard(addr)
        # a full trade history costs ~120 of Hyperliquid's 1200-per-minute budget; pacing at ~10 s leaves room
        # for the live wallet checks and prices (going faster gets everything throttled)
        time.sleep(9)


# ---------- Tailscale ----------

_ts_url = {"value": None, "at": 0}


def tailnet_url():
    """https://<this-pc>.<tailnet>.ts.net:<port>, the address `tailscale serve` publishes, or ''."""
    if _ts_url["value"] is not None and time.time() - _ts_url["at"] < 600:
        return _ts_url["value"]
    url = ""
    for exe in ("tailscale", r"C:\Program Files\Tailscale\tailscale.exe"):
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            name = (json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
            if name:
                url = f"https://{name}:{PORT}"
                break
        except Exception:
            continue
    _ts_url.update(value=url, at=time.time())
    return url


# ---------- pictures ----------

def avatar_file(addr):
    if not ADDR_RE.fullmatch(addr or ""):
        return None
    for p in AVATARS.glob(addr + ".*"):
        if p.suffix[1:] in IMG_TYPES:
            return p
    return None


def avatar_url(addr):
    p = avatar_file(addr)
    return f"/avatar/{addr}?v={int(p.stat().st_mtime)}" if p else None


def coin_icon(name):
    """Hyperliquid's own coin logo (SVG), cached in data/coins. None if Hyperliquid has none."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", name)
    hit, miss = COINS / (safe + ".svg"), COINS / (safe + ".none")
    if hit.exists():
        return hit.read_bytes()
    if miss.exists() and time.time() - miss.stat().st_mtime < 86400:
        return None
    tries = [name]
    if re.match(r"k[A-Z]", name):        # kPEPE, kSHIB ... (1000x contracts)
        tries.append(name[1:])
    if ":" in name:                      # builder-deployed markets like xyz:TSLA
        tries.append(name.split(":", 1)[1])
    for t in tries:
        try:
            req = urllib.request.Request("https://app.hyperliquid.xyz/coins/" + urllib.parse.quote(t) + ".svg",
                                         headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                if "svg" in (r.headers.get("Content-Type") or ""):
                    data = r.read()
                    hit.write_bytes(data)
                    return data
        except Exception:
            pass
    miss.write_text("")
    return None


# ---------- anime picture catalog (from the user's Pinterest board) ----------

CATALOG_FILE = DATA / "avatar-catalog.json"


def avatar_catalog(refresh=False):
    """Pictures to choose from. Pinterest's public board feed gives the newest 50 pins; each refresh adds new ones.
    The board is "pinterest_board" in config.json, written as "username/board-name"."""
    board = (load_config().get("pinterest_board") or "").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", board):
        raise ValueError('add "pinterest_board": "username/board-name" to config.json')
    cat = read_json(CATALOG_FILE, {"board": board, "items": []})
    if cat.get("board") != board:          # a different board: start a fresh catalog
        cat = {"board": board, "items": []}
    if refresh or not cat["items"]:
        url = f"https://widgets.pinterest.com/v3/pidgets/boards/{board}/pins/"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            pins = json.load(r)["data"]["pins"]
        known = {i["id"] for i in cat["items"]}
        new = []
        for p in pins:
            im = p.get("images") or {}
            thumb, full = (im.get("236x") or im.get("237x") or {}).get("url"), (im.get("564x") or {}).get("url")
            if p.get("id") and thumb and full and p["id"] not in known:
                new.append({"id": str(p["id"]), "thumb": thumb, "full": full})
        cat["items"] = new + cat["items"]
        cat["fetched"] = time.time()
        CATALOG_FILE.write_text(json.dumps(cat), encoding="utf-8")
    return cat


def save_avatar_from_catalog(addr, pin_id):
    item = next((i for i in avatar_catalog()["items"] if i["id"] == pin_id), None)
    if not item or not item["full"].startswith("https://i.pinimg.com/"):
        raise ValueError("That picture isn't in the catalog.")
    req = urllib.request.Request(item["full"], headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        ctype, raw = (r.headers.get("Content-Type") or "").split(";")[0], r.read(3_000_001)
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(ctype)
    if not ext or len(raw) > 3_000_000:
        raise ValueError("Couldn't use that picture.")
    for old in AVATARS.glob(addr + ".*"):
        old.unlink()
    (AVATARS / f"{addr}.{ext}").write_bytes(raw)


# ---------- trading-site logos for the Tail buttons (fetched once, cached in data/logos) ----------

SITE_LOGOS = {"jupiter": "https://jup.ag/favicon-96x96.png", "axiom": "https://axiom.trade/favicon.ico",
              "ourbit": "https://www.ourbit.com/sites/favicon.ico"}
LOGOS = DATA / "logos"


def site_logo(name):
    url = SITE_LOGOS.get(name)
    if not url:
        return None, None
    LOGOS.mkdir(exist_ok=True)
    f = LOGOS / name
    if not f.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            ctype = (r.headers.get("Content-Type") or "").split(";")[0]
            if not ctype.startswith("image/"):
                return None, None
            f.write_bytes(r.read(500_000))
            (LOGOS / (name + ".type")).write_text(ctype)
    t = LOGOS / (name + ".type")
    return f.read_bytes(), (t.read_text() if t.exists() else "image/png")


# ---------- every Hyperliquid market, for the Monitor tab ----------

GROUPS_FILE = HERE / "assets" / "coin-groups.json"
BUILDER_GROUP = "Stocks, indices & commodities"
_markets = {"at": 0, "rows": [], "dexs": [], "dexs_at": 0}


def coin_groups():
    """{coin: group} from assets/coin-groups.json, plus the group order."""
    raw = read_json(GROUPS_FILE, {})
    order = [g for g in raw if not g.startswith("_")]
    return {c: g for g in order for c in raw[g]}, order


def all_markets():
    """Every listed perp (main + builder markets) with price, 24h change, volume, funding and open interest.
    Refreshed at most every 20 seconds."""
    if time.time() - _markets["at"] < 20 and _markets["rows"]:
        return _markets["rows"]
    with _markets_lock:                                     # one build at a time; others wait and reuse it
        if time.time() - _markets["at"] < 20 and _markets["rows"]:
            return _markets["rows"]
        return _build_markets()


_markets_lock = threading.Lock()


def _build_markets():
    if time.time() - _markets["dexs_at"] > 3600 or not _markets["dexs"]:   # builder markets (xyz, para, io, ...)
        try:
            _markets.update(dexs=[d["name"] for d in post({"type": "perpDexs"}) if d], dexs_at=time.time())
        except Exception:
            pass
    groups, _ = coin_groups()
    by_dex = _markets.setdefault("by_dex", {})     # dex -> (fetched_at, rows); a failed call keeps the last good rows
    for dex in [""] + _markets["dexs"]:
        age = time.time() - by_dex.get(dex, (0, []))[0]
        if age < (20 if dex == "" else 60):        # main perps every 20 s, builder markets every minute
            continue
        try:
            meta, ctxs = post({"type": "metaAndAssetCtxs", "dex": dex} if dex else {"type": "metaAndAssetCtxs"}, retries=1)
        except Exception:
            continue
        rows = []
        for u, c in zip(meta.get("universe", []), ctxs):
            if u.get("isDelisted"):
                continue
            px = float(c.get("markPx") or 0)
            prev = float(c.get("prevDayPx") or 0)
            rows.append({"coin": u["name"], "dex": dex, "px": px, "chg": (px / prev - 1) * 100 if prev else None,
                         "vol": float(c.get("dayNtlVlm") or 0), "funding": float(c.get("funding") or 0),
                         "oi": float(c.get("openInterest") or 0) * px, "maxLev": u.get("maxLeverage"),
                         "group": BUILDER_GROUP if dex else groups.get(u["name"], "Other")})
        by_dex[dex] = (time.time(), rows)
    rows = [r for d in [""] + _markets["dexs"] for r in by_dex.get(d, (0, []))[1]]
    if rows:
        _markets.update(at=time.time(), rows=rows)
    return _markets["rows"]


# ---------- prices for the Tail calculator ----------

_mids = {"at": 0, "data": {}}
_meta = {"at": 0, "maxLev": {}}


def all_mids():
    """Every coin's current mid price (refreshed at most every 3 seconds)."""
    if time.time() - _mids["at"] > 3:
        _mids.update(at=time.time(), data=post({"type": "allMids"}))
    return _mids["data"]


def coin_price(coin):
    """Current mid price and the coin's max leverage on Hyperliquid (for the liquidation estimate)."""
    if time.time() - _mids["at"] > 3:
        _mids.update(at=time.time(), data=post({"type": "allMids"}))
    if time.time() - _meta["at"] > 3600:
        uni = post({"type": "meta"}).get("universe", [])
        _meta.update(at=time.time(), maxLev={u["name"]: u.get("maxLeverage") for u in uni})
    mid = _mids["data"].get(coin)
    return {"coin": coin, "mid": float(mid) if mid else None, "maxLev": _meta["maxLev"].get(coin)}


# ---------- profile card (hover a wallet's picture) ----------

_profiles = {}   # addr -> (fetched_at, payload)


def profile(addr):
    """PnL today (last 24h), the 30-day PnL curve and account value, from Hyperliquid's portfolio data. Cached 60s."""
    hit = _profiles.get(addr)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    data = dict(post({"type": "portfolio", "user": addr}))
    day, month = data.get("day") or {}, data.get("month") or {}
    pts = lambda h: [[p[0] / 1000, float(p[1])] for p in h]
    pnl_day, pnl_month = pts(day.get("pnlHistory", [])), pts(month.get("pnlHistory", []))
    av = pts(day.get("accountValueHistory", []))
    out = {"address": addr, "pnlDay": pnl_day[-1][1] if pnl_day else None,
           "pnlMonth": pnl_month[-1][1] if pnl_month else None, "monthCurve": pnl_month,
           # finer PnL history for the last 7 days (readings every ~2.6 h), for the PnL calendar
           "weekCurve": pts((data.get("week") or {}).get("pnlHistory", [])),
           "accountValue": av[-1][1] if av else None, "volMonth": float(month.get("vlm") or 0)}
    # traders you don't track (e.g. from the Leaderboard): read their positions now
    if addr not in wallets:
        try:
            value, pos = read_account(addr)
        except Exception:
            value, pos = None, {}
        lb = next((r for r in lb_cache["rows"] or [] if r["address"] == addr), None)
        out.update(name=(lb or {}).get("name") or "", value=value, positions=pos,
                   long=sum(p["value"] for p in pos.values() if p["side"] == "LONG"),
                   short=sum(p["value"] for p in pos.values() if p["side"] == "SHORT"),
                   style=styles.get(addr))
    _profiles[addr] = (time.time(), out)
    return out


# ---------- HTTP ----------

def positions_with_opens(s):
    opens = s.get("opens", {})
    return {c: dict(p, opened=(opens.get(c) or {}).get("t"), openExact=(opens.get(c) or {}).get("exact", False))
            for c, p in s.get("positions", {}).items()}


def state_payload():
    with lock:
        ws = []
        for a, label in wallets.items():
            s = snapshots.get(a, {})
            pos = positions_with_opens(s)
            ws.append({"address": a, "label": label, "value": s.get("value"), "upnl": s.get("upnl"),
                       "positions": pos, "long": sum(p["value"] for p in pos.values() if p["side"] == "LONG"),
                       "short": sum(p["value"] for p in pos.values() if p["side"] == "SHORT"),
                       "lastActive": s.get("lastActive"), "updated": s.get("updated"), "error": s.get("error", ""),
                       "muted": a in muted, "avatar": avatar_url(a),
                       "fav": a in favorites, "nameColor": name_styles.get(a, {}).get("color"), "nameEffect": name_styles.get(a, {}).get("effect"),
                       "style": {k: v for k, v in styles[a].items() if k != "heat"} if a in styles else None})
        cfg = load_config()
        return {"wallets": ws, "events": events[-300:], "status": dict(status),
                "settings": {k: cfg[k] for k in ("poll_seconds", "min_position_usd", "min_change_pct", "toast",
                                                 "sound_long", "sound_short", "sound_volume")},
                "telegram": bool(cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id")), "now": time.time()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", cache=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache or "no-store")
        if ctype.startswith("image/"):
            self.send_header("Content-Security-Policy", "script-src 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 8_000_000:
            raise ValueError("request too big")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        if url.path in ("/", "/index.html"):
            return self.send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/themes.js":
            # tahj-desktop's own theme list, so themes added there show up here too; a copy ships with Perp Desk
            live = HERE.parent.parent / "tahj-desktop" / "public" / "themes.js"
            src = live if live.exists() else HERE / "assets" / "themes.js"
            return self.send(200, src.read_bytes(), "application/javascript; charset=utf-8")
        if url.path == "/favicon.ico":
            return self.send(200, (HERE / "assets" / "perp-desk.ico").read_bytes(), "image/x-icon")
        if url.path == "/icon.png":
            return self.send(200, (HERE / "assets" / "perp-desk-icon-preview.png").read_bytes(), "image/png")
        if url.path.startswith("/avatar/"):
            p = avatar_file(url.path[len("/avatar/"):].lower())
            if not p:
                return self.send(404, {"error": "no picture"})
            return self.send(200, p.read_bytes(), IMG_TYPES[p.suffix[1:]], cache="max-age=31536000")
        if url.path.startswith("/coin/") and url.path.endswith(".svg"):
            name = urllib.parse.unquote(url.path[len("/coin/"):-4])
            data = coin_icon(name) if re.fullmatch(r"[A-Za-z0-9:_-]{1,40}", name) else None
            if data is None:
                return self.send(404, {"error": "no logo"}, cache="max-age=3600")
            return self.send(200, data, "image/svg+xml", cache="max-age=604800")
        if url.path == "/api/state":
            if not (self.headers.get("Tailscale-User-Login") or self.headers.get("X-Forwarded-For")):
                last_local_poll["t"] = time.time()
            return self.send(200, state_payload())
        if url.path == "/api/sounds":
            return self.send(200, {"files": sound_list()})
        if url.path.startswith("/sounds/"):
            name = urllib.parse.unquote(url.path[len("/sounds/"):])
            if name not in sound_list():
                return self.send(404, {"error": "no such sound"})
            p = SOUNDS / name
            return self.send(200, p.read_bytes(), SOUND_TYPES[p.suffix.lower()], cache="max-age=86400")
        if url.path == "/api/wallet":
            addr = q.get("address", "").lower()
            try:
                fills = post({"type": "userFills", "user": addr})[:60]
            except Exception as e:
                fills, err = [], str(e)
            with lock:
                s = snapshots.get(addr, {})
            return self.send(200, {"address": addr, "label": wallets.get(addr, ""), "value": s.get("value"),
                                   "positions": positions_with_opens(s), "fills": fills})
        if url.path.startswith("/sitelogo/"):
            try:
                data, ctype = site_logo(url.path[len("/sitelogo/"):])
            except Exception:
                data, ctype = None, None
            if not data:
                return self.send(404, {"error": "no logo"}, cache="max-age=600")
            return self.send(200, data, ctype if ctype.startswith("image/") and "svg" not in ctype else "image/png", cache="max-age=604800")
        if url.path == "/api/markets":
            try:
                _, order = coin_groups()
                return self.send(200, {"markets": all_markets(), "groups": order + [g for g in (BUILDER_GROUP, "Other") if g not in order]})
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
        if url.path == "/api/mids":
            try:
                return self.send(200, all_mids())
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
        if url.path == "/api/price":
            try:
                return self.send(200, coin_price(q.get("coin", "")))
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
        if url.path == "/api/activity":
            want = q.get("address", "all").lower()
            addrs = list(wallets) if want == "all" else list(lb_last) if want == "lb" else [want] if ADDR_RE.fullmatch(want) else []
            out, pending = {}, 0
            for a in addrs:
                st = styles.get(a)
                if not st or "heat" not in st or time.time() - st.get("at", 0) > (HEAT_TTL if a in wallets else STYLE_TTL):
                    pending += 1
                    queue_style(a, front=True)
                if st and "heat" in st:
                    out[a] = st["heat"]
            return self.send(200, {"wallets": out, "pending": pending, "total": len(addrs), "addrs": addrs})
        if url.path == "/api/profile":
            addr = q.get("address", "").lower()
            if not ADDR_RE.fullmatch(addr):
                return self.send(400, {"error": "bad address"})
            try:
                return self.send(200, profile(addr))
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
        if url.path in ("/chart", "/chart.html"):
            return self.send(200, (HERE / "chart.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/candles":
            iv = q.get("interval", "15m")
            if iv not in ("1m", "5m", "15m", "1h", "4h", "1d"):
                return self.send(400, {"error": "bad interval"})
            try:
                rows = post({"type": "candleSnapshot", "req": {"coin": q.get("coin", ""), "interval": iv,
                                                              "startTime": int(float(q["start"])), "endTime": int(float(q["end"]))}})
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
            return self.send(200, rows)
        if url.path == "/api/trade-fills":
            try:
                fills = post({"type": "userFillsByTime", "user": q.get("address", "").lower(),
                              "startTime": int(float(q["start"]))})
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
            return self.send(200, [f for f in fills if f.get("coin") == q.get("coin")])
        if url.path == "/api/avatar-catalog":
            try:
                return self.send(200, avatar_catalog(refresh=q.get("refresh") == "1"))
            except Exception as e:
                return self.send(502, {"error": "Couldn't load the picture catalog: " + str(e)[:150]})
        if url.path == "/api/leaderboard":
            return self.send(200, leaderboard_query(q))
        if url.path == "/api/info":
            return self.send(200, {"localUrl": f"http://localhost:{PORT}", "remoteUrl": tailnet_url()})
        if url.path == "/api/export":
            return self.send(200, "\n".join(f"{a} {l}" for a, l in wallets.items()).encode(), "text/plain; charset=utf-8")
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        b = self.body()
        if path == "/api/wallets/avatar-from-catalog":     # downloads, so not under the lock
            addr = (b.get("address") or "").lower()
            if addr not in wallets or not ADDR_RE.fullmatch(addr):
                return self.send(404, {"error": "Unknown wallet."})
            try:
                save_avatar_from_catalog(addr, str(b.get("id") or ""))
            except Exception as e:
                return self.send(400, {"error": str(e)[:200]})
            return self.send(200, {"ok": True})
        with lock:
            if path == "/api/wallets/add":
                addr = (b.get("address") or "").strip().lower()
                if not (addr.startswith("0x") and len(addr) == 42):
                    return self.send(400, {"error": "That doesn't look like a Hyperliquid address (0x + 40 characters)."})
                wallets[addr] = (b.get("label") or "").strip() or addr[:8]
                save_wallets()
                return self.send(200, {"ok": True})
            if path == "/api/wallets/remove":
                addr = (b.get("address") or "").lower()
                wallets.pop(addr, None)
                snapshots.pop(addr, None)
                muted.discard(addr)
                save_wallets()
                MUTED_FILE.write_text(json.dumps(sorted(muted)))
                return self.send(200, {"ok": True})
            if path == "/api/wallets/rename":
                addr = (b.get("address") or "").lower()
                if addr in wallets:
                    wallets[addr] = (b.get("label") or "").strip() or wallets[addr]
                    save_wallets()
                return self.send(200, {"ok": True})
            if path == "/api/wallets/avatar":
                addr = (b.get("address") or "").lower()
                if addr not in wallets or not ADDR_RE.fullmatch(addr):
                    return self.send(404, {"error": "Unknown wallet."})
                img, raw, ext = b.get("image"), None, None
                if img:
                    m = re.match(r"data:image/(png|jpeg|jpg|gif|webp);base64,(.+)$", img, re.S)
                    if not m:
                        return self.send(400, {"error": "Use a PNG, JPG, GIF or WebP picture."})
                    raw = base64.b64decode(m.group(2))
                    if len(raw) > 3_000_000:
                        return self.send(400, {"error": "That picture is too big (3 MB max)."})
                    ext = "jpg" if m.group(1) == "jpeg" else m.group(1)
                for old in AVATARS.glob(addr + ".*"):
                    old.unlink()
                if raw:
                    (AVATARS / f"{addr}.{ext}").write_bytes(raw)
                return self.send(200, {"ok": True})
            if path == "/api/wallets/fav":
                addr = (b.get("address") or "").lower()
                if addr not in wallets:
                    return self.send(404, {"error": "Unknown wallet."})
                (favorites.add if b.get("fav") else favorites.discard)(addr)
                FAVORITES_FILE.write_text(json.dumps(sorted(favorites)), encoding="utf-8")
                return self.send(200, {"ok": True})
            if path == "/api/wallets/namestyle":
                addr = (b.get("address") or "").lower()
                if addr not in wallets:
                    return self.send(404, {"error": "Unknown wallet."})
                color = (b.get("color") or "").strip()
                effect = b.get("effect") if b.get("effect") in ("rainbow",) else None
                if color and not NAME_COLOR_RE.fullmatch(color):
                    return self.send(400, {"error": "Pick a color from the list or a #rrggbb color."})
                style = {k: v for k, v in (("color", color or None), ("effect", effect)) if v}
                if style:
                    name_styles[addr] = style
                else:
                    name_styles.pop(addr, None)
                NAMESTYLE_FILE.write_text(json.dumps(name_styles), encoding="utf-8")
                return self.send(200, {"ok": True})
            if path == "/api/wallets/mute":
                addr = (b.get("address") or "").lower()
                (muted.add if b.get("muted") else muted.discard)(addr)
                MUTED_FILE.write_text(json.dumps(sorted(muted)))
                return self.send(200, {"ok": True})
            if path == "/api/import":
                added = parse_wallet_lines(b.get("text") or "")
                wallets.update(added)
                save_wallets()
                return self.send(200, {"ok": True, "added": len(added)})
            if path == "/api/settings":
                cfg = load_config()
                for k in ("poll_seconds", "min_position_usd", "min_change_pct"):
                    if k in b:
                        cfg[k] = max(1, float(b[k])) if k != "poll_seconds" else max(5, int(b[k]))
                if "toast" in b:
                    cfg["toast"] = bool(b["toast"])
                for k in ("sound_long", "sound_short"):
                    if k in b and SOUND_RE.fullmatch(str(b[k])):
                        cfg[k] = str(b[k])
                if "sound_volume" in b:
                    cfg["sound_volume"] = min(1.0, max(0.0, float(b["sound_volume"])))
                save_config(cfg)
                return self.send(200, {"ok": True})
            if path == "/api/shutdown":
                # only from this PC (requests through Tailscale carry these headers)
                if self.headers.get("Tailscale-User-Login") or self.headers.get("X-Forwarded-For"):
                    return self.send(403, {"error": "Stop Perp Desk from the PC it runs on."})
                threading.Timer(0.3, lambda: os._exit(0)).start()
                return self.send(200, {"ok": True})
            if path == "/api/test-toast":
                windows_toast("Perp Desk: test", "If you can see this, notifications work.", silent=bool(b.get("silent")))
                return self.send(200, {"ok": True})
            if path == "/api/sounds/upload":
                m = re.match(r"data:audio/[a-z0-9.+-]+;base64,(.+)$", b.get("data") or "", re.S)
                stem = re.sub(r"[^A-Za-z0-9 _().-]", "", Path(b.get("name") or "").stem).strip()[:60] or "sound"
                ext = Path(b.get("name") or "").suffix.lower()
                if not m or ext not in SOUND_TYPES:
                    return self.send(400, {"error": "Use an MP3, WAV, OGG or M4A file."})
                raw = base64.b64decode(m.group(1))
                if len(raw) > 3_000_000:
                    return self.send(400, {"error": "That sound is too big (3 MB max)."})
                SOUNDS.mkdir(exist_ok=True)
                (SOUNDS / (stem + ext)).write_bytes(raw)
                return self.send(200, {"ok": True, "name": stem + ext, "files": sound_list()})
            if path == "/api/sounds/delete":
                name = b.get("name") or ""
                if name in sound_list():
                    (SOUNDS / name).unlink()
                cfg = load_config()                 # anything that used it goes back to the beep
                for k in ("sound_long", "sound_short"):
                    if cfg.get(k) == "file:" + name:
                        cfg[k] = "beep"
                save_config(cfg)
                return self.send(200, {"ok": True, "files": sound_list()})
            if path == "/api/leaderboard/refresh":
                threading.Thread(target=load_leaderboard, kwargs={"force": True}, daemon=True).start()
                return self.send(200, {"ok": True})
        return self.send(404, {"error": "not found"})


def main():
    global events, muted
    wallets.update(load_wallets())
    events = read_json(EVENTS_FILE, [])
    muted = set(read_json(MUTED_FILE, []))
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=load_leaderboard, daemon=True).start()
    name_styles.update(read_json(NAMESTYLE_FILE, {}))
    favorites.update(read_json(FAVORITES_FILE, []))
    styles.update(read_json(STYLES_FILE, {}))
    for st in styles.values():      # same "too early to tell" rule for results saved before it existed
        if st.get("style") and not st.get("trips") and (st.get("holdMin") or 0) < 1440:
            st["style"] = ""
    threading.Thread(target=style_worker, daemon=True).start()
    threading.Thread(target=all_markets, daemon=True).start()      # warm the Monitor's coin list
    for a in list(wallets):          # tracked wallets first, so the Heatmap is ready soon after start
        st = styles.get(a)
        if not st or "heat" not in st or time.time() - st.get("at", 0) > HEAT_TTL:
            queue_style(a)
    srv =ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"Perp Desk running at {url}  ({len(wallets)} wallets). Close this window to stop.", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
