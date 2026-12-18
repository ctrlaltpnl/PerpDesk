#!/bin/bash
# Removes Perp Desk from this Mac: stops the tracker, removes it from login, and deletes the app.
# Your wallets and saved data in ~/PerpDesk stay unless you add --all.
LABEL="com.perpdesk.tracker"
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$HOME/Applications/Perp Desk.app"
if [ "$1" = "--all" ]; then
  rm -rf "$HOME/PerpDesk"
  echo "Perp Desk and all its data are removed."
else
  echo "Perp Desk is removed. Your wallets and data are still in ~/PerpDesk (bash ~/PerpDesk/uninstall.sh --all removes them too)."
fi
