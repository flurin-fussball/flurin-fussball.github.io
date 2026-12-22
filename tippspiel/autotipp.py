#!/usr/bin/env python3
"""Automatischer Tipper fuer ein Konto im Tippspiel (Standard: "Chrigi").

Laeuft im Nachtlauf nach holen.py. Fuer jedes offene Tippspiel-Spiel ohne Tipp dieses Kontos:
  1. Prognose von API-Football holen (/predictions, 1 Abfrage pro Spiel; liefert die
     durchschnittlich geschossenen und kassierten Tore beider Teams zuhause/auswaerts).
  2. Daraus erwartete Tore berechnen und mit einer Poisson-Verteilung den Tipp waehlen,
     der nach der 4/3/2-Wertung am meisten Punkte erwarten laesst.
  3. Gibt es keine Prognose (Spiel noch nicht bei API-Football, Abfragen aufgebraucht) und
     beginnt das Spiel vor dem naechsten Nachtlauf, wird ein Standardtipp gesetzt.
Eigene Tipps des Kontos werden nie ueberschrieben.

Umgebung: FF_AUTOTIPP_NAME (Konto), FF_DB, FF_DATEN, API_FOOTBALL_KEY(_FILE), AUTOTIPP_MAX (Abfragen).
Aufruf:   python3 autotipp.py [--probe]   (--probe: nur anzeigen, nichts speichern)
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402  (gleiche DB, gleiche Punkteregel)

API = "https://v3.football.api-sports.io"
NAME = os.environ.get("FF_AUTOTIPP_NAME", "Chrigi")
MAX_ABFRAGEN = int(os.environ.get("AUTOTIPP_MAX", "40"))
RESERVE = 10            # so viele Tagesabfragen bleiben immer fuer den naechsten Lauf uebrig
BIS_NAECHSTER_LAUF = 20 * 3600  # Laeufe um 01:30 und 06:15
HEIM, GAST = 1.45, 1.15  # durchschnittliche Tore in europaeischen Ligen


def schluessel():
    k = os.environ.get("API_FOOTBALL_KEY")
    if k:
        return k.strip()
    pfad = os.environ.get("API_FOOTBALL_KEY_FILE") or os.path.join(server.REPO, "..", "api-football-key.txt")
    try:
        with open(pfad) as f:
            return f.read().strip()
    except OSError:
        return None


class Api:
    def __init__(self, key):
        self.key, self.rest, self.anzahl = key, None, 0

    def prognose(self, fixture):
        if not self.key or self.anzahl >= MAX_ABFRAGEN or (self.rest is not None and self.rest <= RESERVE):
            return None
        self.anzahl += 1
        req = urllib.request.Request("%s/predictions?fixture=%d" % (API, fixture), headers={"x-apisports-key": self.key})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                rest = r.headers.get("x-ratelimit-requests-remaining")
                if rest and rest.isdigit():
                    self.rest = int(rest)
                d = json.load(r)
        except (urllib.error.URLError, OSError, ValueError) as e:
            print("  Prognose %d: keine Antwort (%s)" % (fixture, e))
            return None
        finally:
            time.sleep(6.5)  # Gratis-Plan: max. 10 Abfragen pro Minute
        if d.get("errors"):
            print("  Prognose %d: %s" % (fixture, d["errors"]))
            if isinstance(d["errors"], dict) and ("requests" in d["errors"] or "rateLimit" in d["errors"]):
                self.rest = 0
            return None
        return (d.get("response") or [None])[0]


def _zahl(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def erwartete_tore(p):
    """Erwartete Tore (heim, gast) aus den Saison-Durchschnitten der Prognose."""
    try:
        h = p["teams"]["home"]["league"]["goals"]
        a = p["teams"]["away"]["league"]["goals"]
    except (KeyError, TypeError):
        return None
    h_tore, h_gegen = _zahl(h["for"]["average"]["home"]), _zahl(h["against"]["average"]["home"])
    a_tore, a_gegen = _zahl(a["for"]["average"]["away"]), _zahl(a["against"]["average"]["away"])
    if None in (h_tore, h_gegen, a_tore, a_gegen):
        return None
    lh = (h_tore + a_gegen) / 2
    la = (a_tore + h_gegen) / 2
    # Wenige Spiele sind unsicher: etwas Richtung Durchschnitt ziehen
    return 0.75 * lh + 0.25 * HEIM, 0.75 * la + 0.25 * GAST


def bester_tipp(lh, la):
    """Tipp mit der hoechsten erwarteten Punktzahl (4/3/2) bei Poisson-verteilten Toren."""
    lh, la = max(lh, 0.15), max(la, 0.15)
    ph = [math.exp(-lh) * lh ** k / math.factorial(k) for k in range(9)]
    pa = [math.exp(-la) * la ** k / math.factorial(k) for k in range(9)]
    bester, wert = (1, 1), -1.0
    for th in range(5):
        for ta in range(5):
            e = sum(ph[gh] * pa[ga] * server.punkte(th, ta, gh, ga) for gh in range(9) for ga in range(9))
            e += 1e-4 * (th - ta)  # bei Gleichstand lieber das Heimteam
            if e > wert:
                bester, wert = (th, ta), e
    return bester, wert


def main():
    probe = "--probe" in sys.argv
    server.schema()
    d = server.daten()  # archiviert auch die Spiele in der DB
    jetzt = int(time.time())
    with server.db() as c:
        u = c.execute("SELECT id, name FROM benutzer WHERE name=?", (NAME,)).fetchone()
        if not u:
            print("Autotipp: Konto %s gibt es nicht, nichts zu tun." % NAME)
            return
        hat = {r["tk"] for r in c.execute("SELECT tk FROM tipp WHERE benutzer_id=?", (u["id"],))}
    top = server.aktive_ligen()  # nur Ligen, die der Admin im Tippspiel gewaehlt hat
    offen = sorted((s for s in d.get("spiele", []) if s.get("tk") and s["l"] in top and s["tk"] not in hat
                    and s.get("s") not in server.FERTIG and s.get("s") not in ("PST", "CANC", "ABD")
                    and jetzt + 600 < s["t"] < jetzt + 8 * 86400), key=lambda s: s["t"])
    api = Api(schluessel())
    neu = []
    for s in offen:
        if s["t"] >= jetzt + BIS_NAECHSTER_LAUF:
            continue  # erst im naechsten Lauf tippen: spart Abfragen fuer die Live-Resultate
        p = api.prognose(s["id"]) if isinstance(s.get("id"), int) else None
        lam = erwartete_tore(p) if p else None
        if lam:
            (th, ta), e = bester_tipp(*lam)
            grund = "Prognose %.1f:%.1f Tore" % lam
        else:
            (th, ta), e = bester_tipp(HEIM, GAST)
            grund = "Standardtipp (keine Prognose)"
        neu.append((s["tk"], th, ta))
        print("  %s: %s - %s  ->  %d:%d  (%s, erwartet %.2f Pkt)" % (NAME, s["h"], s["a"], th, ta, grund, e))
    if neu and not probe:
        with server.db() as c:
            for tk, th, ta in neu:
                # nur wenn das Konto inzwischen nicht selbst getippt hat
                c.execute("INSERT OR IGNORE INTO tipp VALUES(?,?,?,?,?)", (u["id"], tk, th, ta, int(time.time())))
    print("Autotipp: %d neue Tipps fuer %s%s, %d Prognose-Abfragen." % (
        len(neu), NAME, " (nur Probe)" if probe else "", api.anzahl))


if __name__ == "__main__":
    main()
