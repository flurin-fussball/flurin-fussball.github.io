#!/usr/bin/env python3
"""Wer wird Meister? Spielt die Restsaison jede Nacht viele Male durch (Monte-Carlo-Simulation).

Grundlage: aktuelle Tabelle (Wikipedia) und bekannte Restspiele (kalender.json). Fehlen Restspiele, werden die
Gegner ausgelost (die Seite sagt dann «geschätzt»). Teamstaerke: Angriff und Abwehr aus skript/statistik.py,
ohne diese Werte die Tordifferenz pro Spiel, zur Mitte gezogen.
Es ist ein einfaches Rechenmodell, keine Vorhersage: Die Seite schreibt das dazu.

Schreibt prognose.json (oeffentlich) und fuehrt einen Verlauf auf dem M5 (fuer die Trend-Pfeile).
"""
import bisect
import datetime as dt
import json
import os
import random
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path.insert(0, HIER)
import quellen  # noqa: E402
import statistik  # noqa: E402

DATEN = os.path.join(REPO, "daten.json")
KALENDER = os.path.join(REPO, "kalender.json")
ZIEL = os.path.join(REPO, "prognose.json")
SAMMLUNG = os.environ.get("FF_SAMMLUNG", os.path.expanduser("~/.local/share/flurin-fussball"))
VERLAUF = os.path.join(SAMMLUNG, "prognose-verlauf-2.json")  # 2: neues Rechenmodell seit 27.12.2026, alte Werte nicht vergleichbar
DURCHLAEUFE = int(os.environ.get("FF_SIMULATIONEN", "5000"))

# Ligen mit Spielen pro Team (Standard: Hin- und Rueckrunde). Ligen mit Finalrunden/Teilung sind weggelassen,
# ausser der Schweiz (dort steht «geschätzt», weil die Teilung nicht nachgebildet wird).
LIGEN = [207, 208, 2, 78, 79, 39, 40, 140, 135, 61, 88, 94]
SPIELE_PRO_TEAM = {207: 38, 208: 36, 2: 8}
HEIMVORTEIL = 0.3
TORE_PRO_SPIEL = 2.7
MAX_TORE = 8


class Spiel:
    """Vorberechnete Verteilung der Resultate eines Spiels; ein Zufallswert pro Simulation."""
    __slots__ = ("h", "a", "kum", "erg")

    def __init__(self, h, a, rh, ra, neutral=False, lam=None, rho=0.0):
        mu = (0 if neutral else HEIMVORTEIL) + 0.8 * (rh - ra)
        lh, la = lam or (max(0.15, TORE_PRO_SPIEL / 2 + mu / 2), max(0.15, TORE_PRO_SPIEL / 2 - mu / 2))
        raster = statistik.tore_raster(lh, la, rho, MAX_TORE + 1)
        self.h, self.a, self.kum, self.erg, s = h, a, [], [], 0.0
        for x in range(MAX_TORE + 1):
            for y in range(MAX_TORE + 1):
                s += raster[x][y]
                self.kum.append(s)
                self.erg.append((x, y))

    def ziehen(self, rnd):
        i = bisect.bisect_left(self.kum, rnd.random() * self.kum[-1])
        return self.erg[min(i, len(self.erg) - 1)]


def zonen(lid, n):
    if lid == 2:  # Champions League, Ligaphase: Platz 1-8 direkt weiter, 9-24 Zusatzrunde
        return {"oben": 8, "oben_text": "Top 8", "unten": n - 24, "unten_text": "ab Platz 25"}
    unten = 3 if n >= 18 else 2
    return {"oben": 4, "oben_text": "Top 4", "unten": unten, "unten_text": "letzte %d" % unten}


