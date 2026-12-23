#!/usr/bin/env python3
"""Live-Resultate fuer die Top-Ligen (laeuft alle 15 Minuten per Cron auf dem M5).

- Fragt API-Football nur, wenn laut daten.json gerade ein Spiel der Top-Ligen laufen koennte.
- 1 Abfrage (/fixtures?live=all, mit Torschuetzen) pro Lauf; endet ein Spiel, 1 weitere Abfrage
  (/fixtures?date=heute) fuer das Schlussresultat.
- Laesst immer genug Tagesabfragen fuer den Nachtlauf uebrig (RESERVE).
- Schreibt live.json (ausserhalb des Repositorys); der Tippspiel-Server liefert sie unter /api/live aus
  und traegt Schlussresultate sofort ins Tippspiel ein.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import holen  # noqa: E402  (gleiche Umwandlung der Spiele und Tore)

DATEN = os.path.join(holen.REPO, "daten.json")
LIVE = holen.LIVE
STATUS = os.path.join(os.path.dirname(LIVE), "status.json")   # Lebenszeichen fuer die Ampel auf der Seite
# Die Tagesabfragen zaehlen ab 01:00 Schweizer Zeit neu. Der Nachtlauf (01:30) und der Morgenlauf (06:15)
# laufen also vor den Live-Abfragen des Tages; hier nur eine kleine Reserve fuer Notfaelle.
RESERVE = int(os.environ.get("LIVE_RESERVE", "8"))
VORLAUF, DAUER = 5 * 60, 150 * 60                     # Fenster um den Anpfiff
LAUFEND = {"1H", "HT", "2H", "ET", "BT", "P", "LIVE", "INT", "SUSP"}


def lesen(pfad, leer):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (OSError, ValueError):
        return leer


def schreiben(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".tmp", "w") as f:
        json.dump(inhalt, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(pfad + ".tmp", pfad)


def abfrage(key, pfad, zustand):
    req = urllib.request.Request(holen.API + pfad, headers={"x-apisports-key": key})
    with urllib.request.urlopen(req, timeout=30) as r:
        rest = r.headers.get("x-ratelimit-requests-remaining")
        d = json.load(r)
    if rest and rest.isdigit():
        zustand["rest"] = int(rest)
    zustand["tag"] = dt.datetime.now(dt.timezone.utc).date().isoformat()
    if d.get("errors"):
        raise RuntimeError(str(d["errors"])[:200])
    return d.get("response") or []


def rest_beim_dienst(key):
    """Verbleibende Tagesabfragen laut API-Football. /status zaehlt selbst nicht zum Kontingent."""
    req = urllib.request.Request(holen.API + "/status", headers={"x-apisports-key": key})
    with urllib.request.urlopen(req, timeout=30) as r:
        a = json.load(r)["response"]["requests"]
    return a["limit_day"] - a["current"]


def lebenszeichen(grund=""):
    """Haelt fest, wann die letzte Pruefung geklappt hat ("ok"), und sonst, warum nicht ("grund")."""
    status = lesen(STATUS, {})
    if not grund:
        status["ok"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    status["grund"] = grund
    schreiben(STATUS, status)


def lauf():
    """Ein Live-Lauf. Rueckgabe: "" wenn alles geklappt hat, sonst "pause" oder "fehler"."""
    jetzt = int(time.time())
    daten = lesen(DATEN, {})
    top = set(daten.get("top") or holen.TOP_LIGEN) | {207, 208}
    stand = lesen(LIVE, {})
    alt = stand.get("spiele") or {}
    zustand = stand.get("zustand") or {}
    if zustand.get("tag") != dt.datetime.now(dt.timezone.utc).date().isoformat():
        zustand = {}

    fenster = [s for s in daten.get("spiele", []) if s["l"] in top and isinstance(s.get("id"), int)
               and s["t"] - VORLAUF <= jetzt <= s["t"] + DAUER and s.get("s") not in holen.FERTIG
               and s.get("s") not in ("PST", "CANC", "ABD")]
    noch_live = [k for k, v in alt.items() if v.get("s") in LAUFEND]
    if not fenster and not noch_live:
        print("Live: kein Top-Spiel im Gange.")
        return ""
    key = holen.schluessel()
    if not key:
        print("Live: kein API-Schluessel.")
        return "fehler"
    if zustand.get("rest") is not None and zustand["rest"] <= RESERVE:
        # Dem gemerkten Rest nicht trauen: kurz nach dem Zaehlerwechsel um 01:00 meldet der Dienst
        # noch den Stand vom Vortag. Darum nachfragen, bevor die Live-Resultate pausieren.
        try:
            zustand["rest"] = rest_beim_dienst(key)
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as e:
            print("Live: Kontingent nicht abfragbar (%s)" % e)
            return "fehler"
        if zustand["rest"] <= RESERVE:
            print("Live: Tagesabfragen fuer den Nachtlauf reserviert (%d uebrig)." % zustand["rest"])
            return "pause"

    neu = {}
    try:
        for f in abfrage(key, "/fixtures?live=all", zustand):
            if f["league"]["id"] not in top:
                continue
            s = holen.spiel_kurz(f)
            s["tore"] = holen.tore(f.get("events") or [], s["hi"])
            s["zeit"] = jetzt
            neu[str(s["id"])] = s
        # Spiele, die beim letzten Mal liefen und jetzt fehlen, sind wohl fertig: Schlussresultat holen
        vorbei = [k for k in noch_live if k not in neu]
        if vorbei and (zustand.get("rest") is None or zustand["rest"] > RESERVE):
            heute = dt.datetime.now(dt.timezone.utc).date()
            tage = {dt.datetime.fromtimestamp(alt[k]["t"], dt.timezone.utc).date() for k in vorbei} | {heute}
            for tag in sorted(tage)[-2:]:
                for f in abfrage(key, "/fixtures?date=%s" % tag.isoformat(), zustand):
                    k = str(f["fixture"]["id"])
                    if k in vorbei:
                        s = holen.spiel_kurz(f)
                        s["tore"] = alt[k].get("tore") or []
                        s["zeit"] = jetzt
                        neu[k] = s
    except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
        print("Live: Abfrage fehlgeschlagen (%s)" % e)
        stand["zustand"] = zustand
        schreiben(LIVE, stand)
        return "fehler"

    # Aeltere Eintraege 30 Stunden behalten (bis der Nachtlauf sie uebernommen hat)
    spiele = {k: v for k, v in alt.items() if v["t"] > jetzt - 30 * 3600}
    spiele.update(neu)
    schreiben(LIVE, {"stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                     "spiele": spiele, "zustand": zustand})
    print("Live: %d Top-Spiele aktualisiert, %s Abfragen heute uebrig." % (len(neu), zustand.get("rest")))

    # Schlussresultate gleich ins Tippspiel eintragen
    fertig = [s for s in neu.values() if s["s"] in holen.FERTIG]
    if fertig:
        try:
            sys.path.insert(0, os.path.join(holen.REPO, "tippspiel"))
            import server
            with server.db() as c:
                for s in fertig:
                    tk = (daten.get("tkmap") or {}).get(str(s["id"]))
                    if tk:
                        c.execute("UPDATE spiel SET gh=?, ga=?, fertig=1, status=? WHERE tk=?",
                                  (s["gh"], s["ga"], s["s"], tk))
        except Exception as e:  # Tippspiel ist Nebensache
            print("Live: Tippspiel nicht aktualisiert (%s)" % e)
    return ""


def main():
    if "--nur-lebenszeichen" in sys.argv:   # waehrend des Nachtlaufs (live.sh)
        lebenszeichen()
        return
    # Stuerzt der Lauf ab, bleibt das Lebenszeichen aus, und die Ampel wird nach 40 Minuten orange.
    lebenszeichen(lauf())


if __name__ == "__main__":
    main()
