"""Packs the desktop app's wallet list into one file the web version can import:
names, profile pictures, favorites, name colors and muted wallets.
    python web/make-backup.py            ->  perp-desk-backup.json in your Downloads folder
    python web/make-backup.py out.json   ->  somewhere else
Then on the website: Import, Open a backup file.
"""
import base64
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
USER_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PerpDesk"
if (USER_DIR / "config" / "wallets.txt").exists():      # installed app
    PINGS, DATA = USER_DIR / "config", USER_DIR / "data"
else:                                                    # run from the project folder
    PINGS, DATA = HERE.parent / "perp-pings", HERE / "data"

MIME = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif", ".webp": "webp"}


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


wallets = {}
for line in (PINGS / "wallets.txt").read_text(encoding="utf-8").splitlines():
    line = line.split("#")[0].strip()
    if not line:
        continue
    addr, _, label = line.partition(" ")
    addr = addr.lower()
    if addr.startswith("0x") and len(addr) == 42:
        wallets[addr] = label.strip() or addr[:8]

avatars = {}
for f in (DATA / "avatars").glob("*"):
    addr, kind = f.stem.lower(), MIME.get(f.suffix.lower())
    if kind and addr in wallets and f.stat().st_size <= 3_000_000:
        avatars[addr] = f"data:image/{kind};base64," + base64.b64encode(f.read_bytes()).decode()

backup = {
    "perpDesk": "backup",
    "version": 1,
    "wallets": wallets,
    "favorites": [a for a in read_json(DATA / "favorites.json", []) if a in wallets],
    "nameStyles": {a: s for a, s in read_json(DATA / "name-styles.json", {}).items() if a in wallets},
    "avatars": avatars,
    "muted": [a for a in read_json(DATA / "muted.json", []) if a in wallets],
}
out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "Downloads" / "perp-desk-backup.json"
out.write_text(json.dumps(backup), encoding="utf-8")
print(f"{len(wallets)} wallets, {len(avatars)} pictures, {len(backup['favorites'])} favorites, "
      f"{len(backup['nameStyles'])} name colors -> {out}")