def simulieren(lid, tab, kalender, rnd, jetzt, werte=({}, {})):
    zeilen = tab["gruppen"][0]
    n = len(zeilen)
    teams = []
    for r in zeilen:
        sp = max(0, int(r.get("sp") or 0))
        teams.append({"team": r["team"], "key": quellen.norm(r["team"]), "pkt": int(r.get("pkt") or 0),
                      "td": int(r.get("td") or 0), "sp": sp, "rang": r.get("rang")})
    gesamt = SPIELE_PRO_TEAM.get(lid, 2 * (n - 1))
    if all(t["sp"] >= gesamt for t in teams):
        return None  # Saison fertig
    ix, st = werte
    rho = ((ix.get("ligen") or {}).get(str(lid)) or {}).get("rho", 0.0)

    def spiel(i, j, neutral=False):
        lam = statistik.erwartete_tore(ix, st, lid, teams[i]["key"], teams[j]["key"], neutral)
        return Spiel(i, j, staerke[i], staerke[j], neutral, lam, rho if lam else 0.0)

    idx = {t["key"]: i for i, t in enumerate(teams)}
    staerke = [(t["td"] / t["sp"]) * t["sp"] / (t["sp"] + 5) if t["sp"] else 0.0 for t in teams]
    offen = [max(0, gesamt - t["sp"]) for t in teams]
    bekannte, rest = [], list(offen)
    for z in sorted(kalender, key=lambda z: z[2]):
        if z[1] != lid or z[2] <= jetzt:
            continue
        i, j = idx.get(z[5]), idx.get(z[6])
        if i is None or j is None or rest[i] <= 0 or rest[j] <= 0:
            continue
        rest[i] -= 1
        rest[j] -= 1
        bekannte.append(spiel(i, j))
    luecke = sum(rest) / max(1, sum(offen))
    # Paare mit unbekanntem Gegner einmal vorbereiten (alle Kombinationen, neutral gerechnet)
    paar = {}
    if sum(rest):
        for i in range(n):
            for j in range(n):
                if i != j:
                    paar[(i, j)] = spiel(i, j, True)
    oben, unten = zonen(lid, n)["oben"], zonen(lid, n)["unten"]
    p1, poben, punten, platz_summe, pkt_summe = [0] * n, [0] * n, [0] * n, [0] * n, [0] * n
    for _ in range(DURCHLAEUFE):
        pkt = [t["pkt"] for t in teams]
        td = [t["td"] for t in teams]
        for s in bekannte:
            x, y = s.ziehen(rnd)
            td[s.h] += x - y
            td[s.a] += y - x
            if x > y:
                pkt[s.h] += 3
            elif x < y:
                pkt[s.a] += 3
            else:
                pkt[s.h] += 1
                pkt[s.a] += 1
        if paar:
            r = list(rest)
            pool = [i for i in range(n) for _ in range(r[i])]
            rnd.shuffle(pool)
            while len(pool) >= 2:
                i = pool.pop()
                k = next((k for k in range(len(pool) - 1, -1, -1) if pool[k] != i), None)
                if k is None:
                    break
                j = pool.pop(k)
                x, y = paar[(i, j)].ziehen(rnd)
                td[i] += x - y
                td[j] += y - x
                if x > y:
                    pkt[i] += 3
                elif x < y:
                    pkt[j] += 3
                else:
                    pkt[i] += 1
                    pkt[j] += 1
        reihe = sorted(range(n), key=lambda i: (-pkt[i], -td[i], rnd.random()))
        for platz, i in enumerate(reihe):
            platz_summe[i] += platz + 1
            pkt_summe[i] += pkt[i]
            if platz == 0:
                p1[i] += 1
            if platz < oben:
                poben[i] += 1
            if platz >= n - unten:
                punten[i] += 1
    d = float(DURCHLAEUFE)
    aus = []
    for i, t in enumerate(teams):
        aus.append({"team": t["team"], "key": t["key"], "rang": t["rang"], "pkt": t["pkt"],
                    "p1": round(100 * p1[i] / d, 1), "oben": round(100 * poben[i] / d, 1), "unten": round(100 * punten[i] / d, 1),
                    "platz": round(platz_summe[i] / d, 1), "endpunkte": round(pkt_summe[i] / d)})
    return {"name": tab["name"], "teams": aus, "zonen": zonen(lid, n), "spieltage": gesamt,
            "luecke": round(luecke, 2), "bekannt": len(bekannte)}


def verlauf_nachfuehren(ligen, heute):
    try:
        with open(VERLAUF) as f:
            v = json.load(f)
    except (OSError, ValueError):
        v = {}
    for lid, l in ligen.items():
        tag = v.setdefault(str(lid), {}).setdefault(heute, {})
        for t in l["teams"]:
            tag[t["key"]] = t["p1"]
    grenze = (dt.date.fromisoformat(heute) - dt.timedelta(days=40)).isoformat()
    for lid in list(v):
        v[lid] = {d: x for d, x in v[lid].items() if d >= grenze}
    # Vergleich: Stand von vor 7 Tagen (oder der aelteste, wenn mindestens 5 Tage alt)
    for lid, l in ligen.items():
        tage = sorted(d for d in v.get(str(lid), {}) if d <= (dt.date.fromisoformat(heute) - dt.timedelta(days=5)).isoformat())
        ziel = (dt.date.fromisoformat(heute) - dt.timedelta(days=7)).isoformat()
        vergleich = max((d for d in tage if d <= ziel), default=tage[0] if tage else None)
        l["vergleich"] = vergleich
        if vergleich:
            alt = v[str(lid)][vergleich]
            for t in l["teams"]:
                if t["key"] in alt:
                    t["vor"] = alt[t["key"]]
    os.makedirs(SAMMLUNG, exist_ok=True)
    tmp = VERLAUF + ".neu"
    with open(tmp, "w") as f:
        json.dump(v, f, separators=(",", ":"))
    os.replace(tmp, VERLAUF)


def main():
    t0 = time.time()
    with open(DATEN) as f:
        d = json.load(f)
    try:
        with open(KALENDER) as f:
            kal = json.load(f).get("spiele") or []
    except (OSError, ValueError):
        kal = []
    heute = dt.datetime.now(quellen.ZH if hasattr(quellen, "ZH") else None).date().isoformat()
    rnd = random.Random(heute)  # gleiche Zahlen bei mehreren Laeufen am selben Tag
    jetzt = time.time()
    ligen, werte = {}, statistik.aus_dateien()
    for lid in LIGEN:
        tab = (d.get("tabellen") or {}).get(str(lid))
        if not tab or not tab.get("gruppen") or len(tab["gruppen"]) != 1 or len(tab["gruppen"][0]) < 6:
            continue
        try:
            r = simulieren(lid, tab, kal, rnd, jetzt, werte)
        except Exception as e:  # eine Liga darf die anderen nicht stoppen
            print("Prognose %s: Fehler %r" % (lid, e))
            continue
        if r:
            ligen[str(lid)] = r
    verlauf_nachfuehren(ligen, heute)
    with open(ZIEL + ".neu", "w") as f:
        json.dump({"stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "datum": heute,
                   "durchlaeufe": DURCHLAEUFE, "ligen": ligen}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(ZIEL + ".neu", ZIEL)
    print("Prognose: %d Ligen, je %d Durchläufe, %.0f s." % (len(ligen), DURCHLAEUFE, time.time() - t0))


if __name__ == "__main__":
    main()
