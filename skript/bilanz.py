#!/usr/bin/env python3
"""Bilanz des Computer-Tipps im Team-Duell: Wie oft stimmt die Rechnung?

Zwei Arten von Tipps, auf der Seite getrennt ausgewiesen:
  live          Jede Nacht wird der Computer-Tipp fuer die Spiele der naechsten 48 Stunden gespeichert (Sammlung auf
                dem M5). Es zaehlt der letzte Stand vor dem Anpfiff.
  nachgerechnet skript/statistik.py rechnet jedes Spiel der Saison mit dem Wissen von damals, also nur aus Spielen
                frueherer Tage.

Gewertet wird Sieg/Unentschieden/Niederlage: Getippt ist der Ausgang mit der groessten Chance.
Rechenmodell: skript/statistik.py, fuer Teams ohne Werte (Nationalteams) die Tordifferenz wie siegchancen() in index.html. Schreibt bilanz.json (oeffentlich).
"""
import datetime as dt
import json
import math
import os
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path.insert(0, HIER)
import quellen  # noqa: E402
import statistik  # noqa: E402

ZIEL = os.path.join(REPO, "bilanz.json")
SAMMLUNG = os.environ.get("FF_SAMMLUNG", os.path.expanduser("~/.local/share/flurin-fussball"))
TIPPS = os.path.join(SAMMLUNG, "duell-tipps.json")
VORAUS = 48 * 3600
# Tabellen der Nationalteams haben eigene Nummern (wie LIGA_VON in index.html)
LIGA_VON = {9051: 5, 9052: 5, 9053: 5, 9054: 5, 9061: 1040, 9062: 1040, 9063: 1040, 9070: 960, 9080: 8}
NAMEN = {5: "Nations League", 1040: "Nations League Frauen", 960: "EM-Qualifikation", 8: "Frauen-WM"}
STUFEN = [(0, 45), (45, 55), (55, 65), (65, 75), (75, 101)]


def lesen(pfad, sonst):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (OSError, ValueError):
        return sonst


