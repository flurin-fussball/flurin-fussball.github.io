#!/bin/sh
# Naechtlicher Lauf auf dem M5: Daten holen und auf GitHub Pages veroeffentlichen.
# Erwartet: dieses Repository als Git-Klon mit Schreibrecht (Deploy-Key) und
# den API-Schluessel in $API_FOOTBALL_KEY_FILE (Standard: ~/.config/flurin-fussball/api-football-key.txt).
set -eu
REPO="$(cd "$(dirname "$0")/.." && pwd)"
export API_FOOTBALL_KEY_FILE="${API_FOOTBALL_KEY_FILE:-$HOME/.config/flurin-fussball/api-football-key.txt}"
LOCK="/tmp/flurin-fussball.lock"
exec 9>"$LOCK"
if command -v flock >/dev/null 2>&1; then flock -n 9 || { echo "Laeuft schon."; exit 0; }; fi

cd "$REPO"
echo "=== $(date '+%Y-%m-%d %H:%M:%S') Start"
git pull --rebase --quiet origin main
python3 skript/holen.py
python3 skript/stadien.py || echo "Stadien fehlgeschlagen."
python3 skript/statistik.py || echo "Statistik fehlgeschlagen."
python3 skript/quiz.py || echo "Quiz fehlgeschlagen."
python3 skript/prognose.py || echo "Prognose fehlgeschlagen."
python3 skript/bilanz.py || echo "Bilanz fehlgeschlagen."
python3 skript/highlights.py || echo "Highlights fehlgeschlagen."
python3 skript/zeitung.py || echo "Zeitung fehlgeschlagen."
# Automatische Tipps fuer das Konto Chrigi (Fehler hier stoppen den Nachtlauf nicht)
python3 tippspiel/autotipp.py || echo "Autotipp fehlgeschlagen."
for f in daten.json archiv.json kalender.json quiz.json prognose.json bilanz.json highlights.json zeitung.json stadien.json; do [ -f "$f" ] && git add "$f"; done
git add -A wappen statistik 2>/dev/null || true
if git diff --cached --quiet; then
  echo "Keine neuen Daten."
else
  git -c user.name="flurin-fussball-bot" -c user.email="flurin-fussball-bot@users.noreply.github.com" \
      commit --quiet -m "Daten aktualisiert $(date '+%Y-%m-%d %H:%M')"
  git push --quiet origin main
  echo "Veroeffentlicht."
fi
# Morgen-Radio und Tor-Ansagen (kuenstliche Stimmen, Audio bleibt auf dem M5, nicht im Git)
TTS="${FF_TTS_PYTHON:-$HOME/wellenscanner/tts-venv/bin/python}"
STIMMEN="${FF_STIMMEN:-$HOME/projekte/flurin-stimme}"
if [ -x "$TTS" ] && [ -f "$STIMMEN/radio.wav" ] && [ -f "$STIMMEN/stadion.wav" ]; then
  nice -n 15 "$TTS" -I skript/radio.py 2>&1 | grep "^Radio" || echo "Radio fehlgeschlagen."
fi
echo "=== $(date '+%Y-%m-%d %H:%M:%S') Ende"
