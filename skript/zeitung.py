#!/usr/bin/env python3
"""Wochen-Zeitung: sammelt jede Nacht die Torschuetzen und schreibt montags die Ausgabe der Vorwoche.

Nur echte Daten, in Satzbausteine gegossen (nichts wird erfunden). Ergebnis: zeitung.json (oeffentlich),
dazu ein Sprechtext fuer das Wochen-Radio (radio.py liest ihn).
Die Sammlung der Torschuetzen liegt auf dem M5 (FF_SAMMLUNG), nicht im Git.
"""
import datetime as dt
import json
import os
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path.insert(0, HIER)
import radio  # Zahlen in Worten, Teamnamen aussprechbar  # noqa: E402

DATEN = os.path.join(REPO, "daten.json")
ARCHIV = os.path.join(REPO, "archiv.json")
KALENDER = os.path.join(REPO, "kalender.json")
PROGNOSE = os.path.join(REPO, "prognose.json")
ZIEL = os.path.join(REPO, "zeitung.json")
SAMMLUNG = os.environ.get("FF_SAMMLUNG", os.path.expanduser("~/.local/share/flurin-fussball"))
TORE = os.path.join(SAMMLUNG, "tore-sammlung.json")
FERTIG = {"FT", "AET", "PEN"}
LIGEN = [207, 208, 2, 78, 39, 140, 135, 61, 88, 94]       # was in die Zeitung kommt
SPITZE = [78, 39, 140, 135, 61, 94]
MONAT = radio.MONAT
ZH = radio.ZH


def lesen(pfad, leer):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (OSError, ValueError):
        return leer


def schreiben(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad + ".neu", "w") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(pfad + ".neu", pfad)


def tag(t):
    return dt.datetime.fromtimestamp(t, ZH).date()


# ---------------------------------------------------------------- Sammeln (jede Nacht)
def sammeln(d):
    s = lesen(TORE, {"ab": None, "spiele": {}})
    top = set(int(x) for x in d.get("top", []))
    neu = 0
    for sp in d.get("spiele", []):
        if int(sp["l"]) not in top or sp.get("s") not in FERTIG or sp.get("gh") is None:
            continue
        tore = [{"wer": t.get("wer"), "seite": t.get("seite"), "art": t.get("art") or ""}
                for t in d.get("tore", {}).get(str(sp["id"]), []) if t.get("wer")]
        if str(sp["id"]) not in s["spiele"]:
            neu += 1
        s["spiele"][str(sp["id"])] = {"l": int(sp["l"]), "t": sp["t"], "h": sp["h"], "a": sp["a"],
                                      "gh": sp["gh"], "ga": sp["ga"], "tore": tore}
    if s["spiele"] and not s["ab"]:
        s["ab"] = min(tag(x["t"]) for x in s["spiele"].values()).isoformat()
    grenze = time.time() - 30 * 86400
    s["spiele"] = {k: v for k, v in s["spiele"].items() if v["t"] >= grenze}
    schreiben(TORE, s)
    return s, neu


# ---------------------------------------------------------------- Ausgabe
def liganame(d, lid):
    return radio.liganame(d, lid)


def resultate(d, archiv, von, bis):
    """Alle erfassten Resultate der Woche (Archiv + aktuelle Daten), ohne Doppel."""
    gesehen, aus = set(), []
    quellen = [(z[0], z[1], z[2], z[3], z[4], z[5], z[6], z[7]) for z in archiv.get("spiele", []) if len(z) >= 8]
    for sp in d.get("spiele", []):
        if sp.get("s") in FERTIG and sp.get("gh") is not None:
            quellen.append((sp["l"], sp["t"], sp["h"], sp["a"], sp["gh"], sp["ga"], None, None))
    for l, t, h, a, gh, ga, kh, ka in quellen:
        l = int(l)
        if l not in LIGEN or not (von <= tag(t) <= bis):
            continue
        k = (l, tag(t), kh or h, ka or a)
        k2 = (l, tag(t), h, a)
        if k in gesehen or k2 in gesehen:
            continue
        gesehen.update({k, k2})
        aus.append({"l": l, "t": t, "h": h, "a": a, "gh": gh, "ga": ga})
    return aus


