#!/bin/sh
# Live-Resultate (Cron alle 15 Minuten auf dem M5). Fragt API-Football nur, wenn ein Top-Spiel laeuft.
set -eu
REPO="$(cd "$(dirname "$0")/.." && pwd)"
export API_FOOTBALL_KEY_FILE="${API_FOOTBALL_KEY_FILE:-$HOME/.config/flurin-fussball/api-football-key.txt}"
exec 8>"/tmp/flurin-fussball-live.lock"
if command -v flock >/dev/null 2>&1; then flock -n 8 || exit 0; fi
# Nicht gleichzeitig mit dem Nachtlauf
cd "$REPO"
if command -v flock >/dev/null 2>&1 && ! flock -n /tmp/flurin-fussball.lock true; then exec python3 skript/live.py --nur-lebenszeichen; fi
echo "$(date '+%Y-%m-%d %H:%M') $(python3 skript/live.py 2>&1 | tail -1)"
