#!/usr/bin/env python3
"""Spannungs-Anzeige (1 bis 5 Flammen) und «Überraschung der Woche».

Flammen: fuer jedes kommende Spiel, dessen Teams skript/statistik.py kennt. Vier Zutaten, je 0 bis 100:
  offen     Wie nah liegen die Siegchancen der beiden Teams beieinander?
  klasse    Wie stark sind die beiden Teams im Vergleich mit ihrer Liga?
  tore      Wie viele Tore erwartet der Computer?
  wichtig   Geht es fuer die Teams noch um etwas (Platz 1, obere oder untere Plaetze laut Meister-Rechner)?
Überraschung: das Resultat, dem der Computer vor dem Spiel die kleinste Chance gab (modell-tipps.json, gerechnet
mit dem Wissen von damals).

Laeuft im Nachtlauf nach prognose.py. Schreibt highlights.json (oeffentlich).
"""
import datetime as dt
import json
import os
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path.insert(0, HIER)
import auswahl  # noqa: E402
import quellen  # noqa: E402
import statistik  # noqa: E402
from statistik import lesen, schreiben  # noqa: E402

ZIEL = os.path.join(REPO, "highlights.json")
GEWICHT = {"offen": 0.35, "klasse": 0.30, "tore": 0.15, "wichtig": 0.20}
STUFEN = (48, 56, 65, 78)     # ab so vielen Punkten gibt es 2, 3, 4 oder 5 Flammen
NICHT = {"FT", "AET", "PEN", "PST", "CANC", "ABD", "AWD", "WO"}


def _r(x):
    return int(round(max(0.0, min(1.0, x)) * 100))


def klasse_index(werte):
    """{Liga: {Team: 0 bis 1}}, Rang der Gesamtstaerke in der Liga (1 = staerkstes Team)."""
    aus = {}
    for lid, f in werte.items():
        t = f.get("teams") or {}
        reihe = sorted(t, key=lambda k: t[k]["a"] + t[k]["d"])
        aus[lid] = {k: i / max(1, len(reihe) - 1) for i, k in enumerate(reihe)}
    return aus


def wichtig_index(prog):
    """{Liga: {Team: 0 bis 1}}: 1 = voellig offen, ob das Team Platz 1, die oberen oder die unteren Plaetze erreicht."""
    aus = {}
    for lid, l in (prog.get("ligen") or {}).items():
        aus[int(lid)] = {t["key"]: max(4 * (t[f] / 100) * (1 - t[f] / 100) for f in ("p1", "oben", "unten")) for t in l["teams"]}
    return aus


def spannung(lid, hk, ak, ix, werte, klasse, wichtig):
    """(Flammen, offen, klasse, tore, wichtig) oder None. wichtig ist None, wenn der Meister-Rechner die Liga nicht hat."""
    lam = statistik.erwartete_tore(ix, werte, lid, hk, ak)
    if not lam:
        return None
    c = statistik.chancen(*lam, ix["ligen"][str(lid)]["rho"])
    x = {"offen": 1 - abs(c[0] - c[2]) / 100, "klasse": (klasse[lid][hk] + klasse[lid][ak]) / 2,
         "tore": (sum(lam) - 1.8) / 2.0}
    x = {k: max(0.0, min(1.0, v)) for k, v in x.items()}
    w = wichtig.get(lid)
    if w and hk in w and ak in w:
        x["wichtig"] = (w[hk] + w[ak]) / 2
    punkte = 100 * sum(GEWICHT[k] * v for k, v in x.items()) / sum(GEWICHT[k] for k in x)
    return [1 + sum(punkte >= s for s in STUFEN), _r(x["offen"]), _r(x["klasse"]), _r(x["tore"]),
            _r(x["wichtig"]) if "wichtig" in x else None]


def flammen(d, prog, jetzt):
    ix, werte = statistik.aus_dateien()
    klasse, wichtig, alias, aus = klasse_index(werte), wichtig_index(prog), d.get("alias") or {}, {}
    for s in d.get("spiele", []):
        if s.get("s") in NICHT or s["t"] < jetzt - 4 * 3600 or not s.get("h") or not s.get("a"):
            continue
        hk, ak = (alias.get(quellen.norm(n), quellen.norm(n)) for n in (s["h"], s["a"]))
        x = spannung(int(s["l"]), hk, ak, ix, werte, klasse, wichtig)
        if x:
            aus[str(s["id"])] = x
    return aus


def ueberraschungen(d, tipps, von, bis, anzahl=3):
    """Die unwahrscheinlichsten Resultate mit Anpfiff von <= t < bis: [[Liga, Zeit, Heim, Gast, Tore, Tore, H%, U%, A%, Chance]]."""
    namen = {}
    for lid, tb in (d.get("tabellen") or {}).items():
        for g in tb.get("gruppen", []):
            for r in g:
                namen[(int(lid), quellen.norm(r["team"]))] = r["team"]
    liste = []
    for lid, t, hk, ak, gh, ga, h, u, a in tipps:
        if von <= t < bis:
            chance = h if gh > ga else u if gh == ga else a
            liste.append([lid, t, namen.get((lid, hk), hk), namen.get((lid, ak), ak), gh, ga, h, u, a, chance])
    return sorted(liste, key=lambda z: (z[9], -abs(z[4] - z[5]), z[1]))[:anzahl]


def main():
    d = lesen(os.path.join(REPO, "daten.json"), {})
    prog = lesen(os.path.join(REPO, "prognose.json"), {})
    tipps = lesen(os.path.join(statistik.SAMMLUNG, "modell-tipps.json"), [])
    jetzt = time.time()
    aus = {"stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "flammen": flammen(d, prog, jetzt)}
    ohne = auswahl.abgewaehlt("ueberraschung")
    dabei = [z for z in tipps if z[0] not in ohne]
    if tipps and not dabei:
        aus.update(von=int(jetzt - 7 * 86400), bis=int(jetzt), woche=[], saison=[])
    elif tipps:
        tipps = dabei
        letzte = max(z[1] for z in tipps)
        bis = letzte + 1 if letzte < jetzt - 7 * 86400 else jetzt    # Winterpause: die letzten 7 Tage mit Spielen
        aus.update(von=int(bis - 7 * 86400), bis=int(bis), woche=ueberraschungen(d, tipps, bis - 7 * 86400, bis),
                   saison=ueberraschungen(d, tipps, 0, jetzt, 5))
    else:                                                            # skript/statistik.py lief noch nie: alte Liste behalten
        alt = lesen(ZIEL, {})
        aus.update({k: alt[k] for k in ("von", "bis", "woche", "saison") if k in alt})
    schreiben(ZIEL, aus)
    n = [sum(x[0] == i for x in aus["flammen"].values()) for i in range(1, 6)]
    print("Highlights: %d Spiele mit Flammen (1 bis 5: %s), %d Ueberraschungen der Woche." % (
        len(aus["flammen"]), "/".join(map(str, n)), len(aus.get("woche") or [])))


if __name__ == "__main__":
    main()