def schreiben(pfad, inhalt):
    with open(pfad + ".neu", "w") as f:
        json.dump(inhalt, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(pfad + ".neu", pfad)


def staerke(td, sp):
    return (td / sp) * sp / (sp + 5) if sp else 0.0


def chancen(rh, ra):
    """Chancen in Prozent: Heimsieg, Unentschieden, Auswaertssieg."""
    mu = 0.3 + 0.8 * (rh - ra)
    lh, la = max(0.15, 1.35 + mu / 2), max(0.15, 1.35 - mu / 2)
    ph = [math.exp(-lh) * lh ** k / math.factorial(k) for k in range(11)]
    pa = [math.exp(-la) * la ** k / math.factorial(k) for k in range(11)]
    w = [0.0, 0.0, 0.0]
    for i in range(11):
        for j in range(11):
            w[0 if i > j else 1 if i == j else 2] += ph[i] * pa[j]
    s = sum(w)
    return [round(100 * x / s, 1) for x in w]


def tabellen_index(d):
    """{Liga: {Team-Schluessel: (Tordifferenz, Spiele)}}"""
    aus = {}
    for lid, t in (d.get("tabellen") or {}).items():
        ziel = aus.setdefault(LIGA_VON.get(int(lid), int(lid)), {})
        for g in t.get("gruppen", []):
            for r in g:
                if r.get("sp"):
                    ziel[quellen.norm(r["team"])] = (int(r.get("td") or 0), int(r["sp"]))
    return aus


def live_tipps(tab, kal, tipps, jetzt, top):
    ix, werte = statistik.aus_dateien()
    for z in kal:
        tk, lid, t, h, a, hk, ak = z[:7]
        if lid not in top or not jetzt < t < jetzt + VORAUS:  # andere Ligen haben keine Resultate im Archiv
            continue
        lam = statistik.erwartete_tore(ix, werte, lid, hk, ak)
        if lam:
            c = statistik.chancen(*lam, ix["ligen"][str(lid)]["rho"])
            tipps[tk] = [lid, t, h, a, hk, ak] + [round(x, 1) for x in c]
            continue
        th, ta = tab.get(lid, {}).get(hk), tab.get(lid, {}).get(ak)
        if th and ta:
            tipps[tk] = [lid, t, h, a, hk, ak] + chancen(staerke(*th), staerke(*ta))
    return tipps


def nachgerechnet(d):
    """Tipps aus skript/statistik.py: (Spiele wie im Archiv, {Spiel: Chancen}, Ligen)."""
    namen = {}
    for lid, tb in (d.get("tabellen") or {}).items():
        for g in tb.get("gruppen", []):
            for r in g:
                namen[(int(lid), quellen.norm(r["team"]))] = r["team"]
    spiele, nach = [], {}
    for lid, t, hk, ak, gh, ga, *c in lesen(os.path.join(SAMMLUNG, "modell-tipps.json"), []):
        spiele.append([lid, t, namen.get((lid, hk), hk), namen.get((lid, ak), ak), gh, ga, hk, ak])
        nach[(lid, t, hk, ak)] = c
    return spiele, nach, sorted({z[0] for z in spiele})


def auswerten(spiele, tipps, nach):
    """Ein Eintrag pro fertigem Spiel mit Tipp; der gespeicherte Tipp geht vor."""
    paare = {}
    for x in tipps.values():
        paare.setdefault((x[0], x[4], x[5]), []).append(x)
    aus = []
    for z in spiele:
        lid, t, h, a, gh, ga, hk, ak = z[:8]
        live = next((x for x in reversed(paare.get((lid, hk, ak), [])) if abs(x[1] - t) < 2 * 86400), None)
        c = live[6:9] if live else nach.get((lid, t, hk, ak))
        if not c:
            continue
        tipp = max(range(3), key=lambda i: c[i])
        ist = 0 if gh > ga else 1 if gh == ga else 2
        aus.append({"l": lid, "t": t, "h": h, "a": a, "gh": gh, "ga": ga, "c": c, "tipp": tipp, "ist": ist,
                    "ok": tipp == ist, "live": bool(live)})
    return aus


def quote(liste):
    return {"n": len(liste), "ok": sum(x["ok"] for x in liste)}


def quellen_ligen():
    return [int(x) for x in (lesen(os.path.join(REPO, "statistik", "index.json"), {}).get("ligen") or {})]


def main():
    d = lesen(os.path.join(REPO, "daten.json"), {})
    spiele = lesen(os.path.join(REPO, "archiv.json"), {}).get("spiele") or []
    kal = lesen(os.path.join(REPO, "kalender.json"), {}).get("spiele") or []
    jetzt = int(time.time())
    tab = tabellen_index(d)
    tipps = live_tipps(tab, kal, lesen(TIPPS, {}), jetzt, set(d.get("top", [])) | set(quellen_ligen()))
    tipps = {k: x for k, x in tipps.items() if x[1] > jetzt - 400 * 86400}
    os.makedirs(SAMMLUNG, exist_ok=True)
    schreiben(TIPPS, tipps)
    mspiele, nach, voll = nachgerechnet(d)
    if not mspiele:   # skript/statistik.py lief hier noch nie: letzte Fassung von bilanz.json behalten
        print("Bilanz: noch keine Modell-Tipps vorhanden, behalte die letzte Fassung.")
        return
    # Archiv nur noch fuer Spiele, die statistik.py nicht kennt (z. B. Nationalteams, Challenge League)
    da = {}
    for z in mspiele:
        da.setdefault((z[0], z[6], z[7]), []).append(z[1])
    spiele = mspiele + [z for z in spiele if not any(abs(z[1] - t) < 4 * 86400 for t in da.get((z[0], z[6], z[7]), []))]
    e = auswerten(spiele, tipps, nach)

    def name(lid):
        t = (d.get("tabellen") or {}).get(str(lid)) or {}
        return NAMEN.get(lid) or t.get("name") or (d.get("ligen", {}).get(str(lid)) or {}).get("n") or "Liga"
    ligen = [dict(quote([x for x in e if x["l"] == lid]), id=lid, name=name(lid)) for lid in {x["l"] for x in e}]
    stufen = []
    for von, bis in STUFEN:
        teil = [x for x in e if von <= max(x["c"]) < bis]
        if teil:
            stufen.append(dict(quote(teil), von=von, bis=min(bis, 100),
                               erwartet=round(sum(max(x["c"]) for x in teil) / len(teil), 1)))
    aus = {
        "stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "saison": quellen.saison_str(dt.date.today())[0],
        "gesamt": quote(e), "live": quote([x for x in e if x["live"]]), "nach": quote([x for x in e if not x["live"]]),
        "nach_ligen": [name(lid) for lid in voll],
        "heimsiege": sum(x["ist"] == 0 for x in e),   # Vergleich: Wer immer auf das Heimteam tippt
        "ligen": sorted(ligen, key=lambda x: -x["n"]),
        "stufen": stufen,
        "ausgang": [dict(quote([x for x in e if x["tipp"] == i]), kam=sum(x["ist"] == i for x in e)) for i in range(3)],
        "letzte": [[x["l"], x["t"], x["h"], x["a"], x["gh"], x["ga"]] + x["c"] + [x["tipp"], int(x["ok"]), int(x["live"])]
                   for x in sorted(e, key=lambda x: -x["t"])[:20]],
        "wartend": sum(1 for x in tipps.values() if x[1] > jetzt),
    }
    schreiben(ZIEL, aus)
    print("Bilanz: %d von %d Computer-Tipps richtig (%d gespeichert, %d nachgerechnet), %d Tipps fuer kommende Spiele." % (
        aus["gesamt"]["ok"], aus["gesamt"]["n"], aus["live"]["n"], aus["nach"]["n"], aus["wartend"]))


if __name__ == "__main__":
    main()