def satz_sieg(r, d):
    if r["gh"] == r["ga"]:
        return "%s und %s spielen %d:%d unentschieden (%s)." % (r["h"], r["a"], r["gh"], r["ga"], liganame(d, r["l"]))
    if r["gh"] > r["ga"]:
        return "%s gewinnt %d:%d gegen %s (%s)." % (r["h"], r["gh"], r["ga"], r["a"], liganame(d, r["l"]))
    return "%s gewinnt %d:%d bei %s (%s)." % (r["a"], r["ga"], r["gh"], r["h"], liganame(d, r["l"]))


def ausgabe(d, archiv, kal, prog, sammlung, heute):
    von = heute - dt.timedelta(days=heute.weekday() + 7)
    bis = von + dt.timedelta(days=6)
    kw = von.isocalendar()[1]
    res = resultate(d, archiv, von, bis)
    rang = {l: i for i, l in enumerate(LIGEN)}
    artikel = []
    # Schlagzeile: hoechster Sieg der Woche
    siege = [r for r in res if r["gh"] != r["ga"]]
    schlag = None
    if siege:
        schlag = max(siege, key=lambda r: (abs(r["gh"] - r["ga"]), r["gh"] + r["ga"], -rang[r["l"]]))
        m = abs(schlag["gh"] - schlag["ga"])
        titel = "Kantersieg!" if m >= 4 else "Deutlicher Sieg!" if m == 3 else "Knappe Sache!"
        artikel.append({"art": "schlagzeile", "titel": titel, "text": satz_sieg(schlag, d), "liga": schlag["l"]})
    fest = max(res, key=lambda r: (r["gh"] + r["ga"], -rang[r["l"]]), default=None)
    if fest and fest is not schlag and fest["gh"] + fest["ga"] >= 5:
        artikel.append({"art": "torfestival", "titel": "Torfestival",
                        "text": "%d Tore in einem Spiel: %s" % (fest["gh"] + fest["ga"], satz_sieg(fest, d))})
    # Ueberraschung der Woche: das Resultat mit der kleinsten Chance laut Rechenmodell
    try:
        import auswahl
        import highlights
        ohne = auswahl.abgewaehlt("ueberraschung")
        beginn, ende = (int(dt.datetime.combine(x, dt.time(), ZH).timestamp()) for x in (von, bis + dt.timedelta(days=1)))
        wow = highlights.ueberraschungen(d, [z for z in lesen(os.path.join(SAMMLUNG, "modell-tipps.json"), []) if z[0] not in ohne], beginn, ende, 1)
    except Exception as e:  # die Zeitung erscheint auch ohne
        print("Zeitung: Ueberraschung fehlt (%r)." % e)
        wow = []
    if wow:
        artikel.append({"art": "ueberraschung", "titel": "Überraschung der Woche", "spiel": wow[0]})
    # Torjaeger der Woche (nur erfasste Torschuetzen)
    zaehler = {}
    for sp in sammlung["spiele"].values():
        if not (von <= tag(sp["t"]) <= bis) or sp["l"] not in LIGEN:
            continue
        for t in sp["tore"]:
            if t["art"] == "Eigentor":
                continue
            team = sp["h"] if t["seite"] == "h" else sp["a"]
            k = (t["wer"], team)
            zaehler[k] = zaehler.get(k, 0) + 1
    torj = sorted(({"name": n, "team": tm, "tore": z} for (n, tm), z in zaehler.items()), key=lambda x: (-x["tore"], x["name"]))[:3]
    if torj:
        artikel.append({"art": "torjaeger", "titel": "Torjäger der Woche", "liste": torj})
    # Schweiz
    ch = sorted((r for r in res if r["l"] == 207), key=lambda r: r["t"])
    tab = (d.get("tabellen") or {})
    ch_text = []
    for lid in (207, 208):
        g = ((tab.get(str(lid)) or {}).get("gruppen") or [[]])[0]
        if g:
            ch_text.append("In der %s führt %s mit %s Punkten." % (liganame(d, lid), g[0]["team"], g[0]["pkt"]))
    if ch or ch_text:
        artikel.append({"art": "schweiz", "titel": "Schweizer Ecke", "resultate": [
            {"h": r["h"], "a": r["a"], "gh": r["gh"], "ga": r["ga"]} for r in ch], "text": " ".join(ch_text)})
    # Tabellenspitze der grossen Ligen
    spitze = []
    for lid in SPITZE:
        g = ((tab.get(str(lid)) or {}).get("gruppen") or [[]])[0]
        if len(g) >= 2:
            spitze.append({"liga": liganame(d, lid), "team": g[0]["team"], "pkt": g[0]["pkt"],
                           "abstand": g[0]["pkt"] - g[1]["pkt"], "zweiter": g[1]["team"]})
    if spitze:
        artikel.append({"art": "spitze", "titel": "Ganz oben", "liste": spitze})
    # Meister-Chancen aus der Simulation
    pl = (prog.get("ligen") or {})
    favoriten, beweger = [], None
    for lid in [207] + SPITZE:
        l = pl.get(str(lid))
        if not l:
            continue
        f = max(l["teams"], key=lambda t: t["p1"])
        favoriten.append({"liga": l["name"], "team": f["team"], "p1": f["p1"]})
        for t in l["teams"]:
            if t.get("vor") is not None:
                diff = t["p1"] - t["vor"]
                if abs(diff) >= 3 and (beweger is None or abs(diff) > abs(beweger["diff"])):
                    beweger = {"liga": l["name"], "team": t["team"], "vor": t["vor"], "jetzt": t["p1"], "diff": round(diff, 1)}
    if favoriten:
        artikel.append({"art": "meister", "titel": "Wer wird Meister?", "liste": favoriten, "beweger": beweger})
    # Vorschau: Spiele zwischen Teams der Top 6 in den naechsten 7 Tagen
    top6 = {}
    for lid, T in tab.items():
        g = (T.get("gruppen") or [[]])[0]
        if len(g) >= 10 and lid != "2":
            top6[int(lid)] = {radio_key(r["team"]): r["rang"] for r in g[:6]}
    start = dt.datetime.combine(heute, dt.time(), ZH).timestamp()
    vorschau = []
    for z in sorted(kal.get("spiele", []), key=lambda z: z[2]):
        if start <= z[2] < start + 7 * 86400 and z[1] in top6 and z[5] in top6[z[1]] and z[6] in top6[z[1]]:
            vorschau.append({"t": z[2], "h": z[3], "a": z[4], "liga": liganame(d, z[1]),
                             "rh": top6[z[1]][z[5]], "ra": top6[z[1]][z[6]], **({"zo": 1} if len(z) > 8 else {})})
    if vorschau:
        artikel.append({"art": "vorschau", "titel": "Topspiele dieser Woche", "liste": vorschau[:6]})
    tore = sum(r["gh"] + r["ga"] for r in res)
    zahlen = {"spiele": len(res), "tore": tore}
    erfasst_ab = sammlung.get("ab")
    hinweis = ""
    if torj and erfasst_ab and erfasst_ab > von.isoformat():
        hinweis = "Die Torschützen sammelt der Computer erst seit dem %s, der Torjäger der Woche ist deshalb noch unvollständig." % datum_text(dt.date.fromisoformat(erfasst_ab))
    z = {"datum": heute.isoformat(), "kw": kw, "von": von.isoformat(), "bis": bis.isoformat(),
         "titel": "Ausgabe KW %d · %s bis %s" % (kw, datum_text(von, jahr=False), datum_text(bis)),
         "artikel": artikel, "zahlen": zahlen, "hinweis": hinweis}
    z["sprechtext"] = sprechtext(z)
    return z


