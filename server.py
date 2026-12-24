"""Perp Desk: a local Hyperliquid wallet tracker with a browser UI.

Run:  python -X utf8 server.py        then open http://localhost:8787
Nothing to install. Uses only Hyperliquid's public API.

- Shares its wallet list and settings with Perp Pings (../perp-pings/wallets.txt, config.json),
  so both always watch the same wallets. Run one or the other, not both, or you'll get double pings.
- Polls every wallet's positions, turns changes into events (opened / closed / added / cut / flipped),
  pops a Windows notification for each, and serves everything to the page.
"""
import base64
import calendar
import collections
import concurrent.futures
import csv
import decimal
import hashlib
import hmac
import io
import json
import os
import re
import select
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Installed with the setup program (it leaves installed.txt next to this file): everything you save goes to
# %LOCALAPPDATA%\PerpDesk, so updates and uninstalls never touch it. Run from a downloaded folder: saved next to it.
INSTALLED = (HERE / "installed.txt").exists()
USER_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PerpDesk"
# wallets.txt and config.json live outside the app folder (shared with Perp Pings); PERP_DESK_CONFIG_DIR moves them
PINGS = Path(os.environ.get("PERP_DESK_CONFIG_DIR") or (USER_DIR / "config" if INSTALLED else HERE.parent / "perp-pings"))
WALLETS_FILE = PINGS / "wallets.txt"
CONFIG_FILE = PINGS / "config.json"


def load_env_file(path):
    """KEY=value lines from a .env file into the environment (never overrides what's already set). Secrets like
    ELEVENLABS_API_KEY live there, so it's read here and never sent to the page."""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) and k not in os.environ:
            os.environ[k] = v


for _env in (HERE / ".env", PINGS / ".env"):      # the app folder, then the settings folder (installed copies)
    load_env_file(_env)
DATA = USER_DIR / "data" if INSTALLED else HERE / "data"
DATA.mkdir(parents=True, exist_ok=True)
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
            "sound_long": "beep", "sound_short": "beep", "sound_volume": 0.6,
            "trade_remote": False, "trade_remote_max_usd": 0,
            "voice_alerts": False, "voice_id": "JBFqnCBsd6RMkjVDRZzb", "trade_testnet": False}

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
    PINGS.mkdir(parents=True, exist_ok=True)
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
    PINGS.mkdir(parents=True, exist_ok=True)
    lines = ["# Hyperliquid wallets to watch: address, a space, then the name you want in the ping.",
             "# Edited by Perp Desk and Perp Pings. One wallet per line."]
    lines += [f"{a} {l}" for a, l in wallets.items()]
    WALLETS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_events():
    EVENTS_FILE.write_text(json.dumps(events[-1000:]), encoding="utf-8")


# ---------- Hyperliquid ----------

def post(body, timeout=20, retries=3, url=None):
    data = json.dumps(body).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url or API, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))


def read_positions(addr):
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
    return pos


_acct_value = {}            # addr -> (fetched_at, dollars)


def account_value(addr, max_age=600):
    """What the whole account is worth, as Hyperliquid itself adds it up (perps on every market, spot, staking, vaults).
    Adding up the parts here goes wrong: on unified and portfolio margin accounts the spot balance already includes the
    perps margin. This request costs 10x a position check, so it's reused for 10 minutes."""
    hit = _acct_value.get(addr)
    if not hit or time.time() - hit[0] > max_age:
        hist = (dict(post({"type": "portfolio", "user": addr}, retries=2)).get("day") or {}).get("accountValueHistory") or []
        _acct_value[addr] = hit = (time.time(), float(hist[-1][1]) if hist else 0.0)
    return hit[1]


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


# ---------- voice alerts: ElevenLabs reads new positions out loud ----------
# The page asks for /api/voice?id=<alert id> when a tracked wallet opens (or flips into) a position. The sentence is
# made here and turned into speech with ElevenLabs' text-to-speech API; the MP3 is cached in data/voice, so several
# open pages (PC, phone, laptop) share one request. The key comes from ELEVENLABS_API_KEY (.env next to server.py,
# or in the settings folder) and never goes to the page. Standard library only, like the rest of Perp Desk.
VOICE = DATA / "voice"
VOICE_MODEL = "eleven_flash_v2_5"           # ElevenLabs' fastest, cheapest model: right for short alerts
VOICE_ID_RE = re.compile(r"[A-Za-z0-9]{10,40}")
VOICE_KINDS = ("OPENED", "FLIPPED")
_voice_lock = threading.Lock()


def voice_ready():
    return bool(os.environ.get("ELEVENLABS_API_KEY"))


def spoken_money(x, unit_word="dollars"):
    """2_300_000 -> '2.3 million dollars' (written out so the voice doesn't read '$2.30M' letter by letter)."""
    x = abs(float(x or 0))
    if x >= 1e9:
        n, unit = x / 1e9, " billion"
    elif x >= 1e6:
        n, unit = x / 1e6, " million"
    elif x >= 1e3:
        n, unit = x / 1e3, " thousand"
    else:
        return f"{x:.0f} {unit_word}"
    n = f"{n:.1f}".rstrip("0").rstrip(".") if n < 100 else f"{n:.0f}"
    return n + unit + " " + unit_word


def spoken_name(label):
    label = re.sub(r"\s+", " ", re.sub(r"[^\w\s.'&-]", " ", str(label or ""))).strip()[:40]
    return "A wallet" if not label or re.fullmatch(r"0x[0-9a-fA-F.…]*", label) else label


def voice_text(ev):
    """What gets read out, e.g. 'Whale Joe opened a 2.3 million dollar BTC long at 20x.'"""
    coin = str(ev.get("coin") or "").split(":")[-1]
    side = "long" if ev.get("side") == "LONG" else "short"
    verb = "flipped to" if ev.get("kind") == "FLIPPED" else "opened"
    lev = f" at {ev['lev']:g}x" if isinstance(ev.get("lev"), (int, float)) and ev["lev"] else ""
    return f"{spoken_name(ev.get('label'))} {verb} a {spoken_money(ev.get('value'), 'dollar')} {coin} {side}{lev}."


def voice_audio(text, voice_id):
    """MP3 bytes for text, from the cache or ElevenLabs."""
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise RuntimeError("No ElevenLabs key. Put ELEVENLABS_API_KEY in a .env file next to server.py.")
    f = VOICE / (hashlib.sha1(f"{voice_id}|{VOICE_MODEL}|{text}".encode()).hexdigest() + ".mp3")
    with _voice_lock:                       # one request per sentence, even with several pages asking at once
        if f.exists():
            return f.read_bytes()
        body = json.dumps({"text": text, "model_id": VOICE_MODEL}).encode()
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_64", data=body,
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                audio = r.read(5_000_000)
        except urllib.error.HTTPError as e:
            detail = e.read(500).decode("utf-8", "replace")
            raise RuntimeError(f"ElevenLabs said {e.code}: {detail[:200]}")
        VOICE.mkdir(exist_ok=True)
        f.write_bytes(audio)
        old = sorted(VOICE.glob("*.mp3"), key=lambda p: p.stat().st_mtime)
        for p in old[:-300]:                # keep the newest 300 clips
            p.unlink(missing_ok=True)
        return audio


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
            pos = read_positions(addr)
        except Exception as e:
            with lock:
                snapshots.setdefault(addr, {})["error"] = str(e)[:120]
            continue
        try:
            value = account_value(addr)
        except Exception:                       # keep the last total; positions and alerts carry on without it
            value = _acct_value.get(addr, (0, None))[1]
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


# ---------- traders from apps (pump.fun, fomo) ----------
# Apps that trade on Hyperliquid tag every order with their own builder address, and Hyperliquid publishes all
# tagged trades once a day: stats-data.hyperliquid.xyz/Mainnet/builder_fills/<builder>/<YYYYMMDD>.csv.lz4.
# Neither app has published its addresses. pump.fun's is Flowscan's label for it. fomo uses two, both tracked by DefiLlama:
# the newer one (since June 2026) carries most of its perps, the older one the rest. "rev" changes the saved summaries' names
# whenever an app's address list changes, so old summaries aren't reused.
# Most of these traders aren't on Hyperliquid's leaderboard (it only lists ~47,000 accounts), so they get their own list.
# Each address: (address, first day it has trades). Before that day it isn't asked for.
APPS = {"pump": {"name": "pump.fun", "rev": "", "builders": [("0x95985ed24b5d1047cd09c380c7d9cb7d6f2c22ae", "20260925")]},
        "fomo": {"name": "fomo", "rev": "2", "builders": [("0x2a2b6b093a9813fbd8cddae800c3d17d46460d17", "20260605"),
                                                          ("0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb", "20250301")]}}
APP_URL = "https://stats-data.hyperliquid.xyz/Mainnet/builder_fills/{}/{}.csv.lz4"
APP_WINDOWS = {"day": 1, "week": 7, "month": 30, "allTime": 0}     # 0 = every day since the app started
APPS_DIR = DATA / "apps"       # one summary per app per day; a finished day never changes
APPS_DIR.mkdir(exist_ok=True)
app_days = {}                  # (app, "YYYYMMDD") -> {addr: {v, p, n, t, c, h}}
app_missing = {}               # (app, day) -> when we last found it not published yet
app_views = {}                 # (app, days) -> {"users", "days", "at"}
app_loading = set()
app_error = {"msg": ""}


def lz4_frame(data):
    """Decompress an LZ4 frame (what Hyperliquid's daily files use). Small, so there's nothing to install."""
    out, i = bytearray(), 0
    while i < len(data):
        magic = struct.unpack_from("<I", data, i)[0]
        if 0x184D2A50 <= magic <= 0x184D2A5F:            # skippable frame
            i += 8 + struct.unpack_from("<I", data, i + 4)[0]
            continue
        if magic != 0x184D2204:
            raise ValueError("not an LZ4 file")
        flg = data[i + 4]
        i += 7 + (8 if flg & 8 else 0) + (4 if flg & 1 else 0)
        while True:
            size = struct.unpack_from("<I", data, i)[0]
            i += 4
            if size == 0:
                break
            raw, size = size & 0x80000000, size & 0x7FFFFFFF
            src = data[i:i + size]
            i += size + (4 if flg & 16 else 0)
            if raw:
                out += src
                continue
            j, n = 0, len(src)
            while j < n:
                tok = src[j]; j += 1
                lit = tok >> 4
                if lit == 15:
                    while True:
                        b = src[j]; j += 1; lit += b
                        if b != 255:
                            break
                out += src[j:j + lit]; j += lit
                if j >= n:
                    break
                off = src[j] | (src[j + 1] << 8); j += 2
                ml = tok & 15
                if ml == 15:
                    while True:
                        b = src[j]; j += 1; ml += b
                        if b != 255:
                            break
                ml += 4
                s = len(out) - off
                if off >= ml:
                    out += out[s:s + ml]
                else:
                    for k in range(ml):
                        out.append(out[s + k])
        if flg & 4:
            i += 4
    return bytes(out)


def summarize_app_day(text):
    """Per trader: volume, closed PnL, trades, last trade, volume per coin, trades per hour (UTC)."""
    users = {}
    for r in csv.DictReader(io.StringIO(text)):
        a = r["user"].lower()
        u = users.get(a)
        if u is None:
            u = users[a] = {"v": 0.0, "p": 0.0, "n": 0, "t": 0, "c": {}, "h": {}}
        vol = float(r["px"]) * float(r["sz"])
        u["v"] += vol
        u["p"] += float(r["closed_pnl"] or 0)
        u["n"] += 1
        u["c"][r["coin"]] = u["c"].get(r["coin"], 0) + vol
        ts = r["time"]
        u["h"][ts[11:13]] = u["h"].get(ts[11:13], 0) + 1
        u["t"] = max(u["t"], calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")))
    for u in users.values():
        u["v"], u["p"] = round(u["v"], 2), round(u["p"], 2)
        u["c"] = {k: round(v, 2) for k, v in u["c"].items()}
    return users


def app_day(app, day, keep=True):
    """One day's summary, or None if Hyperliquid hasn't published that day yet. keep=False (old days, for the all-time
    list) doesn't save or cache it."""
    key = (app, day)
    if key in app_days:
        return app_days[key]
    f = APPS_DIR / f"{app}{APPS[app]['rev']}-{day}.json"
    if f.exists():
        users = json.loads(f.read_text(encoding="utf-8"))
        if keep:
            app_days[key] = users
        return users
    if time.time() - app_missing.get(key, 0) < 3600:
        return None
    recent = day >= time.strftime("%Y%m%d", time.gmtime(time.time() - 3 * 86400))
    text = ""
    for n, (builder, start) in enumerate(APPS[app]["builders"]):
        if day < start:
            continue
        try:
            with urllib.request.urlopen(APP_URL.format(builder, day), timeout=120) as r:
                part = lz4_frame(r.read()).decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404):
                raise
            if n == 0 and recent:       # the main address's newest days: not published yet
                app_missing[key] = time.time()
                return None
            continue                    # no trades through that address that day
        text += part if not text else part.split("\n", 1)[1] if "\n" in part else ""
    users = summarize_app_day(text) if text else {}
    if keep:
        f.write_text(json.dumps(users), encoding="utf-8")
        app_days[key] = users
    return users


def merge_users(merged, users):
    for a, u in users.items():
        m = merged.get(a)
        if m is None:
            m = merged[a] = {"v": 0.0, "p": 0.0, "n": 0, "t": 0, "f": u["t"], "c": {}, "h": {}}
        m["v"] += u["v"]; m["p"] += u["p"]; m["n"] += u["n"]; m["t"] = max(m["t"], u["t"])
        m["f"] = min(m.get("f") or u["t"], u["t"])          # first day seen (its last trade that day)
        for k, v in u["c"].items():
            m["c"][k] = m["c"].get(k, 0) + v
        for k, v in u["h"].items():
            m["h"][k] = m["h"].get(k, 0) + v


