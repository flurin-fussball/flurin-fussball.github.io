#!/usr/bin/env python3
"""Stadion-Weltkarte: Heimstadion jedes Vereins aus den Tabellen (Ort, Plaetze) -> stadien.json

Quelle: Infobox des Vereinsartikels auf Wikipedia (en) nennt das aktuelle Stadion; Koordinaten vom Stadionartikel,
sonst Wikidata (P115 -> P625). Jeder Verein wird alle 30 Tage neu geprueft, neue Vereine sofort.
stadien.json: {"vereine": {schluessel: [Laenge, Breite, Stadion, Ort, Plaetze|null, 1 falls nur ungefaehr]}, "geprueft": {schluessel: [Datum, Artikel]}}
"""
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quellen  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZIEL = os.path.join(REPO, "stadien.json")
WP = "https://en.wikipedia.org/w/api.php?action=query&format=json&formatversion=2&redirects=1&"
WD = "https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&"
TAGE = 30
# In der Champions-League-Tabelle verweist Wikipedia bei einzelnen Vereinen auf den Landesverband statt auf den Verein
ARTIKEL = {"shakhtar donetsk": "FC Shakhtar Donetsk", "viking": "Viking FK", "bod glimt": "FK Bodø/Glimt",
           "sabah": "Sabah FC (Azerbaijan)", "slovan bratislava": "ŠK Slovan Bratislava"}
ORTE = {"sabah": "Masazır"}   # auf Wikidata falsch uebersetzt


def holen(url):
    d = quellen._get(url, pause=0.6)
    if not d:
        raise RuntimeError("keine Antwort: " + url[:60])
    return d


def seiten(titel, prop, extra=""):
    """Wikipedia-Titel -> Seite (Umleitungen aufgeloest)."""
    aus = {}
    titel = sorted(set(titel))
    for st in quellen._stapel(titel, 50):
        basis = WP + "prop=" + prop + extra + "&titles=" + urllib.parse.quote("|".join(st))
        umweg, da, weiter = {}, {}, ""
        while True:
            d = holen(basis + weiter)
            for x in d["query"].get("normalized", []) + d["query"].get("redirects", []):
                umweg[x["from"]] = x["to"]
            for p in d["query"].get("pages", []):
                da.setdefault(p["title"], {}).update(p)
            if "continue" not in d:
                break
            weiter = "".join("&%s=%s" % (k, urllib.parse.quote(str(v))) for k, v in d["continue"].items())
        for t in st:
            z = t
            for _ in range(3):
                z = umweg.get(z, z)
            if z in da and not da[z].get("missing"):
                aus[t] = da[z]
    return aus


def entitaeten(ids, props="claims|labels"):
    aus = {}
    for st in quellen._stapel(sorted(set(i for i in ids if i)), 50):
        aus.update(holen(WD + "props=" + urllib.parse.quote(props) + "&languages=de%7Cen&ids=" + "|".join(st)).get("entities", {}))
    return aus


def aktuelle(ent, prop):
    """Gueltige Angaben: bevorzugte zuerst, ohne beendete (P582), neuster Beginn zuerst."""
    liste = []
    for c in (ent.get("claims") or {}).get(prop) or []:
        if c.get("rank") == "deprecated" or "P582" in (c.get("qualifiers") or {}):
            continue
        try:
            wert = c["mainsnak"]["datavalue"]["value"]
        except KeyError:
            continue
        seit = ""
        for q in ("P580", "P585"):
            for x in (c.get("qualifiers") or {}).get(q) or []:
                seit = max(seit, ((x.get("datavalue") or {}).get("value") or {}).get("time", ""))
        liste.append((c.get("rank") == "preferred", seit, wert))
    liste.sort(key=lambda x: x[:2], reverse=True)
    return [x[2] for x in liste]


def lage(ent):
    w = aktuelle(ent or {}, "P625")
    return (w[0]["longitude"], w[0]["latitude"]) if w else None


def km(a, b):
    x = math.radians(a[0] - b[0]) * math.cos(math.radians((a[1] + b[1]) / 2))
    return 6371 * math.hypot(x, math.radians(a[1] - b[1]))


def label(ent):
    l = ent.get("labels") or {}
    return (l.get("de") or l.get("en") or {}).get("value", "")


def infobox(text):
    """(Stadionartikel, Anzeigename, Plaetze) aus der Infobox des Vereins"""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<ref[^>/]*/>|<ref.*?</ref>", "", text, flags=re.S)
    m = re.search(r"\|\s*(?:ground|stadium)\s*=[ \t]*([^\n]*(?:\n(?!\s*[|}])[^\n]*)*)", text)
    if not m:
        return None, "", None
    feld = m.group(1).replace("{{!}}", "|")
    rot = re.match(r"\s*\{\{ill\|([^|}]+)", feld)   # Stadion ohne eigenen englischen Artikel
    if rot:
        links = [(rot.group(1), "")]
    else:
        links = re.findall(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]", feld)
    links = [x for x in links if not x[0].lower().startswith(("file:", "image:"))]
    k = re.search(r"\|\s*capacity\s*=\s*(?:\{\{[^|}]*\|)?\s*([\d][\d,.' ]{2,9})", text)
    platz = int(re.sub(r"\D", "", k.group(1))) if k else None
    if platz is not None and not 200 <= platz <= 200000:
        platz = None
    return (links[0][0].strip(), (links[0][1] or links[0][0]).split("|")[0].strip(), platz) if links else (None, "", platz)