def radio_key(name):
    import quellen
    return quellen.norm(name)


def datum_text(d, jahr=True):
    return "%d. %s%s" % (d.day, MONAT[d.month - 1], " %d" % d.year if jahr else "")


# ---------------------------------------------------------------- Wochen-Radio
def ergebnis_wort(gh, ga):
    return radio.stand(gh, ga)


def sprechtext(z):
    n, zahl = radio.name, radio.zahl
    t = ["Hallo und willkommen zum Wochen-Radio von Flurin Fussball! Heute blicken wir auf die Woche vom %s bis %s zurück." % (
        datum_text(dt.date.fromisoformat(z["von"]), jahr=False), datum_text(dt.date.fromisoformat(z["bis"]), jahr=False))]
    for a in z["artikel"]:
        if a["art"] in ("schlagzeile", "torfestival"):
            satz = a["text"]
            satz = __import__("re").sub(r"(\d+):(\d+)", lambda m: ergebnis_wort(int(m.group(1)), int(m.group(2))), satz)
            satz = __import__("re").sub(r"\b(\d+) Tore\b", lambda m: zahl(int(m.group(1))) + " Tore", satz)
            t.append(("Die Schlagzeile der Woche: " if a["art"] == "schlagzeile" else "Und ein echtes Torfestival: ") + satz.replace(" (", ", in der ").replace(").", "."))
        elif a["art"] == "ueberraschung":
            s = a["spiel"]
            t.append("Die Überraschung der Woche: %s gegen %s, %s. Der Computer gab diesem Ausgang nur %s Prozent." % (
                n(s[2]), n(s[3]), ergebnis_wort(s[4], s[5]), zahl(round(s[9]))))
        elif a["art"] == "torjaeger":
            l = a["liste"]
            t.append("Der Torjäger der Woche heisst %s von %s mit %s %s." % (l[0]["name"], n(l[0]["team"]), zahl(l[0]["tore"]), "Tor" if l[0]["tore"] == 1 else "Toren"))
        elif a["art"] == "schweiz":
            if a["resultate"]:
                t.append("Ab in die Schweiz! " + " ".join("%s gegen %s: %s." % (n(r["h"]), n(r["a"]), ergebnis_wort(r["gh"], r["ga"])) for r in a["resultate"][:6]))
            if a["text"]:
                t.append(__import__("re").sub(r"\b(\d+) Punkten", lambda m: zahl(int(m.group(1))) + " Punkten", a["text"]))
        elif a["art"] == "meister" and a.get("beweger"):
            b = a["beweger"]
            t.append("Im Meister-Rechner gab es diese Woche die grösste Bewegung bei %s: Die Chance auf Platz eins %s von %s auf %s Prozent." % (
                n(b["team"]), "steigt" if b["diff"] > 0 else "sinkt", zahl(round(b["vor"])), zahl(round(b["jetzt"]))))
        elif a["art"] == "vorschau":
            l = a["liste"][:3]
            t.append("Diese Woche freuen wir uns auf " + ", ".join("%s gegen %s" % (n(x["h"]), n(x["a"])) for x in l[:-1]) +
                     (" und " if len(l) > 1 else "") + "%s gegen %s." % (n(l[-1]["h"]), n(l[-1]["a"])))
    if z["zahlen"]["spiele"]:
        t.append("In den erfassten Spielen fielen %s Tore in %s Spielen." % (zahl(z["zahlen"]["tore"]), zahl(z["zahlen"]["spiele"])))
    t.append("Das war das Wochen-Radio. Die ganze Zeitung findest du bei den Resultaten. Tschüss und bis nächste Woche!")
    return " ".join(t)


def main():
    heute = dt.datetime.now(ZH).date()
    d = lesen(DATEN, {})
    sammlung, neu = sammeln(d)
    alt = lesen(ZIEL, {})
    von = (heute - dt.timedelta(days=heute.weekday() + 7)).isoformat()
    if alt.get("von") == von and "--neu" not in sys.argv:
        print("Zeitung: %d Spiele gesammelt, Ausgabe KW %s gibt es schon." % (neu, alt.get("kw")))
        return
    z = ausgabe(d, lesen(ARCHIV, {}), lesen(KALENDER, {}), lesen(PROGNOSE, {}), sammlung, heute)
    schreiben(ZIEL, z)
    print("Zeitung: Ausgabe KW %d mit %d Artikeln." % (z["kw"], len(z["artikel"])))


if __name__ == "__main__":
    main()