# All time: every trader who ever traded through the app, kept for good in apps/<app>-alltime.json and topped up as
# new days come out. The first time, it downloads every day since the app started (a few hundred MB, in the background).
# The full list is ~100 MB in memory, so only a small index stays loaded (wallet -> last trade, for Order Flow's labels and
# the Matrix); the full list loads while you look at All time and is let go 2 minutes after.
app_hist = {}                  # app -> {"done": days read, "total": days to read} while the history downloads
alltime_index = {}             # app -> {addr: last trade time}
alltime_cache = {}             # app -> {"view": {...}, "used": when}
alltime_lock = threading.Lock()


def alltime_files(app):
    base = APPS_DIR / f"{app}{APPS[app]['rev']}-alltime"
    return base.with_suffix(".json"), Path(str(base) + "-days.json")


def read_alltime(app):
    f, _ = alltime_files(app)
    if not f.exists():
        return {"days": [], "users": {}}
    hook = lambda pairs: {sys.intern(k): v for k, v in pairs}        # one shared copy of "BTC", "13", ...
    return json.loads(f.read_text(encoding="utf-8"), object_pairs_hook=hook)


def alltime_view(app):
    """The full all-time list (loaded from disk if needed, let go 2 minutes after its last use)."""
    with alltime_lock:
        c = alltime_cache.get(app)
        if c is None:
            saved = read_alltime(app)
            c = alltime_cache[app] = {"view": {"users": saved["users"], "days": sorted(saved["days"], reverse=True),
                                               "at": time.time()}}
        c["used"] = time.time()
        return c["view"]


def save_alltime(f, fdays, have, users):
    for u in users.values():           # keep it small: top 8 coins per trader
        if len(u["c"]) > 8:
            u["c"] = dict(sorted(u["c"].items(), key=lambda kv: -kv[1])[:8])
    f.write_text(json.dumps({"days": sorted(have), "users": users}), encoding="utf-8")
    fdays.write_text(json.dumps(sorted(have)), encoding="utf-8")       # written second: never lists unsaved days


def update_alltime(app):
    f, fdays = alltime_files(app)
    start = min(b[1] for b in APPS[app]["builders"])
    t0 = calendar.timegm(time.strptime(start, "%Y%m%d"))
    days = [time.strftime("%Y%m%d", time.gmtime(t)) for t in range(t0, int(time.time()) - 86400 + 1, 86400)]
    have = set(read_json(fdays, []))
    todo = [d for d in days if d not in have]
    if todo or app not in alltime_index:
        saved = read_alltime(app)
        have, users = set(saved["days"]), saved["users"]
        todo = [d for d in days if d not in have]
        if todo:
            app_hist[app] = {"done": 0, "total": len(todo)}
        recent = time.strftime("%Y%m%d", time.gmtime(time.time() - 40 * 86400))
        added = 0
        for i, d in enumerate(todo):
            day = app_day(app, d, keep=d >= recent)
            app_hist[app]["done"] = i + 1
            if day is None:
                continue               # not published yet: next time
            merge_users(users, day)
            have.add(d)
            added += 1
            if added % 20 == 0:        # save as it goes, so a restart picks up where it left off
                save_alltime(f, fdays, have, users)
                alltime_index[app] = {a: u["t"] for a, u in users.items()}
        if added or not fdays.exists():
            save_alltime(f, fdays, have, users)
        alltime_index[app] = {a: u["t"] for a, u in users.items()}
        with alltime_lock:
            alltime_cache.pop(app, None)       # the next look at All time reads the updated file
        del users, saved
    app_hist.pop(app, None)


def alltime_janitor():
    while True:
        time.sleep(30)
        with alltime_lock:
            for app in [a for a, c in alltime_cache.items() if time.time() - c["used"] > 120]:
                alltime_cache.pop(app, None)


def load_app(app, days):
    """Merge the latest `days` published days into one list of traders (days 0: all time)."""
    if (app, days) in app_loading:
        return
    app_loading.add((app, days))
    try:
        if days == 0:
            update_alltime(app)
            return
        got, merged, today = [], {}, time.time()
        for back in range(1, days + 4):            # today's file never exists yet; the newest may be a day late
            if len(got) == days:
                break
            day = time.strftime("%Y%m%d", time.gmtime(today - back * 86400))
            users = app_day(app, day)
            if users is None:
                continue
            got.append(day)
            merge_users(merged, users)
        app_views[(app, days)] = {"users": merged, "days": got, "at": time.time()}
        app_error["msg"] = ""
        keep = time.strftime("%Y%m%d", time.gmtime(today - 40 * 86400))
        for f in APPS_DIR.glob("*-*.json"):        # keep about 40 days of daily files (the all-time file stays)
            if f.stem.split("-")[-1].isdigit() and f.stem.split("-")[-1] < keep:
                f.unlink(missing_ok=True)
    except Exception as e:
        app_error["msg"] = str(e)[:200]
    finally:
        app_loading.discard((app, days))


# account value of app traders on screen, read a few at a time
acct_values = {}               # addr -> (value, when)
acct_q, acct_queued = [], set()
acct_cv = threading.Condition()


def acct_worker():
    while True:
        with acct_cv:
            while not acct_q:
                acct_cv.wait()
            addr = acct_q.pop(0)
        try:
            acct_values[addr] = (account_value(addr), time.time())     # the whole account, like the Wallets tab
        except Exception:
            pass
        finally:
            with acct_cv:
                acct_queued.discard(addr)
        time.sleep(0.5)


def queue_acct(addr):
    with acct_cv:
        if addr not in acct_queued:
            acct_queued.add(addr)
            acct_q.append(addr)
            acct_cv.notify()


def app_traders_query(q):
    app = q.get("app", "")
    if app not in APPS:
        return {"error": "unknown app"}
    days = APP_WINDOWS.get(q.get("window"), 7)
    if days == 0:                      # all time: the saved list, once its history has downloaded
        if app in app_hist or app not in alltime_index:
            threading.Thread(target=load_app, args=(app, 0), daemon=True).start()
            return {"loading": True, "rows": [], "days": days, "history": app_hist.get(app), "error": app_error["msg"]}
        view = alltime_view(app)
    else:
        view = app_views.get((app, days))
    if days and (view is None or time.time() - view["at"] > 3 * 3600):
        threading.Thread(target=load_app, args=(app, days), daemon=True).start()
    if view is None:
        return {"loading": True, "rows": [], "days": days, "history": app_hist.get(app), "error": app_error["msg"]}
    f = lambda k, d: float(q.get(k) or d)
    min_vol, min_pnl = f("minVolume", 0), f("minPnl", -1e15)
    name = APPS[app]["name"]
    out = []
    for a, u in view["users"].items():
        if u["v"] < min_vol or u["p"] < min_pnl:
            continue
        av = acct_values.get(a)
        out.append({"address": a, "app": name, "volume": u["v"], "pnl": u["p"], "trades": u["n"], "last": u["t"],
                    "value": av[0] if av else None, "tracked": a in wallets, "_u": u})
    key = {"pnl": "pnl", "trades": "trades", "last": "last", "value": "value"}.get(q.get("sort"), "volume")
    out.sort(key=lambda x: -(x[key] if x[key] is not None else -1e18))
    coin, want = q.get("coin", ""), q.get("style", "")
    min_share = float(q.get("minShare") or 0.2)
    limit, pending, rows = int(q.get("limit", 200)), 0, []
    for x in out:
        u = x.pop("_u")
        tot = sum(u["c"].values()) or 1
        x["coins"] = dict(sorted(((c, v / tot) for c, v in u["c"].items()), key=lambda kv: -kv[1]))
        if coin and x["coins"].get(coin, 0) < min_share:
            continue
        x["hours"] = [u["h"].get(f"{h:02d}", 0) for h in range(24)]
        st = styles.get(x["address"])
        x["style"] = {k: v for k, v in st.items() if k not in ("heat", "coins")} if st else None
        if want and (x["style"] or {}).get("style") != want:
            if not st and pending < 60:     # find out a few at a time; the rest show up as these finish
                pending += 1
                queue_style(x["address"])
            continue
        rows.append(x)
        if len(rows) >= limit:
            break
    for x in rows[:60]:       # styles and account values for the top of the list (Hyperliquid's rate limit)
        if not x["style"]:
            pending += 1
            queue_style(x["address"])
        av = acct_values.get(x["address"])
        if not av or time.time() - av[1] > 600:
            queue_acct(x["address"])
    if coin:
        rows.sort(key=lambda x: -x["coins"].get(coin, 0))
    lb_last[:] = [x["address"] for x in rows]
    d = view["days"]
    return {"loading": False, "count": len(rows), "traders": len(view["users"]), "days": [d[0], d[-1]] if len(d) > 1 else d,
            "dayCount": len(d), "history": app_hist.get(app) if days == 0 else None,
            "pending": pending, "rows": rows, "fetched": view["at"], "error": app_error["msg"]}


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

_ts = {"info": None, "at": 0}
_ts_lock = threading.Lock()


def ts_info(max_age=600):
    """What `tailscale status` says about this PC: its address, the names it answers to, the Tailscale login that owns
    it and the names of the other devices (by Tailscale IP). Empty when Tailscale isn't running."""
    with _ts_lock:
        if _ts["info"] is not None and time.time() - _ts["at"] < max_age:
            return _ts["info"]
    info = {"url": "", "names": set(), "owner": "", "peers": {}}
    for exe in ("tailscale", r"C:\Program Files\Tailscale\tailscale.exe"):
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            st = json.loads(out)
        except Exception:
            continue
        me = st.get("Self") or {}
        name = me.get("DNSName", "").rstrip(".").lower()
        if not name:
            continue
        info["url"] = f"https://{name}:{PORT}"
        info["names"] = {name, name.split(".")[0], *(ip.lower() for ip in me.get("TailscaleIPs") or [])}
        info["owner"] = str(((st.get("User") or {}).get(str(me.get("UserID"))) or {}).get("LoginName") or "").lower()
        for p in (st.get("Peer") or {}).values():
            for ip in p.get("TailscaleIPs") or []:
                info["peers"][ip] = p.get("DNSName", "").split(".")[0] or p.get("HostName") or ip    # iPhones call themselves "localhost"
        for ip in me.get("TailscaleIPs") or []:
            info["peers"][ip] = name.split(".")[0]
        break
    with _ts_lock:
        _ts.update(info=info, at=time.time())
    return info


def tailnet_url():
    """https://<this-pc>.<tailnet>.ts.net:<port>, the address `tailscale serve` publishes, or ''."""
    return ts_info()["url"]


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
                         "oi": float(c.get("openInterest") or 0) * px, "oic": float(c.get("openInterest") or 0),
                         "maxLev": u.get("maxLeverage"),
                         "group": BUILDER_GROUP if dex else groups.get(u["name"], "Other")})
        by_dex[dex] = (time.time(), rows)
        _markets.setdefault("settles", {})[dex] = meta.get("collateralToken", 0)      # the token it settles in (0 = USDC)
    rows = [r for d in [""] + _markets["dexs"] for r in by_dex.get(d, (0, []))[1]]
    if rows:
        _markets.update(at=time.time(), rows=rows)
    return _markets["rows"]


# ---------- Ourbit: which Hyperliquid coin is which Ourbit future (for the Ourbit panel) ----------
# Matched by name, and only kept when the prices agree, so a different coin with the same ticker never gets linked.
# Hyperliquid's k-coins (kPEPE = 1000 PEPE) match Ourbit's 1000PEPE or PEPE at the right scale.
OURBIT_ALIAS = {"GOLD": ["XAU", "XAUT"], "SP500": ["SPX500", "SPX"], "PLATINUM": ["XPT"], "PALLADIUM": ["XPD"],
                "PUMP": ["PUMPFUN"], "TRUMP": ["TRUMPSOL", "TRUMPOFFICIAL"], "NEIRO": ["NEIROCTO"], "CL": ["WTI", "USOIL"]}
_ourbit = {"at": 0, "map": {}}


def ourbit_match(markets, contracts, tickers):
    price = {t["symbol"]: t.get("lastPrice") for t in tickers}
    by_base = {}
    for c in contracts:
        if c.get("settleCoin") == "USDT" and c.get("quoteCoin") == "USDT" and not c.get("isHidden") and c.get("state") == 0:
            by_base.setdefault(str(c.get("baseCoin", "")).upper(), []).append(c["symbol"])
    out = {}
    for m in markets:
        name, k = m["coin"].split(":")[-1], 1
        if re.match(r"^k[A-Z]", name):
            name, k = name[1:], 1000
        name = name.upper()
        for base in [name] + OURBIT_ALIAS.get(name, []) + ["1000" + name]:
            mult = 1000 if base.startswith("1000") and base != name else 1
            sym = next((x for x in by_base.get(base, []) if price.get(x) and m.get("px")
                        and 0.8 < (m["px"] / k) / (price[x] / mult) < 1.25), None)
            if sym:
                out[m["coin"]] = sym
                break
    return out


def ourbit_map():
    if time.time() - _ourbit["at"] > 3600:
        def get(path):
            req = urllib.request.Request("https://futures.ourbit.com/api/v1/contract/" + path, headers={"User-Agent": "PerpDesk"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))["data"]
        try:
            _ourbit.update(at=time.time(), map=ourbit_match(all_markets(), get("detail"), get("ticker")))
        except Exception as e:
            print("Ourbit list:", e, flush=True)
            _ourbit["at"] = time.time() - 3000           # try again in 10 minutes
    return _ourbit["map"]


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
            pos = read_positions(addr)
        except Exception:
            pos = {}
        lb = next((r for r in lb_cache["rows"] or [] if r["address"] == addr), None)
        out.update(name=(lb or {}).get("name") or "", value=out["accountValue"], positions=pos,
                   long=sum(p["value"] for p in pos.values() if p["side"] == "LONG"),
                   short=sum(p["value"] for p in pos.values() if p["side"] == "SHORT"),
                   style=styles.get(addr))
    _profiles[addr] = (time.time(), out)
    return out


