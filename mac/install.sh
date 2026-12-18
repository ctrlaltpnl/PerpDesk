#!/bin/bash
# Installs (or updates) Perp Desk on a Mac. Run it from the unpacked package folder:
#   bash install.sh
# What it does:
#   - copies Perp Desk to ~/PerpDesk/perp-desk (your wallets go in ~/PerpDesk/perp-pings, everything it saves in
#     ~/PerpDesk/perp-desk/data). Updating never replaces your wallets or saved data.
#   - starts the tracker in the background now and at every login, and restarts it if it stops (like the tray app on
#     Windows). It runs while the Mac is awake.
#   - Settings, Updates (or the Update button) keeps it up to date with the main branch on GitHub.
#   - adds "Perp Desk" to ~/Applications: it opens Perp Desk in its own window (Brave, Chrome or Edge app window if you
#     have one of them, otherwise your browser).
# Uninstall: bash ~/PerpDesk/uninstall.sh
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/PerpDesk"
LABEL="com.perpdesk.tracker"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$HOME/Applications/Perp Desk.app"
URL="http://localhost:8787"

say() { printf '\n\033[1m%s\033[0m\n' "$1"; }

# ---- Python 3.9 or newer ----
say "Looking for Python 3.9+…"
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Perp Desk needs Python 3 (3.9 or newer). Install it from python.org (the page is opening now),"
  echo "or run:  xcode-select --install   Then run this installer again."
  open "https://www.python.org/downloads/macos/" || true
  exit 1
fi
echo "Using $PY ($("$PY" --version 2>&1))"

# python.org's Python needs its certificates installed once before it can reach Hyperliquid over HTTPS
if ! "$PY" - <<'PYEOF' >/dev/null 2>&1
import urllib.request, urllib.error
try:
    urllib.request.urlopen("https://api.hyperliquid.xyz/info", timeout=15)
except urllib.error.HTTPError:
    pass
PYEOF
then
  say "Installing Python's HTTPS certificates…"
  for f in /Applications/Python\ 3*/"Install Certificates.command"; do [ -f "$f" ] && bash "$f" || true; done
fi

# ---- files ----
say "Copying Perp Desk to $DEST…"
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true      # stop an older copy while its files change
mkdir -p "$DEST/perp-desk" "$DEST/perp-pings"
cp -R "$SRC/app/." "$DEST/perp-desk/"
cp "$SRC/uninstall.sh" "$DEST/uninstall.sh" 2>/dev/null || true
if [ -d "$SRC/your-data" ] && [ ! -f "$DEST/perp-pings/wallets.txt" ]; then
  echo "Adding your wallets, names, pictures and favorites from the PC (first install only)."
  cp -R "$SRC/your-data/perp-pings/." "$DEST/perp-pings/"
  mkdir -p "$DEST/perp-desk/data"
  cp -R "$SRC/your-data/data/." "$DEST/perp-desk/data/"
fi

# ---- the tracker: starts now, at login, and again if it stops ----
say "Starting the tracker…"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>-X</string><string>utf8</string><string>server.py</string><string>--no-browser</string></array>
  <key>WorkingDirectory</key><string>$DEST/perp-desk</string>
  <key>EnvironmentVariables</key><dict><key>PERP_DESK_SUPERVISOR</key><string>launchd</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$DEST/tracker.log</string>
  <key>StandardErrorPath</key><string>$DEST/tracker.log</string>
</dict>
</plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl load -w "$PLIST" 2>/dev/null || true
for i in $(seq 1 60); do curl -s -o /dev/null --max-time 1 "$URL/api/info" && break; sleep 0.5; done
if curl -s -o /dev/null --max-time 2 "$URL/api/info"; then echo "Tracker running at $URL"; else
  echo "The tracker didn't answer yet. Its log: $DEST/tracker.log"; fi

# ---- the app in ~/Applications ----
say "Adding Perp Desk to your Applications folder…"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Perp Desk</string>
  <key>CFBundleDisplayName</key><string>Perp Desk</string>
  <key>CFBundleIdentifier</key><string>com.perpdesk.app</string>
  <key>CFBundleExecutable</key><string>perpdesk</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>10.13</string>
</dict>
</plist>
EOF
cat > "$APP/Contents/MacOS/perpdesk" <<EOF
#!/bin/bash
# Opens Perp Desk; starts the tracker first if it isn't running.
URL="$URL"
if ! curl -s -o /dev/null --max-time 2 "\$URL/api/info"; then
  launchctl kickstart -k "gui/\$(id -u)/$LABEL" >/dev/null 2>&1 || launchctl bootstrap "gui/\$(id -u)" "$PLIST" >/dev/null 2>&1
  for i in \$(seq 1 40); do curl -s -o /dev/null --max-time 1 "\$URL/api/info" && break; sleep 0.5; done
fi
for b in "Brave Browser" "Google Chrome" "Microsoft Edge"; do
  for d in /Applications "\$HOME/Applications"; do
    if [ -d "\$d/\$b.app" ]; then open -na "\$d/\$b.app" --args --app="\$URL"; exit 0; fi
  done
done
open "\$URL"
EOF
chmod +x "$APP/Contents/MacOS/perpdesk"
# icon from Perp Desk's logo
ICONSET="$(mktemp -d)/icon.iconset"; mkdir -p "$ICONSET"
SRCICON="$DEST/perp-desk/assets/perp-desk-icon-preview.png"
if [ -f "$SRCICON" ]; then
  for s in 16 32 128 256 512; do
    sips -z $s $s "$SRCICON" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1 || true
    d=$((s * 2)); [ $d -le 512 ] && sips -z $d $d "$SRCICON" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null 2>&1 || true
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/icon.icns" >/dev/null 2>&1 || true
fi
touch "$APP"

say "Done. Opening Perp Desk…"
echo "Perp Desk is in ~/Applications (drag it to your Dock to keep it there)."
echo "The tracker keeps running in the background and starts at login. Uninstall: bash ~/PerpDesk/uninstall.sh"
open "$APP"
