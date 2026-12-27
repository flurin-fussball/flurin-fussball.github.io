#!/usr/bin/env python3
"""Welche Ligen beim Quiz des Tages und bei der «Überraschung der Woche» dabei sind (waehlt der Admin im Tippspiel).

Gespeichert sind nur die abgewaehlten Ligen (Tabelle auswahl in der Tippspiel-Datenbank). Neue Ligen sind deshalb
von selbst dabei, und ohne Datenbank (z. B. auf dem MacBook) gelten alle.
"""
import json
import os
import sqlite3
import sys

HIER = os.path.dirname(os.path.abspath(__file__))
BEREICHE = {"quiz": "Quiz des Tages", "ueberraschung": "Überraschung der Woche"}
GRUPPEN = [
    ("Schweiz", [(207, "Super League"), (208, "Challenge League")]),
    ("Grosse Ligen", [(78, "Bundesliga (Deutschland)"), (39, "Premier League (England)"), (140, "La Liga (Spanien)"),
                      (135, "Serie A (Italien)"), (61, "Ligue 1 (Frankreich)"), (2, "Champions League")]),
    ("Weitere Ligen Europas", [(79, "2. Bundesliga (Deutschland)"), (40, "Championship (England)"), (218, "Bundesliga (Österreich)"),
                               (88, "Eredivisie (Niederlande)"), (94, "Primeira Liga (Portugal)"), (144, "Pro League (Belgien)"),
                               (179, "Premiership (Schottland)"), (203, "Süper Lig (Türkei)"), (197, "Super League (Griechenland)"),
                               (119, "Superliga (Dänemark)"), (106, "Ekstraklasa (Polen)"), (345, "Chance Liga (Tschechien)")]),
    ("Andere Kontinente", [(71, "Série A (Brasilien)"), (253, "MLS (USA und Kanada)"), (98, "J1 League (Japan)"),
                           (292, "K League 1 (Südkorea)"), (307, "Saudi Pro League"), (188, "A-League (Australien)"),
                           (233, "Premier League (Ägypten)"), (288, "Premiership (Südafrika)"), (200, "Botola Pro (Marokko)")]),
    ("Nationalteams", [(1, "WM"), (4, "EM"), (960, "EM-Qualifikation"), (5, "Nations League"),
                       (8, "Frauen-WM"), (1040, "Nations League Frauen")]),
]


def abgewaehlt(bereich, pfad=None):
    """Menge der abgewaehlten Liga-Nummern; leer, wenn nichts gewaehlt oder die Datenbank nicht da ist."""
    pfad = pfad or os.environ.get("FF_DB", os.path.expanduser("~/.local/share/flurin-tippspiel/tipps.db"))
    if not os.path.exists(pfad):
        return set()
    try:
        c = sqlite3.connect("file:%s?mode=ro" % pfad, uri=True, timeout=15)
        try:
            r = c.execute("SELECT aus FROM auswahl WHERE bereich=?", (bereich,)).fetchone()
        finally:
            c.close()
        return {int(x) for x in json.loads(r[0])} if r else set()
    except (sqlite3.Error, ValueError) as e:
        print("Auswahl %s nicht lesbar (%r), alle Ligen dabei." % (bereich, e), file=sys.stderr)
        return set()


def mit_tabelle(d):
    """Ligen, aus denen das Quiz auch allein genug Fragen bauen kann (Fragen zur Tabelle)."""
    return {int(k) for k, t in (d.get("tabellen") or {}).items()
            if not t.get("national") and k != "2" and t.get("gruppen") and len(t["gruppen"][0]) >= 8}


def moeglich(bereich, d, stat_ligen):
    """Ligen, die fuer den Bereich ueberhaupt Daten haben. d: daten.json, stat_ligen: Ligen aus statistik/index.json"""
    if bereich == "quiz":
        return mit_tabelle(d) | {int(x) for x in d.get("top", [])}
    return {int(k) for k in stat_ligen} - {208}   # Challenge League: Resultate ohne Datum, daher keine Woche


def gruppen(bereich, d, stat_ligen):
    """[(Gruppe, [(Nummer, Name)])], nur moegliche Ligen; unbekannte neue Ligen zuletzt."""
    da = moeglich(bereich, d, stat_ligen)
    aus = [(g, [x for x in ligen if x[0] in da]) for g, ligen in GRUPPEN]
    bekannt = {x[0] for _, ligen in GRUPPEN for x in ligen}
    rest = [(lid, ((d.get("tabellen") or {}).get(str(lid)) or (d.get("ligen") or {}).get(str(lid)) or {}).get("name")
             or ((d.get("ligen") or {}).get(str(lid)) or {}).get("n") or "Liga %d" % lid) for lid in sorted(da - bekannt)]
    return [x for x in aus + [("Weitere", rest)] if x[1]]