# ---------- profile page (#/wallet/0x...) ----------
# Everything public about one wallet, any wallet. This side only fetches: each part is cached on its own and a part that
# fails is named in "errors" (or is null in "dexs"), never left out quietly. The page (wpRead in index.html) does all the
# math, and the website's engine.js sends the same payload, so every build shows the same numbers.

_wp = {}                    # (address, part) -> (fetched_at, data)
_wp_prices = {"at": 0, "px": {}, "pairs": {}}
_wp_pool = concurrent.futures.ThreadPoolExecutor(12)
WP_ROWS = 200               # orders, fills and transfers sent to the page


def wp_part(addr, part, ttl, fetch):
    hit = _wp.get((addr, part))
    if hit and time.time() - hit[0] < ttl:
        return hit
    if len(_wp) > 3000:
        for k in sorted(list(_wp), key=lambda k: _wp.get(k, (0,))[0])[:1000]:
            _wp.pop(k, None)
    _wp[(addr, part)] = hit = (time.time(), fetch())
    return hit


def wp_prices():
    """Dollar price of every spot token (by token number), and the names behind spot pairs like @107. Cached a minute."""
    if time.time() - _wp_prices["at"] > 60:
        meta, ctxs = post({"type": "spotMetaAndAssetCtxs"}, timeout=10, retries=2)
        mark = {c["coin"]: float(c.get("markPx") or 0) for c in ctxs}
        names = {t["index"]: t["name"] for t in meta["tokens"]}
        px, pairs = {0: 1.0}, {}
        for u in sorted(meta["universe"], key=lambda u: u["tokens"][1] != 0):      # USDC pairs first
            base, quote = u["tokens"]
            pairs[u["name"]] = f"{names.get(base, '?')}/{names.get(quote, '?')}"
            if base not in px and quote in px and mark.get(u["name"]):
                px[base] = mark[u["name"]] * px[quote]
        _wp_prices.update(at=time.time(), px=px, pairs=pairs)
    return _wp_prices


def wp_transfers(addr):
    """Newest deposits, withdrawals and transfers. Hyperliquid answers oldest first and stops at 2000 rows, so a busy
    wallet gets a shorter window until the newest rows fit."""
    rows = []
    for days in (90, 14, 2, 0.25):
        rows = post({"type": "userNonFundingLedgerUpdates", "user": addr, "startTime": int((time.time() - days * 86400) * 1000)},
                    timeout=12, retries=2)
        if len(rows) < 2000:
            break
    return sorted(rows, key=lambda r: -r["time"])[:WP_ROWS]


def wallet_page(addr):
    if not _markets["dexs"]:
        all_markets()                                   # also learns the builder markets and what each one settles in
    ask = lambda **body: post({**body, "user": addr}, timeout=10, retries=2)
    top = lambda rows, key: {"n": len(rows), "rows": sorted(rows, key=lambda r: -r[key])[:WP_ROWS]}
    parts = {
        "mode": (300, lambda: ask(type="userAbstraction")),
        "spot": (20, lambda: ask(type="spotClearinghouseState")),
        "portfolio": (120, lambda: dict(ask(type="portfolio"))),
        "staking": (300, lambda: ask(type="delegatorSummary")),
        "vaults": (300, lambda: ask(type="userVaultEquities")),
        "lending": (300, lambda: ask(type="borrowLendUserState")),
        "orders": (45, lambda: top(ask(type="frontendOpenOrders", dex="ALL_DEXS"), "timestamp")),
        "fills": (90, lambda: top(ask(type="userFills", aggregateByTime=True), "time")),
        "transfers": (180, lambda: wp_transfers(addr)),
    }
    dexs = [""] + _markets["dexs"]
    for dex in dexs:
        parts["dex:" + dex] = (20, lambda dex=dex: ask(type="clearinghouseState", **({"dex": dex} if dex else {})))
    jobs = {k: _wp_pool.submit(wp_part, addr, k, ttl, fn) for k, (ttl, fn) in parts.items()}
    jobs["prices"] = _wp_pool.submit(wp_prices)
    got, errors = {}, []
    for k, j in jobs.items():
        try:
            got[k] = j.result()
        except Exception:
            errors.append(k)
    data = {k: got[k][1] if k in got else None for k in parts}
    if not any(data["dex:" + d] for d in dexs) and data["portfolio"] is None:
        raise RuntimeError("Couldn't load this wallet. Hyperliquid didn't respond. Try again.")
    if not _markets["dexs"]:
        errors.append("dexs")                           # the list of builder markets itself is missing
    coins = {r["coin"] for k in ("orders", "fills") if data[k] for r in data[k]["rows"]}
    prices = got.get("prices") or {"px": {}, "pairs": {}}
    held = {b["token"] for b in (data["spot"] or {}).get("balances", [])} | {0, 150}       # 150 = HYPE, for staking
    held |= {t for t, _ in (data["lending"] or {}).get("tokenToState", [])}
    st = styles.get(addr)
    if not st:
        queue_style(addr, front=True)
    lb = next((r for r in lb_cache["rows"] or [] if r["address"] == addr), None)
    return {"address": addr, "name": wallets.get(addr) or (lb or {}).get("name") or "",
            "at": min(got[k][0] for k in got if k == "spot" or k.startswith("dex:")) if any(k == "spot" or k.startswith("dex:") for k in got) else None,
            "dexs": {d: data["dex:" + d] for d in dexs}, "settles": _markets.get("settles", {}),
            "prices": {str(t): p for t, p in prices["px"].items() if t in held}, "pairs": {c: prices["pairs"][c] for c in coins if c in prices["pairs"]},
            "style": {k: st.get(k) for k in ("style", "holdMin", "trips", "perDay")} if st else None, "errors": errors,
            **{k: data[k] for k in ("mode", "spot", "portfolio", "staking", "vaults", "lending", "orders", "fills", "transfers")}}


# ---------- Matrix: price, OI, CVD and funding read together, plus a liquidation map and whale lean ----------
# Hyperliquid publishes no OI or CVD history, so Perp Desk records them for the Matrix coins itself:
# price / OI / funding every minute (from the market list) and every trade's buy or sell volume (websocket).

MATRIX_FILE = DATA / "matrix.json"
WHALES_FILE = DATA / "whales.json"
MX_KEEP = 3 * 24 * 3600          # keep 3 days of readings
MX_MAX_COINS = 20
WHALE_MIN = 1_000_000            # "whale" = account worth $1M or more
WHALE_MAX = 1500                 # biggest active accounts scanned per sweep
mx = {"coins": ["BTC", "ETH", "SOL", "HYPE"], "hist": {}, "flow": {}, "histSince": {}, "flowSince": {}, "wsError": "", "wsLive": False}
mx_lock = threading.Lock()
mx_seen = {}                     # coin -> (deque, set) of recent trade ids, so a resubscribe never counts a trade twice
whales = {"pos": {}, "value": {}, "sweepStart": 0, "sweepDone": 0, "done": 0, "total": 0}


def mx_save():
    with mx_lock:
        out = {"coins": mx["coins"], "hist": mx["hist"], "histSince": mx["histSince"], "flowSince": mx["flowSince"],
               "flow": {c: {str(k): v for k, v in fl.items()} for c, fl in mx["flow"].items()}, "saved": time.time()}
        raw = json.dumps(out, separators=(",", ":"))
    MATRIX_FILE.write_text(raw, encoding="utf-8")


def mx_load():
    d = read_json(MATRIX_FILE, None)
    if not d:
        return
    mx["coins"] = d.get("coins") or mx["coins"]
    mx["hist"] = d.get("hist") or {}
    mx["flow"] = {c: {int(k): v for k, v in fl.items()} for c, fl in (d.get("flow") or {}).items()}
    if time.time() - d.get("saved", 0) < 600:          # a quick restart: the readings still count as continuous
        mx["histSince"], mx["flowSince"] = d.get("histSince") or {}, d.get("flowSince") or {}
    w = read_json(WHALES_FILE, None)
    if w:
        whales.update(pos=w.get("pos") or {}, value=w.get("value") or {}, sweepDone=w.get("sweepDone", 0))


def mx_sampler():
    """Once a minute: price, open interest (in coins) and funding for each Matrix coin."""
    last_save = time.time()
    while True:
        try:
            rows = {r["coin"]: r for r in all_markets()}
            now = time.time()
            with mx_lock:
                for c in mx["coins"]:
                    r = rows.get(c)
                    if not r or not r.get("px"):
                        continue
                    h = mx["hist"].setdefault(c, [])
                    h.append([round(now), r["px"], r.get("oic", 0), r["funding"]])
                    mx["histSince"].setdefault(c, now)
                    while h and h[0][0] < now - MX_KEEP:
                        h.pop(0)
                    fl = mx["flow"].get(c) or {}
                    for k in [k for k in fl if k < (now - MX_KEEP) // 60]:
                        del fl[k]
            if time.time() - last_save > 300:
                mx_save()
                last_save = time.time()
        except Exception:
            pass
        time.sleep(61 - time.time() % 60)


class MiniWS:
    """Just enough of a websocket client (stdlib only) for Hyperliquid's public feed."""

    def __init__(self, host, path):
        raw = socket.create_connection((host, 443), timeout=20)
        self.s = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            resp += chunk
        head, _, self.buf = resp.partition(b"\r\n\r\n")
        if b" 101" not in head.split(b"\r\n")[0]:
            raise ConnectionError(head.split(b"\r\n")[0].decode(errors="replace"))

    def send(self, data, opcode=1):
        data = data.encode() if isinstance(data, str) else data
        n, mask = len(data), os.urandom(4)
        hdr = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack(">H", n)
                                         if n < 65536 else bytes([0xFF]) + struct.pack(">Q", n))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self, wait):
        """The next text message, or None if nothing arrived within `wait` seconds."""
        if not self.buf and not self.s.pending() and not select.select([self.s], [], [], wait)[0]:
            return None
        msg = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            op = b1 & 0x0F
            if op == 8:
                raise ConnectionError("server closed the feed")
            if op == 9:
                self.send(data, 10)
                continue
            if op == 10:
                continue
            msg += data
            if b1 & 0x80:
                return msg.decode("utf-8", "replace")