def vereine(d):
    aus = {}
    for T in (d.get("tabellen") or {}).values():
        if T.get("national"):
            continue
        for g in T.get("gruppen", []):
            for r in g:
                k = quellen.norm(r["team"])
                titel = r.get("wiki")
                if not titel or quellen.VERBAND.search(titel):
                    titel = ARTIKEL.get(k)
                if titel:
                    aus.setdefault(k, titel)
    return aus


def main():
    with open(os.path.join(REPO, "daten.json"), encoding="utf-8") as f:
        alle = vereine(json.load(f))
    alt = {"vereine": {}, "geprueft": {}}
    if os.path.exists(ZIEL):
        with open(ZIEL, encoding="utf-8") as f:
            alt = json.load(f)
    heute = dt.date.today()

    def faellig(k, titel):
        g = alt["geprueft"].get(k)
        return not g or g[1] != titel or (heute - dt.date.fromisoformat(g[0])).days >= TAGE
    offen = {k: t for k, t in alle.items() if faellig(k, t)}
    if not offen:
        print("Stadien: %d Vereine, nichts zu pruefen." % len(alt["vereine"]))
        return
    clubs = seiten(offen.values(), "revisions|pageprops", "&rvprop=content&rvslots=main&ppprop=wikibase_item")
    box, qid = {}, {}
    for t, p in clubs.items():
        text = ((p.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content") or "")
        box[t] = infobox(text)
        qid[t] = (p.get("pageprops") or {}).get("wikibase_item")
    stadionseiten = seiten([b[0] for b in box.values() if b[0]], "coordinates|pageprops", "&colimit=500&ppprop=wikibase_item")
    club_ent = entitaeten(qid.values())
    heim = {}
    for t, q in qid.items():   # Stadion: Infobox, sonst Wikidata
        s = stadionseiten.get(box[t][0]) if box[t][0] else None
        v = (s.get("pageprops") or {}).get("wikibase_item") if s else None
        if not v:
            w = aktuelle(club_ent.get(q) or {}, "P115")
            v = w[0].get("id") if w else None
        heim[t] = v
    stad_ent = entitaeten(heim.values())
    ort_id = {}
    for t, v in heim.items():
        w = aktuelle(club_ent.get(qid[t]) or {}, "P159") + aktuelle(stad_ent.get(v) or {}, "P131")
        ort_id[t] = [x.get("id") for x in w if x.get("id")]
    orte = entitaeten([x for w in ort_id.values() for x in w])
    gefunden = 0
    for k, t in offen.items():
        alt["geprueft"][k] = [heute.isoformat(), t]
        if t not in clubs:
            continue
        b, ent = box[t], stad_ent.get(heim[t]) or {}
        s = stadionseiten.get(b[0]) if b[0] else None
        ko = ((s or {}).get("coordinates") or [None])[0]
        punkt = (ko["lon"], ko["lat"]) if ko else None
        if not punkt:
            w = aktuelle(ent, "P625")
            punkt = (w[0]["longitude"], w[0]["latitude"]) if w else None
        ungefaehr = bool(b[0]) and not s   # Name aus der Infobox, Punkt vom Stadion laut Wikidata
        if not punkt:   # sonst wenigstens der Ort
            punkt, ungefaehr = next((lage(orte.get(o)) for o in ort_id[t] if lage(orte.get(o))), None), True
        name = b[1] or label(ent)
        if re.search(r"Stad[iı]um", name) and "Stadion" in label(ent) and "Londoner" not in label(ent):   # deutscher Name, wo es einen gibt
            name = label(ent)
        if not punkt or not name:
            alt["vereine"].pop(k, None)
            continue
        # Ort: Vereinssitz, ausser das Stadion liegt weit weg (Shakhtar Donetsk spielt in Lwiw)
        ort = ORTE.get(k) or next((label(orte[o]) for o in ort_id[t] if o in orte and label(orte[o])
                                   and (not lage(orte[o]) or km(lage(orte[o]), punkt) < 40)), "")
        if ort.startswith("London Borough"):
            ort = "London"
        platz = b[2]
        if not platz:
            w = aktuelle(ent, "P1083")
            platz = int(float(w[0]["amount"])) if w else None
        alt["vereine"][k] = [round(punkt[0], 4), round(punkt[1], 4), name.replace("''", ""), ort, platz] + ([1] if ungefaehr else [])
        gefunden += 1
    with open(ZIEL + ".neu", "w", encoding="utf-8") as f:
        json.dump(alt, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(ZIEL + ".neu", ZIEL)
    print("Stadien: %d von %d geprueften Vereinen gefunden, total %d." % (gefunden, len(offen), len(alt["vereine"])))


if __name__ == "__main__":
    main()
