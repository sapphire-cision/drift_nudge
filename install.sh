#!/bin/bash
# Install Drift Nudge to a folder launchd may read (not ~/Documents, which macOS privacy blocks for
# background jobs) and (re)load its four launchd agents. `./install.sh uninstall` unloads the agents
# and removes their plists; it leaves the install folder and its data in place.
set -euo pipefail

# The only place the launchd labels and install folder are set.
LABEL_PREFIX="local.drift_nudge"
DEST="$HOME/Library/Application Support/drift_nudge"

SRC="$(cd "$(dirname "$0")" && pwd)"
LAUNCHER="$DEST/drift_nudge_launcher"
AGENTS="$HOME/Library/LaunchAgents"
# spec: label suffix|script|mode|schedule
SPECS=(
  "session_sample|session_check.py|sample|<key>StartInterval</key><integer>3600</integer>"
  "session_check|session_check.py|check|<key>StartCalendarInterval</key><dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>"
  "drift_tick|drift_nudge.py|tick|<key>StartInterval</key><integer>300</integer>"
  "drift_weekly|drift_nudge.py|weekly|<key>StartCalendarInterval</key><dict><key>Weekday</key><integer>0</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>0</integer></dict>"
)

if [ "${1:-}" = "uninstall" ]; then
  for spec in "${SPECS[@]}"; do
    label="$LABEL_PREFIX.${spec%%|*}"
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    rm -f "$AGENTS/$label.plist"
    if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
      echo "still loaded: $label" >&2; exit 1
    fi
    echo "removed $label"
  done
  echo "data and scripts remain in $DEST; delete that folder to remove them"
  exit 0
elif [ -n "${1:-}" ]; then
  echo "usage: $0 [uninstall]" >&2; exit 2
fi

for f in config.json drift_config.json; do
  if [ ! -f "$SRC/$f" ]; then
    echo "missing $SRC/$f: copy ${f%.json}.example.json to $f and edit it first" >&2; exit 1
  fi
done

mkdir -p "$DEST" "$AGENTS"
# Compile the launcher only when its source changed: a rebuilt binary loses its Full Disk Access grant.
if ! cmp -s "$SRC/drift_nudge_launcher.c" "$DEST/drift_nudge_launcher.c"; then
  command -v clang >/dev/null || { echo "clang not found; install the Xcode command line tools" >&2; exit 1; }
  clang -O2 -o "$LAUNCHER" "$SRC/drift_nudge_launcher.c"
  cp "$SRC/drift_nudge_launcher.c" "$DEST/"
  echo "built $LAUNCHER (grant it Full Disk Access)"
fi
cp "$SRC"/{common.py,focus_app.py,session_check.py,drift_logic.py,collectors.py,drift_nudge.py} "$DEST/"
cp "$SRC/config.json" "$SRC/drift_config.json" "$DEST/"

for spec in "${SPECS[@]}"; do
  IFS='|' read -r suffix script mode sched <<<"$spec"
  label="$LABEL_PREFIX.$suffix"
  plist="$AGENTS/$label.plist"
  cat > "$plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$label</string>
<key>ProgramArguments</key><array><string>$LAUNCHER</string><string>$DEST/$script</string><string>$mode</string></array>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
$sched
<key>StandardErrorPath</key><string>$DEST/launchd_$mode.err</string>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  launchctl print "gui/$(id -u)/$label" >/dev/null || { echo "failed to load $label" >&2; exit 1; }
  echo "loaded $label"
done