def mx_trades():
    """Hyperliquid's trade feed for the Matrix coins: buy vs sell volume per minute (taker side), for CVD."""
    backoff = 2
    while True:
        subs = set()
        try:
            ws = MiniWS("api.hyperliquid.xyz", "/ws")
            mx.update(wsLive=True, wsError="")
            backoff, last_ping = 2, time.time()
            while True:
                want = set(mx["coins"])
                for c in want - subs:
                    ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))
                    mx["flowSince"].setdefault(c, time.time())
                for c in subs - want:
                    ws.send(json.dumps({"method": "unsubscribe", "subscription": {"type": "trades", "coin": c}}))
                subs = want
                if time.time() - last_ping > 40:              # Hyperliquid drops sockets that stay quiet for 60 s
                    ws.send('{"method":"ping"}')
                    last_ping = time.time()
                msg = ws.recv(1.0)
                if not msg or '"trades"' not in msg[:40]:
                    continue
                data = json.loads(msg).get("data") or []
                with mx_lock:
                    for t in data:
                        c = t.get("coin")
                        if c not in want:
                            continue
                        dq, seen = mx_seen.setdefault(c, (collections.deque(maxlen=5000), set()))
                        if t.get("tid") in seen:
                            continue
                        if len(dq) == dq.maxlen:
                            seen.discard(dq[0])
                        dq.append(t.get("tid"))
                        seen.add(t.get("tid"))
                        b = mx["flow"].setdefault(c, {}).setdefault(int(t["time"] // 60000), [0.0, 0.0])
                        b[0 if t.get("side") == "B" else 1] += float(t["px"]) * float(t["sz"])
        except Exception as e:
            mx.update(wsLive=False, wsError=str(e)[:150])
            mx["flowSince"].clear()                           # a gap: CVD coverage restarts after reconnecting
        time.sleep(backoff)
        backoff = min(60, backoff * 2)


def whale_worker():
    """Reads the positions of the biggest active accounts ($1M+) one by one (~1.2 s apart, light on
    Hyperliquid's limit). Used for the whale long/short tiebreaker and the liquidation map."""
    while True:
        rows = lb_cache["rows"]
        if not rows:
            time.sleep(30)
            continue
        cand = [r for r in rows if r["value"] >= WHALE_MIN and r["perf"].get("month", {}).get("vlm", 0) > 0
                and not re.search(r"HLP|Liquidat|Hyperliquidity", r["name"] or "", re.I)]
        cand = sorted(cand, key=lambda r: -r["value"])[:WHALE_MAX]
        whales.update(sweepStart=time.time(), done=0, total=len(cand))
        for i, r in enumerate(cand):
            a = r["address"]
            if a not in wallets:                               # tracked wallets come from the live poller instead
                try:
                    st = post({"type": "clearinghouseState", "user": a}, retries=1)
                    pos = {}
                    for ap in st.get("assetPositions", []):
                        p = ap["position"]
                        sz = float(p["szi"])
                        if sz:
                            pos[p["coin"]] = [1 if sz > 0 else -1, abs(float(p["positionValue"])),
                                              float(p["liquidationPx"]) if p.get("liquidationPx") else None]
                    with mx_lock:
                        whales["pos"][a] = pos
                        whales["value"][a] = float((st.get("marginSummary") or {}).get("accountValue") or r["value"])
                except Exception:
                    time.sleep(10)
                time.sleep(1.2)
            whales["done"] = i + 1
            if i % 25 == 24:
                WHALES_FILE.write_text(json.dumps({"pos": whales["pos"], "value": whales["value"],
                                                   "sweepDone": whales["sweepDone"]}), encoding="utf-8")
        keep = {r["address"] for r in cand}
        with mx_lock:
            for a in [a for a in whales["pos"] if a not in keep]:
                whales["pos"].pop(a, None)
                whales["value"].pop(a, None)
        whales["sweepDone"] = time.time()
        WHALES_FILE.write_text(json.dumps({"pos": whales["pos"], "value": whales["value"], "sweepDone": whales["sweepDone"]}),
                               encoding="utf-8")
        time.sleep(60)


# Every pump.fun and fomo trader ever seen, whatever their size: their open positions go into the Matrix's liquidation map
# too. Hyperliquid has no way to read many accounts at once, so it's one per second, in turns. Next up is whoever has
# waited longest, where open positions count 6x and trading in the last 7 days 3x. Never-read accounts go first if they
# traded in the last 7 days; older ones are worked in as if unread for 6 hours, so the active ones keep getting re-read.
APP_POS_FILE = DATA / "app-positions.json"
app_pos = {}       # addr -> {coin: [side, value, liq]} for app traders holding positions
app_val = {}       # addr -> account value (perps plus spot)
app_read = {}      # addr -> when last read
app_sweep = {"total": 0, "read": 0}


def app_traders_all():
    """addr -> last trade time, and addr -> app names, for every pump.fun and fomo trader ever seen (the last 7 days
    until the all-time list has downloaded)."""
    last, tags = {}, {}
    for app, info in APPS.items():
        idx = alltime_index.get(app) or {a: u["t"] for a, u in (app_views.get((app, 7)) or {}).get("users", {}).items()}
        for a, t in idx.items():
            last[a] = max(last.get(a, 0), t)
            tags.setdefault(a, []).append(info["name"])
    return last, tags


def app_history_worker():
    """Keeps the 7-day and all-time lists up to date (new days come out daily, about a day late)."""
    while True:
        for app in APPS:
            load_app(app, 7)
        for app in APPS:
            load_app(app, 0)
        time.sleep(3 * 3600)


def app_sweep_worker():
    saved = read_json(APP_POS_FILE, {})
    app_pos.update(saved.get("pos", {})); app_val.update(saved.get("value", {})); app_read.update(saved.get("read", {}))
    while True:
        last, _ = app_traders_all()
        with mx_lock:
            skip = set(whales["pos"])
        cand = [a for a in last if a not in skip and a not in wallets]   # those two are read elsewhere already
        app_sweep["total"] = len(cand)
        app_sweep["read"] = sum(1 for a in cand if a in app_read)
        if not cand:
            time.sleep(60)
            continue
        t = time.time()

        def prio(a):
            active = t - last[a] < 7 * 86400
            if a not in app_read:
                return 1e12 + last[a] if active else 6 * 3600 * 6
            return (t - app_read[a]) * (6 if a in app_pos else 3 if active else 1)
        for a in sorted(cand, key=prio, reverse=True)[:200]:
            try:                               # positions only (one request, half the cost of a full account read)
                st = post({"type": "clearinghouseState", "user": a}, retries=1)
                pos = {}
                for ap in st.get("assetPositions", []):
                    p = ap["position"]
                    sz = float(p["szi"])
                    if sz:
                        pos[p["coin"]] = [1 if sz > 0 else -1, abs(float(p["positionValue"])),
                                          float(p["liquidationPx"]) if p.get("liquidationPx") else None]
                with mx_lock:
                    if pos:
                        app_pos[a] = pos
                    else:
                        app_pos.pop(a, None)
                    app_val[a] = float((st.get("marginSummary") or {}).get("accountValue") or 0)
                if a not in app_read:
                    app_sweep["read"] += 1
                app_read[a] = time.time()
            except Exception:
                time.sleep(10)
            time.sleep(1.0)
        keep = set(cand)                       # forget traders who dropped out of the 7-day lists
        with mx_lock:
            for d in (app_pos, app_val):
                for a in [a for a in d if a not in keep]:
                    d.pop(a, None)
        for a in [a for a in app_read if a not in keep]:
            app_read.pop(a, None)
        app_sweep["read"] = sum(1 for a in cand if a in app_read)
        APP_POS_FILE.write_text(json.dumps({"pos": app_pos, "value": app_val, "read": app_read}), encoding="utf-8")


def find_position(q):
    """Find whoever holds a position like the one on a share card (coin, side, size, optionally leverage and the card's
    price). Searches every position Perp Desk knows: $1M+ accounts, pump.fun and fomo traders, your tracked wallets.
    The closest few are re-read live, so the answer uses their exact size and leverage."""
    coin, side = q.get("coin", "").strip(), 1 if q.get("side", "LONG").upper() == "LONG" else -1
    try:
        size = float(q.get("size") or 0)
        card_px = float(q.get("price") or 0)
        lev = float(q.get("lev") or 0)
    except ValueError:
        return {"error": "Size, price and leverage need to be numbers."}
    if not coin or size <= 0:
        return {"error": "Fill in the coin and the size."}
    mid = None
    try:
        mid = float(all_mids().get(coin) or 0) or None
    except Exception:
        pass
    want = size * (mid / card_px) if mid and card_px else size     # what that position is worth now
    norm = lambda c: c.split(":")[-1].upper()      # cards show "NVDA" for xyz:NVDA
    known = {}
    with mx_lock:
        for book in (whales["pos"], app_pos):
            for a, ps in book.items():
                for c, p in ps.items():
                    if norm(c) == norm(coin) and p[0] == side:
                        known[a] = p[1]
    with lock:
        for a, snap in snapshots.items():
            for c, p in (snap.get("positions") or {}).items():
                if a in wallets and norm(c) == norm(coin) and (1 if p["side"] == "LONG" else -1) == side:
                    known[a] = p["value"]
    near = sorted(known, key=lambda a: abs(known[a] - want) / want)[:8]
    near = [a for a in near if abs(known[a] - want) / want < 0.35]
    _, tags = app_traders_all()
    out = []
    for a in near:                       # live re-read: exact size, entry and leverage
        try:
            st = post({"type": "clearinghouseState", "user": a}, retries=1)
        except Exception:
            continue
        for ap in st.get("assetPositions", []):
            p = ap["position"]
            szi = float(p["szi"])
            if norm(p["coin"]) != norm(coin) or not szi or (szi > 0) != (side > 0):
                continue
            val, l = abs(float(p["positionValue"])), (p.get("leverage") or {}).get("value")
            off = abs(abs(szi) - size / card_px) / (size / card_px) if card_px else abs(val - want) / want
            out.append({"address": a, "coin": p["coin"], "apps": tags.get(a, []), "tracked": a in wallets, "value": val, "size": abs(szi),
                        "entry": float(p["entryPx"]), "lev": l, "levType": (p.get("leverage") or {}).get("type"),
                        "off": off, "levMatch": bool(lev and l and abs(l - lev) < 0.5)})
    out.sort(key=lambda x: (not x["levMatch"] if lev else False, x["off"]))
    return {"coin": coin, "want": want, "searched": len(known), "rows": out,
            "appScan": {"total": app_sweep["total"], "read": app_sweep["read"]}}


_mx_cache = {}   # (kind, coin, extra) -> (at, data)


def _cached(key, ttl, fn):
    hit = _mx_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        data = fn()
    except Exception:
        return hit[1] if hit else None
    _mx_cache[key] = (time.time(), data)
    return data


def _thin(arr, n=120):
    if len(arr) <= n:
        return arr
    step = len(arr) / n
    return [arr[int(i * step)] for i in range(n - 1)] + [arr[-1]]


def funding_level(f):        # Hyperliquid funding is per hour; ~0.00125%/h (11% a year) is its usual baseline
    return "very positive" if f >= 5e-5 else "positive" if f > 1.5e-5 else "negative" if f < -5e-6 else "neutral"


MX_TH = {60: (0.4, 0.5, 0.03), 240: (0.8, 1.0, 0.03), 1440: (2.0, 2.5, 0.02)}   # price %, OI %, CVD share of volume
MX_ROWS = [
    {"id": 1, "name": "Healthy uptrend", "need": {"p": "up", "oi": "up", "cvd": "up", "f": "neutral"}, "lean": 1,
     "leanText": "Bullish", "meaning": "New longs are aggressive, room to run."},
    {"id": 2, "name": "Short squeeze / covering", "need": {"p": "up", "oi": "down", "ft": "falling"}, "lean": -1,
     "leanText": "Weak rally", "meaning": "Shorts covering, not new buyers: often fades."},
    {"id": 3, "name": "Limit sellers absorbing", "need": {"p": "up", "oi": "up", "cvd": "down"}, "lean": 0,
     "leanText": "May stall", "meaning": "Passive sellers soak up the buying: the rally may stall at this level."},
    {"id": 4, "name": "Crowded longs", "need": {"p": "flat", "oih": "high", "f": "very positive"}, "lean": -1,
     "leanText": "Long squeeze risk", "meaning": "Longs paying up while price stalls: watch the liquidation levels below."},
    {"id": 5, "name": "Aggressive new shorts", "need": {"p": "down", "oi": "up", "cvd": "down", "f": "negative"}, "lean": -1,
     "leanText": "Bearish (squeeze fuel)", "meaning": "Trend down, but shorts paying funding build squeeze fuel."},
    {"id": 6, "name": "Longs capitulating", "need": {"p": "down", "oi": "down"}, "lean": 1,
     "leanText": "Bottoming", "meaning": "Longs flushing out: often near a bottom once OI is cleared."},
]


def mx_coin(c, win, mkt):
    now = time.time()
    start = now - win * 60
    th_p, th_oi, th_cvd = MX_TH[win]
    m = mkt.get(c) or {}
    px = m.get("px")
    with mx_lock:
        hist = list(mx["hist"].get(c, []))
        fl = dict(mx["flow"].get(c, {}))
        h_since, f_since = mx["histSince"].get(c), mx["flowSince"].get(c)
    h_win = [h for h in hist if h[0] >= start]
    h_cover = (now - max(h_since, h_win[0][0])) / 60 if h_since and h_win else 0
    h_ok = h_cover >= win * 0.9
    # price: our own minute readings, or Hyperliquid's candles until we have enough
    if h_ok:
        p_series = [[h[0], h[1]] for h in h_win]
    else:
        iv = {60: "1m", 240: "5m", 1440: "15m"}[win]
        cs = _cached(("candles", c, win), 120, lambda: post({"type": "candleSnapshot", "req": {
            "coin": c, "interval": iv, "startTime": int(start * 1000), "endTime": int(now * 1000)}}, retries=1)) or []
        p_series = [[k["t"] / 1000, float(k["o"])] for k in cs] + ([[now, px]] if px and cs else [])
    p0 = p_series[0][1] if p_series else None
    p_chg = (px / p0 - 1) * 100 if px and p0 else None
    p_dir = None if p_chg is None else "up" if p_chg >= th_p else "down" if p_chg <= -th_p else "flat"
    # open interest (coins, so a price move alone doesn't look like new positions)
    oic = m.get("oic")
    oi_chg = (oic / h_win[0][2] - 1) * 100 if h_ok and oic and h_win[0][2] else None
    oi_dir = None if oi_chg is None else "up" if oi_chg >= th_oi else "down" if oi_chg <= -th_oi else "flat"
    full_span = (now - h_since) / 3600 if h_since and hist else 0
    oih = None
    if full_span >= 12 and oic:
        top = max(h[2] for h in hist if h[0] >= h_since)
        day = [h for h in hist if h[0] >= now - 86400]
        d_chg = (oic / day[0][2] - 1) * 100 if full_span >= 23 and day and day[0][2] else 0
        oih = "high" if oic >= top * 0.97 or d_chg >= 8 else "normal"
    # funding: now vs the start of the window
    f_now = m.get("funding")
    if h_ok:
        f0 = h_win[0][3]
    else:
        fh = _cached(("funding", c), 900, lambda: post({"type": "fundingHistory", "coin": c,
                                                        "startTime": int((now - 26 * 3600) * 1000)}, retries=1)) or []
        older = [float(x["fundingRate"]) for x in fh if x["time"] / 1000 <= start + 1800]
        f0 = older[-1] if older else (float(fh[0]["fundingRate"]) if fh else None)
    f_lvl = funding_level(f_now) if f_now is not None else None
    f_tr = None if f_now is None or f0 is None else "falling" if f_now - f0 < -4e-6 else "rising" if f_now - f0 > 4e-6 else "steady"
    # CVD: taker buys minus taker sells
    m0, m1 = int(start // 60), int(now // 60)
    mins = [(k, fl[k]) for k in range(m0, m1 + 1) if k in fl]
    buy, sell = sum(v[0] for _, v in mins), sum(v[1] for _, v in mins)
    f_cover = (now - max(f_since, start)) / 60 if f_since else 0
    cvd_ok = f_since is not None and f_cover >= win * 0.9
    cvd, vol = buy - sell, buy + sell
    cvd_dir = None if not cvd_ok or not vol else "up" if cvd / vol >= th_cvd else "down" if cvd / vol <= -th_cvd else "flat"
    run, cvd_series = 0.0, []
    for k, v in mins:
        run += v[0] - v[1]
        cvd_series.append([k * 60, round(run)])
    have = {"p": p_dir, "oi": oi_dir, "cvd": cvd_dir, "f": f_lvl, "ft": f_tr, "oih": oih}
    # which row of the matrix fits
    best, partial = None, None
    for row in MX_ROWS:
        need = row["need"]
        ok = sum(1 for k, v in need.items() if have[k] == v)
        unknown = [k for k, v in need.items() if have[k] is None]
        bad = len(need) - ok - len(unknown)
        if bad == 0 and not unknown:
            if not best or len(need) > len(best["need"]):
                best = row
        elif have["p"] == need["p"] and bad + len(unknown) == 1 and ok >= 2:
            if not partial or ok > partial[1]:
                partial = (row, ok, unknown)
    if best:
        signal = dict(best, match="full")
    elif partial:
        row, ok, unknown = partial
        signal = dict(row, match="waiting" if unknown else "partial", missing=unknown)
    else:
        signal = {"id": 0, "name": "No clear setup", "lean": 0, "leanText": "Neutral", "match": "none",
                  "meaning": "Price, OI, CVD and funding don't line up with any row right now."}
    signal.pop("need", None)
    # liquidation map from the positions we can see: $1M+ accounts, pump.fun and fomo traders, and your tracked wallets
    pos = []
    with mx_lock:
        for a, ps in whales["pos"].items():
            p = ps.get(c)
            if p:
                pos.append((p[0], p[1], p[2], True))
        for a, ps in app_pos.items():
            p = ps.get(c)
            if p and a not in whales["pos"] and a not in wallets:
                pos.append((p[0], p[1], p[2], app_val.get(a, 0) >= WHALE_MIN))
    with lock:
        tracked = [(a, s) for a, s in snapshots.items() if a in wallets]
    t_long = t_short = 0.0
    for a, s in tracked:
        p = (s.get("positions") or {}).get(c)
        if not p:
            continue
        sgn = 1 if p["side"] == "LONG" else -1
        pos.append((sgn, p["value"], p.get("liq"), (s.get("value") or 0) >= WHALE_MIN))
        t_long += p["value"] if sgn > 0 else 0
        t_short += p["value"] if sgn < 0 else 0
    buckets = {}
    for sgn, val, liq, _ in pos:
        if not liq or not px:
            continue
        pct = (liq / px - 1) * 100
        if abs(pct) > 30:
            continue
        b = buckets.setdefault(round(pct / 0.25), [0.0, 0.0])
        b[0 if sgn > 0 else 1] += val
    liq = [[k * 0.25, round(v[0]), round(v[1])] for k, v in sorted(buckets.items())]
    def magnet(side, lo, hi):        # biggest 0.5%-wide cluster of long (below) or short (above) liquidations
        agg = {}
        for pct, lv, sv in liq:
            if lo <= pct <= hi:
                agg[round(pct * 2) / 2] = agg.get(round(pct * 2) / 2, 0) + (lv if side == "long" else sv)
        if not agg:
            return None
        k = max(agg, key=agg.get)
        floor = max(250_000, 0.0002 * (m.get("oi") or 0))          # too small to pull price anywhere
        return {"pct": k, "px": px * (1 + k / 100), "usd": round(agg[k])} if agg[k] >= floor else None
    below, above = magnet("long", -10, 0), magnet("short", 0, 10)
    w_long = sum(v for s_, v, _, wh in pos if wh and s_ > 0)
    w_short = sum(v for s_, v, _, wh in pos if wh and s_ < 0)
    w_n = sum(1 for _, _, _, wh in pos if wh)
    # votes: matrix, liquidation magnet, whales (the tiebreaker)
    v_mx = signal["lean"] if signal["match"] in ("full", "partial") else 0
    v_mag = 0
    if above or below:
        v_mag = 1 if (above or {}).get("usd", 0) > (below or {}).get("usd", 0) else -1
    gross = w_long + w_short
    # whales only vote with at least 5 positions and a clear (10%+) lean one way
    v_wh = 0 if w_n < 5 or not gross or abs(w_long - w_short) < 0.1 * gross else (1 if w_long > w_short else -1)
    if v_mx and v_mx == v_mag:
        lean, why = v_mx, "matrix and liquidation magnet agree"
    elif v_wh and (v_mx != v_mag or not v_mx):
        lean, why = v_wh, "whales break the tie"
    else:
        lean, why = v_mx or v_mag, "matrix" if v_mx else "liquidation magnet" if v_mag else "no lean"
    return {"coin": c, "px": px, "chg24": m.get("chg"), "oiUsd": m.get("oi"), "maxLev": m.get("maxLev"),
            "price": {"chg": p_chg, "dir": p_dir, "series": _thin([[round(t), v] for t, v in p_series])},
            "oi": {"chg": oi_chg, "dir": oi_dir, "high": oih, "coverMin": round(h_cover), "spanH": round(full_span, 1),
                   "series": _thin([[h[0], h[2]] for h in h_win])},
            "cvd": {"value": cvd, "vol": vol, "buy": buy, "sell": sell, "dir": cvd_dir, "coverMin": round(f_cover),
                    "series": _thin(cvd_series)},
            "funding": {"now": f_now, "start": f0, "level": f_lvl, "trend": f_tr},
            "signal": signal, "have": have,
            "liq": {"buckets": liq, "above": above, "below": below, "positions": len(pos),
                    "seenUsd": round(sum(v for _, v, _, _ in pos))},
            "whales": {"long": w_long, "short": w_short, "n": w_n},
            "tracked": {"long": t_long, "short": t_short},
            "votes": {"matrix": v_mx, "magnet": v_mag, "whales": v_wh, "lean": lean, "why": why}}


def matrix_view(win):
    win = win if win in MX_TH else 240
    mkt = {r["coin"]: r for r in all_markets()}
    coins = list(mx["coins"])
    out = []
    for c in coins:
        try:
            out.append(mx_coin(c, win, mkt))
        except Exception as e:
            out.append({"coin": c, "error": str(e)[:150]})
    return {"window": win, "coins": coins, "rows": out,
            "table": [{k: r[k] for k in ("id", "name", "need", "lean", "leanText", "meaning")} for r in MX_ROWS],
            "whaleScan": {"done": whales["done"], "total": whales["total"], "sweepDone": whales["sweepDone"],
                          "accounts": len(whales["pos"])},
            "appScan": {"total": app_sweep["total"], "read": app_sweep["read"], "accounts": len(app_pos)},
            "feed": {"live": mx["wsLive"], "error": mx["wsError"]}, "now": time.time()}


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
                                                 "sound_long", "sound_short", "sound_volume", "voice_alerts")},
                "voice": voice_ready(),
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
        if url.path == "/api/find-position":
            return self.send(200, find_position(q))
        m = re.fullmatch(r"/fomo-card/(profile|perp-position)/([A-Za-z0-9_-]{1,64})", url.path)
        if m:                                         # fomo's public share cards, fetched here so the page can crop the picture
            try:
                req = urllib.request.Request(f"https://image-renderer.fomo.cloud/og/{m[1]}/{m[2]}/card.png",
                                             headers={"User-Agent": "PerpDesk"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return self.send(200, r.read(), "image/png", cache="max-age=600")
            except Exception:
                return self.send(404, {"error": "No fomo card for that."})
        if url.path in ("/apps/pump.png", "/apps/fomo.png"):      # pump.fun / fomo logos for their labels
            return self.send(200, (HERE / "assets" / ("app-" + url.path[6:])).read_bytes(), "image/png", cache="max-age=86400")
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
        if url.path == "/api/ourbit-map":
            return self.send(200, {"map": ourbit_map()})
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
        if url.path == "/api/wallet-page":
            addr = q.get("address", "").lower()
            if not ADDR_RE.fullmatch(addr):
                return self.send(400, {"error": "That isn't a valid wallet address."})
            try:
                return self.send(200, wallet_page(addr))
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
            # newest first: their latest 2000 fills, then older pages back to `start` if those don't reach it (Hyperliquid
            # sends 2000 per call), so busy wallets' recent trades are never cut off
            try:
                start, coin = int(float(q["start"])), q.get("coin")
                user = q.get("address", "").lower()
                fills = post({"type": "userFills", "user": user})
                if len(fills) >= 2000 and fills[-1]["time"] > start:
                    stop, s0 = fills[-1]["time"] - 1, start
                    for _ in range(4):
                        page = post({"type": "userFillsByTime", "user": user, "startTime": s0, "endTime": stop})
                        fills += page
                        if len(page) < 2000:
                            break
                        s0 = page[-1]["time"] + 1
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
            seen = set()
            out = [f for f in fills if f.get("coin") == coin and f["time"] >= start
                   and not (f.get("tid") in seen or seen.add(f.get("tid")))]
            return self.send(200, sorted(out, key=lambda f: f["time"]))
        if url.path == "/api/avatar-catalog":
            try:
                return self.send(200, avatar_catalog(refresh=q.get("refresh") == "1"))
            except Exception as e:
                return self.send(502, {"error": "Couldn't load the picture catalog: " + str(e)[:150]})
        if url.path == "/api/leaderboard":
            return self.send(200, leaderboard_query(q))
        if url.path == "/api/app-traders":
            return self.send(200, app_traders_query(q))
        if url.path == "/api/app-tags":                 # every pump.fun / fomo trader ever seen (for Order Flow's labels)
            by_app = {info["name"]: list(alltime_index.get(app) or (app_views.get((app, 7)) or {}).get("users", {}))
                      for app, info in APPS.items()}
            return self.send(200, {"apps": by_app, "ready": all(a in alltime_index and a not in app_hist for a in APPS)})
        if url.path == "/api/matrix":
            try:
                return self.send(200, matrix_view(int(q.get("window") or 240)))
            except Exception as e:
                return self.send(502, {"error": str(e)[:200]})
        if url.path == "/api/trade":
            trade_begin()
            who = trade_who(self)
            gate = trade_gate(self, write=False)
            if gate and gate[2] == "host":
                return self.send(gate[0], {"error": gate[1]})
            if gate:            # another device that may not trade: say why, show nothing about the account
                return self.send(200, {"remote": True, "locked": gate[2], "message": gate[1], "device": who["device"]})
            try:
                out = trade_account(q.get("coin", ""))
            except Exception as e:
                return self.send(502, {"error": str(e), "net": trade_net()})
            out["remoteTrading"] = trade_remote_view(who)
            out["remote"] = who["remote"]
            return self.send(200, out)
        if url.path == "/api/voice":                # an alert read out loud (MP3), made by ElevenLabs
            cfg = load_config()
            if q.get("test"):
                text = "Perp Desk voice alerts are on. Whale Joe opened a 2.3 million dollar BTC long at 20x."
            else:
                with lock:
                    ev = next((e for e in reversed(events) if str(e.get("id")) == q.get("id", "")), None)
                if not ev or ev.get("kind") not in VOICE_KINDS:
                    return self.send(404, {"error": "No new position with that id."})
                text = voice_text(ev)
            try:
                return self.send(200, voice_audio(text, cfg.get("voice_id") or DEFAULTS["voice_id"]), "audio/mpeg",
                                 cache="private, max-age=86400")
            except RuntimeError as e:
                return self.send(503, {"error": str(e)})
            except Exception as e:
                return self.send(502, {"error": "Couldn't reach ElevenLabs: " + str(e)[:200]})
        if url.path == "/api/update":
            return self.send(200, update_status())
        if url.path == "/api/info":
            return self.send(200, {"localUrl": f"http://localhost:{PORT}", "remoteUrl": tailnet_url()})
        if url.path == "/api/export":
            return self.send(200, "\n".join(f"{a} {l}" for a, l in wallets.items()).encode(), "text/plain; charset=utf-8")
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        b = self.body()
        if path == "/api/matrix/coins":                     # the coin list is shared by every device
            known = {r["coin"] for r in all_markets()}
            coins = []
            for c in b.get("coins") or []:
                if isinstance(c, str) and c in known and c not in coins:
                    coins.append(c)
            coins = coins[:MX_MAX_COINS]
            with mx_lock:
                for c in [c for c in mx["coins"] if c not in coins]:      # removed: drop its readings
                    for k in ("hist", "flow", "histSince", "flowSince"):
                        mx[k].pop(c, None)
                mx["coins"] = coins
            mx_save()
            return self.send(200, {"ok": True, "coins": coins})
        if path == "/api/wallets/avatar-from-catalog":     # downloads, so not under the lock
            addr = (b.get("address") or "").lower()
            if addr not in wallets or not ADDR_RE.fullmatch(addr):
                return self.send(404, {"error": "Unknown wallet."})
            try:
                save_avatar_from_catalog(addr, str(b.get("id") or ""))
            except Exception as e:
                return self.send(400, {"error": str(e)[:200]})
            return self.send(200, {"ok": True})
        if path.startswith("/api/trade/"):          # not under the lock: orders wait on Hyperliquid
            gate = trade_gate(self, write=True)
            trade_begin()
            who, act = trade_who(self), path[len("/api/trade/"):]
            if gate:
                if who["remote"] and gate[2] in ("login", "off") and act != "remote":
                    trade_log(who, act, trade_detail(act, b), False, "refused: " + gate[1])
                return self.send(gate[0], {"error": gate[1], "locked": gate[2]})
            if act not in ("setup", "forget", "order", "close", "cancel", "leverage", "remote", "network"):
                return self.send(404, {"error": "not found"})
            detail = trade_detail(act, b)
            cap = float(load_config().get("trade_remote_max_usd") or 0) if who["remote"] else 0
            try:
                if act == "setup":
                    res = trade_setup(b)
                elif act == "forget":
                    tnet()["file"].unlink(missing_ok=True)
                    res = {"ok": True}
                elif act == "network":
                    res = trade_network_set(b, who)
                elif act == "order":
                    res = trade_order(b, cap=cap)
                elif act == "close":
                    res = trade_close(str(b.get("coin") or ""), float(b.get("slippage") or 3))
                elif act == "cancel":
                    res = trade_cancel(str(b.get("coin") or ""), b.get("oid"))
                elif act == "remote":
                    res = trade_remote_set(b, who)
                else:
                    a = trade_asset(str(b.get("coin") or ""))
                    lev = max(1, min(int(b.get("leverage") or 1), a["maxLev"]))
                    trade_send({"type": "updateLeverage", "asset": a["asset"], "isCross": bool(b.get("cross", True)) and not a["onlyIsolated"], "leverage": lev})
                    res = {"ok": True, "leverage": lev}
            except (RuntimeError, ValueError, OSError) as e:
                trade_log(who, act, detail, False, e)
                return self.send(400, {"error": str(e)})
            except Exception as e:
                trade_log(who, act, detail, False, e)
                return self.send(502, {"error": "Couldn't reach Hyperliquid: " + str(e)})
            errs = [s["error"] for s in res.get("statuses") or [] if s.get("error")] if isinstance(res, dict) else []
            trade_log(who, act, detail, not errs, "; ".join(errs))
            return self.send(200, res)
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
                if "voice_alerts" in b:
                    cfg["voice_alerts"] = bool(b["voice_alerts"])
                if "voice_id" in b and VOICE_ID_RE.fullmatch(str(b["voice_id"])):
                    cfg["voice_id"] = str(b["voice_id"])
                save_config(cfg)
                return self.send(200, {"ok": True})
            if path == "/api/shutdown":
                # only from this PC (requests through Tailscale carry these headers)
                if self.headers.get("Tailscale-User-Login") or self.headers.get("X-Forwarded-For"):
                    return self.send(403, {"error": "Stop Perp Desk from the PC it runs on."})
                def bye():
                    try:
                        mx_save()                   # keep the Matrix readings for next time
                    finally:
                        os._exit(0)
                threading.Timer(0.3, bye).start()
                return self.send(200, {"ok": True})
            if path in ("/api/update/check", "/api/update/apply", "/api/update/token"):
                if self.headers.get("Tailscale-User-Login") or self.headers.get("X-Forwarded-For"):
                    return self.send(403, {"error": "Update Perp Desk from the computer it runs on."})
                if path == "/api/update/token":
                    cfg = load_config()
                    tok = str(b.get("token") or "").strip()
                    if tok and not re.fullmatch(r"[A-Za-z0-9_]{20,255}", tok):
                        return self.send(400, {"error": "That doesn't look like a GitHub token."})
                    cfg["github_token"] = tok
                    save_config(cfg)
                    threading.Thread(target=update_check, daemon=True).start()
                    return self.send(200, {"ok": True})
                if update_mode():
                    return self.send(400, {"error": "This copy runs from a git folder. Update it with git pull."})
                with upd_lock:
                    busy = upd["state"] != "idle"
                    if not busy and path == "/api/update/apply":
                        upd.update(state="updating", error="", note="Starting…")
                if busy:
                    return self.send(409, {"error": "An update is already running."})
                if path == "/api/update/check":
                    update_check()
                    return self.send(200, update_status())
                threading.Thread(target=update_apply, daemon=True).start()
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


# ---------- Hyperliquid order signing (standard library only) ----------
# Hyperliquid signs every exchange action with an Ethereum key: the action is msgpack-encoded and hashed with
# keccak-256, wrapped in an EIP-712 "Agent" message and signed with secp256k1. Python has none of these built in,
# so here are small, plain implementations. They only ever sign; the key never leaves this computer.
_KECCAK_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
    0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
    0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_KECCAK_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M64 = (1 << 64) - 1


def _keccak_f(a):
    for rc in _KECCAK_RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ (((c[(x + 1) % 5] << 1) | (c[(x + 1) % 5] >> 63)) & _M64) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                r = _KECCAK_ROT[x][y]
                b[y][(2 * x + 3 * y) % 5] = ((a[x][y] << r) | (a[x][y] >> (64 - r))) & _M64 if r else a[x][y]
        a = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak256(data):
    """Ethereum's keccak-256 (the original Keccak padding, not the SHA3-256 in hashlib)."""
    rate = 136
    data = bytes(data) + b"\x01"
    data += b"\x00" * (-len(data) % rate)
    data = data[:-1] + bytes([data[-1] | 0x80])
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(data), rate):
        block = data[off:off + rate]
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _keccak_f(a)
    out = b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out


# secp256k1
_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _ec_add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % _P == 0:
        return None
    if p == q:
        lam = 3 * p[0] * p[0] * pow(2 * p[1], -1, _P) % _P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (lam * lam - p[0] - q[0]) % _P
    return x, (lam * (p[0] - x) - p[1]) % _P


def _ec_mul(k, p=_G):
    r = None
    while k:
        if k & 1:
            r = _ec_add(r, p)
        p = _ec_add(p, p)
        k >>= 1
    return r


def key_from_hex(key):
    key = str(key or "").strip().lower()
    key = key[2:] if key.startswith("0x") else key
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("That isn't a private key: it should be 64 hex characters, with or without 0x.")
    k = int(key, 16)
    if not 0 < k < _N:
        raise ValueError("That isn't a valid private key.")
    return k


def address_of(k):
    pub = _ec_mul(k)
    return "0x" + keccak256(pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big"))[-20:].hex()


def _rfc6979_k(k, digest):
    x, h = k.to_bytes(32, "big"), digest
    v, kk = b"\x01" * 32, b"\x00" * 32
    kk = hmac.new(kk, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(kk, v, hashlib.sha256).digest()
    kk = hmac.new(kk, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(kk, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(kk, v, hashlib.sha256).digest()
        t = int.from_bytes(v, "big")
        if 0 < t < _N:
            return t
        kk = hmac.new(kk, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(kk, v, hashlib.sha256).digest()


def ec_sign(k, digest):
    """Deterministic (RFC 6979) secp256k1 signature with Ethereum's low-s rule: r, s, v (27 or 28)."""
    z = int.from_bytes(digest, "big")
    while True:
        nonce = _rfc6979_k(k, digest)
        pt = _ec_mul(nonce)
        r = pt[0] % _N
        if not r:
            continue
        s = pow(nonce, -1, _N) * (z + r * k) % _N
        if not s:
            continue
        rec = (pt[1] & 1) | (2 if pt[0] >= _N else 0)
        if s > _N // 2:
            s, rec = _N - s, rec ^ 1
        return r, s, 27 + (rec & 1)


def msgpack(o):
    """The msgpack bytes Hyperliquid hashes (same choices as the msgpack package's packb)."""
    if o is None:
        return b"\xc0"
    if o is True:
        return b"\xc3"
    if o is False:
        return b"\xc2"
    if isinstance(o, int):
        if 0 <= o < 128:
            return bytes([o])
        if -32 <= o < 0:
            return (o & 0xFF).to_bytes(1, "big")
        if o >= 0:
            for tag, n in ((0xCC, 1), (0xCD, 2), (0xCE, 4), (0xCF, 8)):
                if o < 1 << (8 * n):
                    return bytes([tag]) + o.to_bytes(n, "big")
        for tag, n in ((0xD0, 1), (0xD1, 2), (0xD2, 4), (0xD3, 8)):
            if o >= -(1 << (8 * n - 1)):
                return bytes([tag]) + o.to_bytes(n, "big", signed=True)
        raise ValueError("int too big")
    if isinstance(o, str):
        b = o.encode("utf-8")
        n = len(b)
        head = bytes([0xA0 | n]) if n < 32 else b"\xd9" + bytes([n]) if n < 256 else b"\xda" + n.to_bytes(2, "big") \
            if n < 65536 else b"\xdb" + n.to_bytes(4, "big")
        return head + b
    if isinstance(o, (list, tuple)):
        n = len(o)
        head = bytes([0x90 | n]) if n < 16 else b"\xdc" + n.to_bytes(2, "big") if n < 65536 else b"\xdd" + n.to_bytes(4, "big")
        return head + b"".join(msgpack(x) for x in o)
    if isinstance(o, dict):
        n = len(o)
        head = bytes([0x80 | n]) if n < 16 else b"\xde" + n.to_bytes(2, "big") if n < 65536 else b"\xdf" + n.to_bytes(4, "big")
        return head + b"".join(msgpack(k) + msgpack(v) for k, v in o.items())
    raise TypeError("can't msgpack " + type(o).__name__)


_EIP712_DOMAIN = keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
_AGENT_TYPE = keccak256(b"Agent(string source,bytes32 connectionId)")
_HL_DOMAIN = keccak256(_EIP712_DOMAIN + keccak256(b"Exchange") + keccak256(b"1") + (1337).to_bytes(32, "big") + b"\x00" * 32)


def sign_l1_action(k, action, nonce, mainnet=True, vault=None, expires_after=None):
    data = msgpack(action) + nonce.to_bytes(8, "big")
    data += b"\x00" if vault is None else b"\x01" + bytes.fromhex(vault[2:])
    if expires_after is not None:
        data += b"\x00" + expires_after.to_bytes(8, "big")
    connection = keccak256(data)
    msg = keccak256(_AGENT_TYPE + keccak256(b"a" if mainnet else b"b") + connection)
    r, s, v = ec_sign(k, keccak256(b"\x19\x01" + _HL_DOMAIN + msg))
    return {"r": hex(r), "s": hex(s), "v": v}


def float_to_wire(x):
    rounded = f"{x:.8f}"
    if abs(float(rounded) - x) >= 1e-12:
        raise ValueError(f"{x} has too many decimals")
    if rounded == "-0":
        rounded = "0"
    return f"{decimal.Decimal(rounded).normalize():f}"


# ---------- Trade tab: your own Hyperliquid orders, signed here with an API wallet ----------
# You make an API wallet on Hyperliquid (app.hyperliquid.xyz/API). It can place and cancel orders for your account
# but can't withdraw. Its key is kept in trade.json next to wallets.txt (on Windows encrypted for your Windows user
# with DPAPI), never sent to the page, and only used to sign orders sent to Hyperliquid. Trading only works from this
# computer, not from other devices on Tailscale.
EXCHANGE = "https://api.hyperliquid.xyz/exchange"
TRADE_FILE = PINGS / "trade.json"
trade_lock = threading.Lock()
_trade_nonce = [0]
_trade_assets = {}                  # network -> {"at", "map"}
_trade_fills = {"at": 0, "user": "", "net": "", "rows": []}

# Mainnet or testnet (Settings in the Trade tab, saved as trade_testnet). Testnet is Hyperliquid's practice exchange:
# its own servers, coin numbers, prices, accounts and API wallets (made at app.hyperliquid-testnet.xyz/API), and orders
# are signed with the testnet marker so they can never count on mainnet. Each network keeps its own API wallet file.
# Every trade request reads the network once at the start (trade_begin), so switching mid-order can't mix the two.
NETS = {
    "mainnet": {"info": API, "exchange": EXCHANGE, "file": TRADE_FILE, "app": "https://app.hyperliquid.xyz"},
    "testnet": {"info": "https://api.hyperliquid-testnet.xyz/info", "exchange": "https://api.hyperliquid-testnet.xyz/exchange",
                "file": PINGS / "trade-testnet.json", "app": "https://app.hyperliquid-testnet.xyz"},
}
_trade_req = threading.local()


def trade_begin():
    """Pin this request (thread) to the network that's selected right now."""
    _trade_req.net = "testnet" if load_config().get("trade_testnet") else "mainnet"
    return _trade_req.net


def trade_net():
    return getattr(_trade_req, "net", None) or ("testnet" if load_config().get("trade_testnet") else "mainnet")


def tnet():
    return NETS[trade_net()]


def tpost(body, timeout=20):
    """Hyperliquid's info API on the selected network."""
    return post(body, timeout=timeout, url=tnet()["info"])


def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    inp, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(inp), "Perp Desk API wallet" if protect else None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("Windows couldn't " + ("protect" if protect else "unlock") + " the API wallet key.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def trade_conf():
    return read_json(tnet()["file"], None) or {}


def trade_key():
    c = trade_conf()
    if not c.get("key"):
        raise RuntimeError("Set up your API wallet first.")
    raw = base64.b64decode(c["key"])
    if c.get("prot") == "dpapi":
        raw = _dpapi(raw, False)
    return key_from_hex(raw.decode())


def trade_save(account, key_hex, agent_name):
    k = key_from_hex(key_hex)
    raw = ("%064x" % k).encode()
    prot = "plain"
    if os.name == "nt":
        raw, prot = _dpapi(raw, True), "dpapi"
    PINGS.mkdir(parents=True, exist_ok=True)
    f = tnet()["file"]
    f.write_text(json.dumps({"account": account, "agent": address_of(k), "agentName": agent_name,
                                      "key": base64.b64encode(raw).decode(), "prot": prot, "at": time.time()}, indent=2), encoding="utf-8")
    if os.name != "nt":
        os.chmod(f, 0o600)


def _trade_dex_meta(net, name, offset):
    meta = post({"type": "meta", "dex": name} if name else {"type": "meta"}, url=NETS[net]["info"])
    m = {}
    for j, u in enumerate(meta.get("universe", [])):
        if u.get("isDelisted"):
            continue
        m[u["name"]] = {"asset": offset + j, "szd": int(u["szDecimals"]), "maxLev": int(u.get("maxLeverage") or 1),
                        "onlyIsolated": bool(u.get("onlyIsolated") or u.get("marginMode") in ("strictIsolated", "noCross")),
                        "dex": name}
    return m


def trade_assets(force=False, dex=""):
    """coin -> asset id, size decimals, max leverage and isolated-only (cached 10 minutes). The main perp dex is always
    loaded; a builder dex ("name:COIN" coins) only when one of its coins is asked for, since testnet has hundreds."""
    net = trade_net()
    cache = _trade_assets.setdefault(net, {"at": 0, "dexs": None, "map": {}, "loaded": set()})
    if force or time.time() - cache["at"] > 600:
        cache.update(at=time.time(), dexs=None, map={}, loaded=set())
    if "" not in cache["loaded"]:
        cache["map"].update(_trade_dex_meta(net, "", 0))
        cache["loaded"].add("")
    if dex and dex not in cache["loaded"]:
        if cache["dexs"] is None:
            cache["dexs"] = [None if not d else d.get("name", "") for d in (tpost({"type": "perpDexs"}) or [])]
        if dex in cache["dexs"][1:]:
            i = cache["dexs"].index(dex, 1)
            cache["map"].update(_trade_dex_meta(net, dex, 110000 + (i - 1) * 10000))
        cache["loaded"].add(dex)
    return cache["map"]


def trade_asset(coin):
    dex = coin.split(":", 1)[0] if ":" in coin else ""
    a = trade_assets(dex=dex).get(coin) or trade_assets(force=True, dex=dex).get(coin)
    if not a:
        raise RuntimeError(f"{coin} isn't a perp on Hyperliquid{' testnet' if trade_net() == 'testnet' else ''}.")
    return a


def round_size(sz, szd):
    q = decimal.Decimal(1).scaleb(-szd)
    return float(decimal.Decimal(str(sz)).quantize(q, rounding=decimal.ROUND_DOWN))


def round_px(px, szd):
    """Hyperliquid's price rule: at most 5 significant figures and 6 - size decimals (whole numbers always work)."""
    if px >= 100000:
        return float(round(px))
    return round(float(f"{px:.5g}"), max(0, 6 - szd))


def trade_mid(coin, dex):
    mids = tpost({"type": "allMids", "dex": dex} if dex else {"type": "allMids"})
    if coin not in mids:
        raise RuntimeError(f"No price for {coin} right now.")
    return float(mids[coin])


def trade_send(action):
    """Signs an action with the API wallet and sends it to Hyperliquid's exchange."""
    k = trade_key()
    with trade_lock:
        nonce = max(int(time.time() * 1000), _trade_nonce[0] + 1)
        _trade_nonce[0] = nonce
    net = trade_net()
    body = {"action": action, "nonce": nonce, "signature": sign_l1_action(k, action, nonce, mainnet=net == "mainnet"),
            "vaultAddress": None}
    req = urllib.request.Request(NETS[net]["exchange"], data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError("Hyperliquid answered " + str(e.code) + ": " + e.read().decode("utf-8", "replace")[:300])
    if res.get("status") != "ok":
        raise RuntimeError(str(res.get("response") or res)[:400])
    return res.get("response") or {}


def trade_statuses(resp):
    out = []
    for s in ((resp.get("data") or {}).get("statuses") or []):
        if isinstance(s, dict) and "error" in s:
            out.append({"error": s["error"]})
        elif isinstance(s, dict) and "filled" in s:
            f = s["filled"]
            out.append({"filled": True, "size": float(f["totalSz"]), "avgPx": float(f["avgPx"]), "oid": f.get("oid")})
        elif isinstance(s, dict) and "resting" in s:
            out.append({"resting": True, "oid": s["resting"].get("oid")})
        else:
            out.append({"note": str(s)})
    return out


def trade_order(b, cap=0):
    coin = str(b.get("coin") or "")
    a = trade_asset(coin)
    buy = b.get("side") == "buy"
    size = round_size(float(b.get("size") or 0), a["szd"])
    if size <= 0:
        raise RuntimeError("The size rounds to 0. Use a bigger size.")
    reduce = bool(b.get("reduceOnly"))
    if b.get("type") == "limit":
        px = round_px(float(b.get("price") or 0), a["szd"])
        if px <= 0:
            raise RuntimeError("Enter a limit price.")
        tif = b.get("tif") if b.get("tif") in ("Gtc", "Ioc", "Alo") else "Gtc"
        ref = px
    else:
        slip = min(max(float(b.get("slippage") or 3), 0.1), 10) / 100
        ref = trade_mid(coin, a["dex"])
        px, tif = round_px(ref * (1 + slip) if buy else ref * (1 - slip), a["szd"]), "Ioc"
    if cap and not reduce and size * ref > cap:     # checked before anything is sent, leverage included
        raise RuntimeError(f"Orders from other devices are limited to {money(cap)} (this one is {money(size * ref)}). "
                           "Change the limit on the PC Perp Desk runs on.")
    if b.get("leverage"):
        lev = max(1, min(int(b["leverage"]), a["maxLev"]))
        cross = bool(b.get("cross", True)) and not a["onlyIsolated"]
        trade_send({"type": "updateLeverage", "asset": a["asset"], "isCross": cross, "leverage": lev})
    orders = [{"a": a["asset"], "b": buy, "p": float_to_wire(px), "s": float_to_wire(size), "r": reduce, "t": {"limit": {"tif": tif}}}]
    for kind in ("tp", "sl"):          # take profit / stop loss: market orders that close the position when hit
        trig = float(b.get(kind) or 0)
        if trig > 0:
            trig = round_px(trig, a["szd"])
            worst = round_px(trig * (0.9 if buy else 1.1), a["szd"])
            orders.append({"a": a["asset"], "b": not buy, "p": float_to_wire(worst), "s": float_to_wire(size), "r": True,
                           "t": {"trigger": {"isMarket": True, "triggerPx": float_to_wire(trig), "tpsl": kind}}})
    resp = trade_send({"type": "order", "orders": orders, "grouping": "normalTpsl" if len(orders) > 1 else "na"})
    return {"ok": True, "statuses": trade_statuses(resp), "size": size, "px": px}


def trade_account(coin=""):
    c = trade_conf()
    user = c.get("account")
    if not user:
        return {"setup": False, "net": trade_net(), "netApp": tnet()["app"]}
    dex = coin.split(":", 1)[0] if coin and ":" in coin else ""
    st = tpost({"type": "clearinghouseState", "user": user})
    dst = tpost({"type": "clearinghouseState", "user": user, "dex": dex}) if dex else None
    orders = tpost({"type": "frontendOpenOrders", "user": user})
    if dex:
        orders = orders + tpost({"type": "frontendOpenOrders", "user": user, "dex": dex})
    if time.time() - _trade_fills["at"] > 30 or _trade_fills["user"] != user or _trade_fills["net"] != trade_net():
        _trade_fills.update(at=time.time(), user=user, net=trade_net(), rows=tpost({"type": "userFills", "user": user})[:30])
    fills = _trade_fills["rows"]
    pos = []
    for s in (st, dst):
        for ap in (s or {}).get("assetPositions", []):
            p = ap["position"]
            sz = float(p["szi"])
            if sz:
                pos.append({"coin": p["coin"], "side": "LONG" if sz > 0 else "SHORT", "size": abs(sz),
                            "value": abs(float(p["positionValue"])), "entry": float(p["entryPx"] or 0),
                            "upnl": float(p.get("unrealizedPnl") or 0), "roe": float(p.get("returnOnEquity") or 0),
                            "lev": (p.get("leverage") or {}).get("value"), "cross": (p.get("leverage") or {}).get("type") == "cross",
                            "liq": float(p["liquidationPx"]) if p.get("liquidationPx") else None,
                            "margin": float(p.get("marginUsed") or 0)})
    ms = st.get("marginSummary") or {}
    out = {"setup": True, "net": trade_net(), "netApp": tnet()["app"], "account": user, "agent": c.get("agent"), "agentName": c.get("agentName"),
           "value": float(ms.get("accountValue") or 0), "marginUsed": float(ms.get("totalMarginUsed") or 0),
           "withdrawable": float(st.get("withdrawable") or 0), "positions": pos,
           "orders": [{"coin": o["coin"], "oid": o["oid"], "side": "buy" if o["side"] == "B" else "sell", "size": float(o["sz"]),
                       "px": float(o["limitPx"]), "type": o.get("orderType"), "trigger": o.get("triggerPx") if o.get("isTrigger") else None,
                       "reduce": o.get("reduceOnly"), "time": o.get("timestamp")} for o in orders],
           "fills": [{"coin": f["coin"], "dir": f.get("dir"), "px": float(f["px"]), "size": float(f["sz"]),
                      "pnl": float(f.get("closedPnl") or 0), "fee": float(f.get("fee") or 0), "time": f["time"]} for f in fills]}
    if dst:
        dm = dst.get("marginSummary") or {}
        out["dex"] = {"name": dex, "value": float(dm.get("accountValue") or 0), "withdrawable": float(dst.get("withdrawable") or 0)}
    if coin:
        a = trade_asset(coin)
        try:
            ad = tpost({"type": "activeAssetData", "user": user, "coin": coin})
            lev = ad.get("leverage") or {}
            out["asset"] = {"lev": lev.get("value"), "cross": lev.get("type") != "isolated",
                            "available": [float(x) for x in ad.get("availableToTrade") or []], "mark": float(ad.get("markPx") or 0)}
        except Exception:
            out["asset"] = {}
        out["asset"].update(szd=a["szd"], maxLev=a["maxLev"], onlyIsolated=a["onlyIsolated"], dex=a["dex"])
    if trade_net() == "testnet":           # the page's coin list and prices are mainnet's: send testnet's own
        out["coins"] = sorted(trade_assets())
    return out


def trade_setup(b):
    account = str(b.get("account") or "").strip().lower()
    if not ADDR_RE.fullmatch(account):
        raise RuntimeError("Enter your Hyperliquid account address (0x… 42 characters): the one you trade from, not the API wallet.")
    k = key_from_hex(b.get("key"))
    agent = address_of(k)
    if agent == account:
        raise RuntimeError("That's your main wallet's key. Use an API wallet's key instead: it can trade but can't withdraw.")
    agents = tpost({"type": "extraAgents", "user": account}) or []
    match = next((x for x in agents if str(x.get("address", "")).lower() == agent), None)
    if not match:
        raise RuntimeError(f"Hyperliquid doesn't list API wallet {agent[:6]}…{agent[-4:]} for that account. Authorize it on "
                           f"{tnet()['app'].split('//')[1]}/API first (or check it hasn't expired).")
    trade_save(account, "%064x" % k, match.get("name") or "")
    return {"ok": True, "agent": agent, "name": match.get("name") or "", "validUntil": match.get("validUntil")}


def trade_close(coin, slippage=3):
    a = trade_asset(coin)
    user = trade_conf().get("account")
    st = tpost({"type": "clearinghouseState", "user": user, "dex": a["dex"]} if a["dex"] else {"type": "clearinghouseState", "user": user})
    szi = next((float(x["position"]["szi"]) for x in st.get("assetPositions", []) if x["position"]["coin"] == coin), 0)
    if not szi:
        raise RuntimeError(f"You have no {coin} position.")
    return trade_order({"coin": coin, "side": "sell" if szi > 0 else "buy", "size": abs(szi), "type": "market",
                        "reduceOnly": True, "slippage": slippage})


def trade_cancel(coin, oid):
    resp = trade_send({"type": "cancel", "cancels": [{"a": trade_asset(coin)["asset"], "o": int(oid)}]})
    st = trade_statuses(resp)
    if st and st[0].get("error"):
        raise RuntimeError(st[0]["error"])
    return {"ok": True}


# ---------- Trade from other devices (through Tailscale), with safeguards ----------
# Off until you turn it on from the PC Perp Desk runs on. When it's on, only devices signed in to the same Tailscale
# account as that PC can trade (tagged devices and Funnel visitors carry no login, so they never can), orders can be
# capped at a dollar amount, every trade action is logged (and sent to Telegram when it comes from another device),
# and any device can turn it back off, but only the PC can turn it on. Every trade request, local or not, also has to
# come from Perp Desk's own page: a custom header (which makes browsers ask first, and Perp Desk never says yes to
# other sites) plus Host / Origin checks, so a web page open in your browser can't send orders to Perp Desk.
TRADE_LOG = DATA / "trade-log.jsonl"
_trade_log_lock = threading.Lock()
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_remote(h):
    """True for requests that came through `tailscale serve` (it adds these headers; Perp Desk only listens on 127.0.0.1)."""
    return bool(h.headers.get("Tailscale-User-Login") or h.headers.get("X-Forwarded-For"))


def _host_only(v):
    v = (v or "").strip().lower()
    if v.startswith("["):                       # [::1]:8787
        return v[1:v.find("]")] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def trade_who(h):
    """Who is asking: {'remote': bool, 'login', 'device', 'ip'}."""
    if not is_remote(h):
        return {"remote": False, "login": "", "device": "this PC", "ip": "127.0.0.1"}
    ip = (h.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()     # the last hop is the one tailscale serve added
    peers = ts_info()["peers"]
    if ip and ip not in peers:
        peers = ts_info(max_age=30)["peers"]        # a device that joined after the last look
    return {"remote": True, "login": (h.headers.get("Tailscale-User-Login") or "").strip().lower(),
            "device": peers.get(ip) or ip or "unknown device", "ip": ip}


def trade_gate(h, write):
    """None when this request may use the Trade tab, else (status, message, reason)."""
    host = _host_only(h.headers.get("Host"))
    remote = is_remote(h)
    ts = ts_info() if remote or host not in LOCAL_HOSTS else None
    if ts is not None and remote and not ts["owner"]:
        ts = ts_info(max_age=30)                    # Tailscale may have started after Perp Desk
    if host not in LOCAL_HOSTS and not (ts and host in ts["names"]):
        return 403, "Perp Desk doesn't trade for that address.", "host"
    if remote and host in LOCAL_HOSTS:
        return 403, "Perp Desk doesn't trade for that address.", "host"
    if write:
        if h.headers.get("X-Perp-Desk") != "1":
            return 403, "Trade requests have to come from Perp Desk's own page.", "origin"
        origin = (h.headers.get("Origin") or "").strip().lower()
        if origin and origin != "null" and _host_only(origin.split("://", 1)[-1]) != host:
            return 403, "Trade requests have to come from Perp Desk's own page.", "origin"
        if h.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return 403, "Trade requests have to come from Perp Desk's own page.", "origin"
    if not remote:
        return None
    cfg = load_config()
    who = (h.headers.get("Tailscale-User-Login") or "").strip().lower()
    if not who or not ts["owner"] or who != ts["owner"]:
        return 403, ("Only devices signed in to the same Tailscale account as the PC Perp Desk runs on can trade"
                     + (f" ({ts['owner']})." if ts["owner"] else ".")), "login"
    if not cfg.get("trade_remote"):
        return 403, "Trading from other devices is off. Turn it on in the Trade tab on the PC Perp Desk runs on.", "off"
    return None


def trade_log(who, action, detail, ok, error=""):
    row = {"t": time.time(), "net": trade_net(), "remote": who["remote"], "login": who["login"], "device": who["device"], "ip": who["ip"],
           "action": action, "detail": detail, "ok": ok, "error": str(error)[:300]}
    with _trade_log_lock:
        try:
            with TRADE_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            if TRADE_LOG.stat().st_size > 2_000_000:        # keep the newest ~half when it gets big
                lines = TRADE_LOG.read_text(encoding="utf-8").splitlines()
                TRADE_LOG.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        except OSError:
            pass
    if who["remote"]:
        text = (f"Perp Desk: {action} from {who['device']} ({who['login'] or 'no login'}) — {detail}"
                + ("" if ok else f" — FAILED: {str(error)[:200]}"))
        threading.Thread(target=telegram, args=(load_config(), text), daemon=True).start()
        try:                                        # and on the PC itself, so whoever's there sees it too
            windows_toast(f"Perp Desk: trade from {who['device']}", detail + ("" if ok else " (refused or failed)"))
        except Exception:
            pass


def trade_log_rows(n=15):
    try:
        lines = TRADE_LOG.read_text(encoding="utf-8").splitlines()[-n:]
    except OSError:
        return []
    out = []
    for l in reversed(lines):
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def trade_detail(path, b):
    """A one-line description of a trade request, for the log (never fails, whatever the request holds)."""
    try:
        d = _trade_detail(path, b)
        return ("[testnet] " + d) if trade_net() == "testnet" and path != "network" else d
    except Exception:
        return path


def _trade_detail(path, b):
    coin = str(b.get("coin") or "")
    if path == "order":
        what = f"{'Long' if b.get('side') == 'buy' else 'Short'} {b.get('size')} {coin} " + \
               (f"limit {b.get('price')}" if b.get("type") == "limit" else "market")
        extra = [f"{k} {b.get(k)}" for k in ("tp", "sl", "leverage") if b.get(k)] + (["reduce only"] if b.get("reduceOnly") else [])
        return what + (" (" + ", ".join(extra) + ")" if extra else "")
    if path == "close":
        return f"close {coin}"
    if path == "cancel":
        return f"cancel {coin} order {b.get('oid')}"
    if path == "leverage":
        return f"{coin} leverage {b.get('leverage')}x {'cross' if b.get('cross', True) else 'isolated'}"
    if path == "setup":
        return "connect API wallet for " + str(b.get("account") or "")[:42]
    if path == "network":
        return "switch trading to " + ("TESTNET" if b.get("testnet") else "MAINNET")
    if path == "remote":
        parts = []
        if "enabled" in b:
            parts.append(("turn ON" if b.get("enabled") else "turn OFF") + " trading from other devices")
        if "maxUsd" in b:
            cap = float(b.get("maxUsd") or 0)
            parts.append(f"order limit {money(cap)}" if cap > 0 else "no order limit")
        return ", ".join(parts) or "remote trading settings"
    return path


def trade_remote_view(who):
    """What the page shows about trading from other devices."""
    cfg, ts = load_config(), ts_info()
    return {"enabled": bool(cfg.get("trade_remote")), "maxUsd": float(cfg.get("trade_remote_max_usd") or 0),
            "owner": ts["owner"], "tailscale": bool(ts["url"]), "here": who["device"], "remote": who["remote"],
            "log": trade_log_rows()}


def trade_network_set(b, who):
    """Mainnet or testnet. Only the computer Perp Desk runs on can switch."""
    if who["remote"]:
        raise RuntimeError("Switch between mainnet and testnet on the computer Perp Desk runs on.")
    cfg = load_config()
    cfg["trade_testnet"] = bool(b.get("testnet"))
    save_config(cfg)
    net = trade_begin()
    return {"ok": True, "net": net, "setup": bool(trade_conf().get("account"))}


def trade_remote_set(b, who):
    cfg = load_config()
    if "enabled" in b:
        on = bool(b["enabled"])
        if on and who["remote"]:
            raise RuntimeError("Trading from other devices can only be turned on from the PC Perp Desk runs on.")
        cfg["trade_remote"] = on
    if "maxUsd" in b:
        if who["remote"]:
            raise RuntimeError("The order limit can only be changed on the PC Perp Desk runs on.")
        cfg["trade_remote_max_usd"] = max(0.0, float(b.get("maxUsd") or 0))
    save_config(cfg)
    return {"ok": True, "remoteTrading": trade_remote_view(who)}


# ---------- updates: bring this copy up to date with the main branch on GitHub ----------
# Only Perp Desk's own files change (server.py, the pages, assets/, mac/). Wallets, settings and data are never touched,
# and assets/coin-groups.json is yours to edit, so it's kept too. The files an update replaces are backed up first in
# data/update-backup/. A private repository needs a GitHub token with read access to it (Settings, Updates).
UPDATE_REPO = "ctrlaltpnl/PerpDesk"
UPDATE_BRANCH = "main"
UPDATE_FILES = ("server.py", "index.html", "chart.html")
UPDATE_DIRS = ("assets/", "mac/")
UPDATE_KEEP = {"assets/coin-groups.json"}
UPDATE_TEXT = (".py", ".html", ".js", ".json", ".css", ".cs", ".sh", ".md", ".txt", ".ps1")
VERSION_FILE = HERE / "version.json"
UPDATE_EVERY = 6 * 3600
upd = {"state": "idle", "checked": 0, "error": "", "files": [], "latest": None, "desktop": False, "note": ""}
upd_lock = threading.Lock()
srv = None


def update_mode():
    """'' when this copy can update itself, otherwise why it can't."""
    if (HERE / ".git").exists():
        return "git"            # the project folder itself: use git pull
    return ""


def gh_get(path, raw=False, timeout=30):
    h = {"User-Agent": "PerpDesk-updater", "X-GitHub-Api-Version": "2022-11-28",
         "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json"}
    tok = str(load_config().get("github_token") or "").strip()
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}{path}", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 404):
            raise RuntimeError("GitHub didn't find the repository. If it's private, add a GitHub token in Settings, Updates."
                               if not tok else "GitHub refused the token. Check it can read " + UPDATE_REPO + " and hasn't expired.")
        if e.code == 403:
            raise RuntimeError("GitHub's limit for checks without a token is reached. Try again in an hour.")
        raise RuntimeError(f"GitHub answered {e.code}.")
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError("Couldn't reach GitHub: " + str(getattr(e, "reason", e)))


def blob_sha(data, path):
    if path.endswith(UPDATE_TEXT):
        data = data.replace(b"\r\n", b"\n")      # git keeps LF; a Windows copy may have CRLF
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def update_wanted(path):
    return path not in UPDATE_KEEP and (path in UPDATE_FILES or path.startswith(UPDATE_DIRS))


def update_check():
    mode = update_mode()
    if mode:
        with upd_lock:
            upd.update(checked=time.time(), error="", files=[], latest=None)
        return
    try:
        c = json.loads(gh_get(f"/commits/{UPDATE_BRANCH}"))
        sha = c["sha"]
        tree = json.loads(gh_get(f"/git/trees/{sha}?recursive=1"))
        files = []
        for e in tree.get("tree", []):
            if e.get("type") != "blob" or not update_wanted(e["path"]):
                continue
            f = HERE / e["path"]
            try:
                if blob_sha(f.read_bytes(), e["path"]) == e["sha"]:
                    continue
            except OSError:
                pass
            files.append({"path": e["path"], "sha": e["sha"], "size": e.get("size", 0)})
        latest = {"sha": sha, "date": c["commit"]["committer"]["date"],
                  "message": (c["commit"]["message"] or "").split("\n")[0][:140]}
        with upd_lock:
            upd.update(checked=time.time(), error="", files=files, latest=latest,
                       desktop=os.name == "nt" and any(f["path"] == "assets/app.cs" for f in files))
    except Exception as e:
        with upd_lock:
            upd.update(checked=time.time(), error=str(e))


def update_worker():
    time.sleep(60)
    while True:
        if upd["state"] == "idle":
            update_check()
        time.sleep(UPDATE_EVERY)


def build_desktop():
    """Rebuilds Perp Desk.exe from the new assets/app.cs with the C# compiler that comes with Windows. The running
    window keeps its old exe (renamed to Perp Desk.old.exe); the new one is used the next time Perp Desk opens."""
    csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / r"Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    app = HERE / "app"
    dlls = [app / "Microsoft.Web.WebView2.Core.dll", app / "Microsoft.Web.WebView2.WinForms.dll"]
    if not csc.exists() or not all(d.exists() for d in dlls):
        return "The desktop window's code changed, but this PC can't rebuild it. Get the newest setup program to update the window."
    new, exe, old = HERE / "Perp Desk.new.exe", HERE / "Perp Desk.exe", HERE / "Perp Desk.old.exe"
    r = subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", f"/win32icon:{HERE / 'assets' / 'perp-desk.ico'}",
                        f"/r:{dlls[0]}", f"/r:{dlls[1]}", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                        f"/out:{new}", str(HERE / "assets" / "app.cs")],
                       capture_output=True, text=True, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not new.exists():
        print("desktop build failed:", (r.stdout or "")[-2000:], flush=True)
        return "The desktop window couldn't be rebuilt, so it stays as it was. Everything else is updated."
    try:
        if old.exists():
            old.unlink()
    except OSError:
        pass
    try:
        if exe.exists():
            os.replace(exe, old)        # Windows lets a running exe be renamed, not overwritten
        os.replace(new, exe)
    except OSError as e:
        return "The new desktop window is built but couldn't be put in place (" + str(e) + ")."
    return "restart"


def update_apply():
    try:
        with upd_lock:
            files, latest = list(upd["files"]), upd["latest"]
        if not latest:
            raise RuntimeError("Check for updates first.")
        got = {}
        for i, f in enumerate(files):
            with upd_lock:
                upd["note"] = f"Downloading {i + 1} of {len(files)}: {f['path']}"
            data = gh_get(f"/contents/{urllib.parse.quote(f['path'])}?ref={latest['sha']}", raw=True, timeout=120)
            if blob_sha(data, f["path"]) != f["sha"]:
                raise RuntimeError(f"{f['path']} didn't download correctly. Nothing was changed.")
            got[f["path"]] = data
        # everything downloaded: back up what changes, then swap the files in
        backup = DATA / "update-backup" / time.strftime("%Y%m%d-%H%M%S")
        for path, data in got.items():
            dst = HERE / path
            if dst.exists():
                (backup / path).parent.mkdir(parents=True, exist_ok=True)
                (backup / path).write_bytes(dst.read_bytes())
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".updating")
            tmp.write_bytes(data)
            os.replace(tmp, dst)
        VERSION_FILE.write_text(json.dumps(latest, indent=2), encoding="utf-8")
        note = ""
        if os.name == "nt" and "assets/app.cs" in got:
            with upd_lock:
                upd["note"] = "Rebuilding the desktop window…"
            note = build_desktop()
        with upd_lock:
            upd.update(state="restarting", files=[], error="",
                       note="Close Perp Desk from the tray (Stop Perp Desk and exit) and open it again to get the new window."
                       if note == "restart" else note)
            (DATA / "update-note.json").write_text(json.dumps({"note": upd["note"], "at": time.time()}), encoding="utf-8")
        time.sleep(1.5)                 # let the page see "restarting"
        restart_self()
    except Exception as e:
        with upd_lock:
            upd.update(state="idle", error=str(e), note="")


def restart_self():
    """Starts the updated tracker and stops this one. Under launchd (the Mac install) launchd starts it again itself."""
    try:
        mx_save()
    except Exception:
        pass
    if os.environ.get("PERP_DESK_SUPERVISOR") != "launchd":
        try:
            if srv:
                srv.server_close()      # free the port for the new tracker
        except Exception:
            pass
        kw = {"cwd": str(HERE), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kw["creationflags"] = 0x00000008 | 0x00000200 | getattr(subprocess, "CREATE_NO_WINDOW", 0)   # detached, own group
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, "-X", "utf8", str(HERE / "server.py"), "--no-browser"], **kw)
    os._exit(0)


def update_status():
    with upd_lock:
        u = dict(upd)
    cur = read_json(VERSION_FILE, None)
    note = read_json(DATA / "update-note.json", None)
    return {"mode": update_mode(), "state": u["state"], "checked": u["checked"], "error": u["error"], "note": u["note"],
            "count": len(u["files"]), "files": [f["path"] for f in u["files"]][:40], "latest": u["latest"], "current": cur,
            "desktop": u["desktop"], "available": bool(u["files"]) and not update_mode(),
            "tokenSet": bool(str(load_config().get("github_token") or "").strip()), "repo": UPDATE_REPO, "branch": UPDATE_BRANCH,
            "lastNote": note if note and time.time() - note.get("at", 0) < 600 else None}



def main():
    global events, muted, srv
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
    threading.Thread(target=acct_worker, daemon=True).start()
    threading.Thread(target=app_history_worker, daemon=True).start()
    threading.Thread(target=alltime_janitor, daemon=True).start()
    threading.Thread(target=app_sweep_worker, daemon=True).start()
    threading.Thread(target=all_markets, daemon=True).start()      # warm the Monitor's coin list
    mx_load()                                                       # Matrix: recorded OI / funding / CVD + whale positions
    for fn in (mx_sampler, mx_trades, whale_worker):
        threading.Thread(target=fn, daemon=True).start()
    for a in list(wallets):          # tracked wallets first, so the Heatmap is ready soon after start
        st = styles.get(a)
        if not st or "heat" not in st or time.time() - st.get("at", 0) > HEAT_TTL:
            queue_style(a)
    threading.Thread(target=update_worker, daemon=True).start()
    for old in (HERE / "Perp Desk.old.exe",):     # left by an update that rebuilt the desktop window
        try:
            old.unlink()
        except OSError:
            pass
    for i in range(40):              # after an update the old tracker may still be letting go of the port
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
            break
        except OSError:
            if i == 39:
                raise
            time.sleep(0.5)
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
