#!/usr/bin/env python3
"""Statistik und Rechenmodell fuer Team-Duell, Computer-Tipp und «Wer wird Meister?».

Quellen:
  football-data.co.uk   Resultate seit 2019, grosse Ligen mit Schuessen aufs Tor und «erwarteten Toren» (xG).
                        Aus den Durchschnitts-Quoten frueherer Spiele wird nur gelesen, wer Favorit war. Quoten werden
                        nirgends angezeigt oder veroeffentlicht.
  Wikipedia             Challenge League: Resultate-Kreuztabellen (ohne Datum) dieser und der letzten Saison.
  OpenLigaDB            Champions League seit 2024.
  archiv.json           Resultate der letzten Tage (API-Football), bis sie in den Dateien oben stehen.
  openfootball/europe   Restlicher Spielplan der Super League (CC0), kommt in kalender.json dazu.

Modell: Jedes Team hat eine Angriffs- und eine Abwehrstaerke. Vor jedem Spiel ergeben sie die erwarteten Tore
(mit Heimvorteil), nach jedem Spiel werden sie ein kleines Stueck angepasst: haelftig nach Toren, haelftig nach
Torchancen (wo bekannt), dazu nach der Einschaetzung der Fachleute vor jenem Spiel (markt_tore). So zaehlen auch die letzten Saisons, neue Spiele aber mehr als alte.
Die Einstellungen (HAUPT, OHNE_SCHUESSE) sind an den Saisons bis 2024/25 abgestimmt.

Schreibt statistik/index.json, statistik/<Liga>.json und ergaenzt kalender.json.
"""
import concurrent.futures
import csv
import datetime as dt
import html
import io
import json
import math
import os
import re
import sys
import time
import urllib.parse

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path.insert(0, HIER)
import quellen  # noqa: E402

ORDNER = os.path.join(REPO, "statistik")
SAMMLUNG = os.environ.get("FF_SAMMLUNG", os.path.expanduser("~/.local/share/flurin-fussball"))
LAGER = os.path.join(SAMMLUNG, "resultate")
AB_SAISON = 2019
FD = "https://www.football-data.co.uk/"
HAUPTLIGEN = {"E0": 39, "E1": 40, "SC0": 179, "D1": 78, "D2": 79, "SP1": 140, "I1": 135, "F1": 61, "N1": 88,
              "P1": 94, "B1": 144, "T1": 203, "G1": 197}
WEITERE = {"SWZ": 207, "AUT": 218, "DNK": 119, "POL": 106, "USA": 253, "BRA": 71, "JPN": 98}
LAND = {40: 39, 79: 78, 208: 207}          # zweithoechste Liga -> hoechste Liga im gleichen Land
ZWEITE = set(LAND)
HAUPT = {"km": 0.2, "k": 0.0125, "reg": 0.0, "neu": 0.2, "rho": -0.08}
OHNE_SCHUESSE = {"km": 0.2, "k": 0.0125, "reg": 0.1, "neu": 0.1, "rho": -0.1}
WECHSEL = 0.4                              # Unterschied zwischen erster und zweiter Liga (Angriff und Abwehr)
# Staerke der Ligen im Vergleich, geschaetzt aus den Champions-League-Spielen der Saisons 2024/25 und 2025/26.
# Ligen ohne solche Spiele stehen nicht hier (Vergleich dann nur grob, mit 0 gerechnet).
LIGA_STAERKE = {39: 0.44, 61: 0.29, 140: 0.26, 78: 0.23, 135: 0.12, 94: -0.03, 203: -0.07, 88: -0.10, 144: -0.10,
                119: -0.12, 179: -0.18, 197: -0.18, 207: -0.29, 218: -0.32}
FREMD = 0.06                               # Champions-League-Teams aus Ligen ohne Resultate-Datei

# Schreibweise bei football-data.co.uk -> Schluessel in unserer Tabelle, wo es nicht von selbst passt
NAMEN = {
    39: {"Man United": "manchester united", "Man City": "manchester city", "Nott'm Forest": "nottingham forest"},
    40: {"West Brom": "west bromwich albion", "QPR": "queens park rangers"},
    179: {"Hearts": "heart of midlothian"},
    78: {"Ein Frankfurt": "eintracht frankfurt"},
    140: {"La Coruna": "deportivo a coruna", "Ath Madrid": "atletico madrid", "Ath Bilbao": "athletic bilbao"},
    61: {"Paris SG": "paris saint germain"},
    88: {"Nijmegen": "nec"},
    94: {"Sp Lisbon": "sporting cp"},
    144: {"St. Gilloise": "union sg", "Oud-Heverlee Leuven": "oh leuven"},
    203: {"Buyuksehyr": "basaksehir"},
    218: {"A. Lustenau": "austria lustenau"},
    119: {"Odense": "ob", "Aarhus": "agf"},
    106: {"Wisla": "wisa krakow", "Zaglebie": "zagebie lubin"},
    253: {"Los Angeles Galaxy": "la galaxy"},
    71: {"Atletico-MG": "atletico mineiro", "Athletico-PR": "athletico paranaense"},
    98: {"Urawa Reds": "urawa red diamonds"},
}
# Champions League (OpenLigaDB schreibt deutsch) -> (Liga, Name bei football-data.co.uk)
CL_NAMEN = {
    "aek athen": (197, "AEK"), "ajax": (88, "Ajax"), "ajax amsterdam": (88, "Ajax"), "arsenal": (39, "Arsenal"),
    "aston villa": (39, "Aston Villa"), "atalanta bergamo": (135, "Atalanta"), "atletico madrid": (140, "Ath Madrid"),
    "barcelona": (140, "Barcelona"), "bayer leverkusen": (78, "Leverkusen"), "bayern munich": (78, "Bayern Munich"),
    "benfica lissabon": (94, "Benfica"), "sl benfica": (94, "Benfica"), "betis": (140, "Betis"),
    "bologna": (135, "Bologna"), "brugge": (144, "Club Brugge"), "celtic glasgow": (179, "Celtic"),
    "chelsea": (39, "Chelsea"), "como": (135, "Como"), "dortmund": (78, "Dortmund"),
    "eintracht frankfurt": (78, "Ein Frankfurt"), "fenerbahce": (203, "Fenerbahce"),
    "feyenoord rotterdam": (88, "Feyenoord"), "galatasaray istanbul": (203, "Galatasaray"), "girona": (140, "Girona"),
    "inter mailand": (135, "Inter"), "juventus turin": (135, "Juventus"), "kopenhagen": (119, "FC Copenhagen"),
    "lask": (218, "LASK"), "lens": (61, "Lens"), "lille osc": (61, "Lille"), "osc lille": (61, "Lille"),
    "liverpool": (39, "Liverpool"), "madrid": (140, "Real Madrid"), "manchester city": (39, "Man City"),
    "manchester united": (39, "Man United"), "milan": (135, "Milan"), "monaco": (61, "Monaco"),
    "napoli": (135, "Napoli"), "neapel": (135, "Napoli"), "newcastle united": (39, "Newcastle"),
    "olympiakos piraus": (197, "Olympiakos"), "olympique marseille": (61, "Marseille"),
    "paris saint germain": (61, "Paris SG"), "paris st germain": (61, "Paris SG"), "porto": (94, "Porto"),
    "psv eindhoven": (88, "PSV Eindhoven"), "puntigamer sturm graz": (218, "Sturm Graz"),
    "rb leipzig": (78, "RB Leipzig"), "red bull salzburg": (218, "Salzburg"), "rom": (135, "Roma"),
    "sporting cp": (94, "Sp Lisbon"), "stade brest": (61, "Brest"), "stuttgart": (78, "Stuttgart"),
    "tottenham": (39, "Tottenham"), "union saint gilloise": (144, "St. Gilloise"), "villareal": (140, "Villarreal"),
    "villarreal": (140, "Villarreal"), "young boys": (207, "Young Boys"),
}
CL_FREMDE = {"slavia prag": "slavia prague", "sparta prag": "sparta prague"}
SPIELPLAN_CH = {"sankt gallen": "st gallen", "grasshoppers": "grasshopper"}


# ------------------------------------------------------------------ Holen
def _lesen(pfad):
    try:
        with open(pfad, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def holen(name, url, frisch, gueltig):
    """Datei aus dem Lager; frisch=True holt neu und behaelt bei einem Fehler die alte Fassung."""
    pfad = os.path.join(LAGER, name)
    alt = _lesen(pfad)
    if gueltig is None or (alt is not None and not frisch):   # None: nur aus dem Lager lesen
        return alt
    roh = quellen._get(url, pause=0.4, als_json=False, versuche=2)
    text = roh.decode("utf-8-sig", "replace") if roh else None
    if not text or not gueltig(text):
        print("  Statistik: %s nicht geholt%s." % (name, ", nehme die letzte Fassung" if alt else ""))
        return alt
    os.makedirs(LAGER, exist_ok=True)
    with open(pfad + ".neu", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(pfad + ".neu", pfad)
    return text


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _zeit(datum, uhr):
    """Datum und Uhrzeit bei football-data.co.uk sind britische Zeit."""
    t, m, j = (int(x) for x in datum.split("/"))
    try:
        hh, mm = (int(x) for x in (uhr or "15:00").split(":")[:2])
    except ValueError:
        hh, mm = 15, 0
    return int(dt.datetime(j + 2000 if j < 100 else j, m, t, hh, mm, tzinfo=dt.timezone.utc).timestamp())


def spiel(lid, saison, t, h, a, gh, ga, extra=(None,) * 4, datiert=True, markt=None):
    """h und a sind Team-Kennungen (Liga des Landes, Name)."""
    return {"l": lid, "s": saison, "t": t, "h": h, "a": a, "gh": gh, "ga": ga, "sh": extra[0], "sa": extra[1],
            "xh": extra[2], "xa": extra[3], "datiert": datiert, "markt": markt}


def vorladen(jahr):
    """Fehlende und aktuelle Dateien gleichzeitig holen (hoechstens vier auf einmal), sonst dauert es zu lange."""
    auftraege = [("%s_%d.csv" % (k, s), FD + "mmz4281/%02d%02d/%s.csv" % (s % 100, (s + 1) % 100, k), s == jahr,
                  lambda x: "HomeTeam" in x[:200]) for s in range(AB_SAISON, jahr + 1) for k in HAUPTLIGEN]
    auftraege += [("%s.csv" % k, FD + "new/%s.csv" % k, True, lambda x: x.startswith("Country")) for k in WEITERE]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda a: holen(*a), auftraege))


def markt_vorsprung(z, feld):
    """Erwarteter Vorsprung des Heimteams (Chance Heimsieg minus Chance Auswaertssieg) aus den Schnitt-Quoten."""
    q = [_f(z.get(feld + x)) for x in "HDA"]
    if not all(q) or min(q) <= 1:
        return None
    w = [1 / x for x in q]
    return (w[0] - w[2]) / sum(w)


def resultate_fd(jahr):
    vorladen(jahr)
    aus = []
    for s in range(AB_SAISON, jahr + 1):
        for k, lid in HAUPTLIGEN.items():
            text = holen("%s_%d.csv" % (k, s), FD + "mmz4281/%02d%02d/%s.csv" % (s % 100, (s + 1) % 100, k),
                         False, None)
            land = LAND.get(lid, lid)
            for z in csv.DictReader(io.StringIO(text or "")):
                if not z.get("FTHG") or not z.get("FTAG"):
                    continue
                aus.append(spiel(lid, s, _zeit(z["Date"], z.get("Time")), (land, z["HomeTeam"].strip()),
                                 (land, z["AwayTeam"].strip()), int(z["FTHG"]), int(z["FTAG"]),
                                 (_f(z.get("HST")), _f(z.get("AST")), _f(z.get("HxG")), _f(z.get("AxG"))),
                                 markt=markt_vorsprung(z, "Avg")))
    for k, lid in WEITERE.items():
        text = holen("%s.csv" % k, FD + "new/%s.csv" % k, False, None)
        for z in csv.DictReader(io.StringIO(text or "")):
            if not z.get("HG") or not z.get("AG") or int(z["Season"][:4]) < AB_SAISON:
                continue
            aus.append(spiel(lid, int(z["Season"][:4]), _zeit(z["Date"], z.get("Time")), (lid, z["Home"].strip()),
                             (lid, z["Away"].strip()), int(z["HG"]), int(z["AG"]), markt=markt_vorsprung(z, "AvgC")))
    return aus


def kreuztabellen(text):
    """Resultate aus den Kreuztabellen «Home \\ Away»: Liste von (Heim, Gast, Tore, Tore)."""
    aus = []
    for m in re.finditer(r"Home \\ Away", text):
        tab = text[text.rfind("<table", 0, m.start()):text.find("</table>", m.start())]
        zeilen = []
        for tr in re.findall(r"<tr.*?</tr>", tab, re.S):
            tr = re.sub(r"<(style|sup)\b.*?</\1>", "", tr, flags=re.S)
            zeilen.append([html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", tr, re.S)])
        namen = [z[0] for z in zeilen[1:]]
        for z in zeilen[1:]:
            if len(z) != len(namen) + 1:
                continue
            for gast, zelle in zip(namen, z[1:]):
                r = re.fullmatch(r"(\d+)[–-](\d+)", zelle)
                if r and gast != z[0]:
                    aus.append((z[0], gast, int(r.group(1)), int(r.group(2))))
    return aus


def resultate_challenge(jahr):
    aus = []
    for s in (jahr - 1, jahr):
        seite = "%d–%02d Swiss Challenge League" % (s, (s + 1) % 100)
        text = holen("CH2_%d.html" % s, "https://en.wikipedia.org/w/index.php?action=render&title=" + urllib.parse.quote(seite),
                     s == jahr, lambda x: "Home \\ Away" in x)
        for i, (h, a, x, y) in enumerate(kreuztabellen(text or "")):
            # ohne Datum: gleichmaessig ueber die Saison verteilt, nur fuer die Reihenfolge der Rechnung
            t = int(dt.datetime(s, 7, 25, tzinfo=dt.timezone.utc).timestamp()) + i
            aus.append(spiel(208, s, t, (207, ch_name(h)), (207, ch_name(a)), x, y, datiert=False))
    return aus


CH_GLEICH = {"grasshopper": "Grasshoppers", "lausanne sport": "Lausanne", "zurich": "Zurich", "st gallen": "St. Gallen"}


def ch_name(name):
    """Challenge-League-Name -> Schreibweise bei football-data.co.uk, damit Auf- und Absteiger ihre Werte behalten."""
    return CH_GLEICH.get(quellen.norm(name), name)


def resultate_cl(jahr):
    aus = []
    for s in range(2024, jahr + 1):
        for kurz in ("ucl", "ucl%d" % s):
            text = holen("%s_%d.json" % (kurz, s), "https://api.openligadb.de/getmatchdata/%s/%d" % (kurz, s),
                         s == jahr, lambda x: x.lstrip().startswith("["))
            fertig = [m for m in json.loads(text or "[]") if m.get("matchIsFinished")]
            for m in fertig:
                end = [r for r in (m.get("matchResults") or []) if r.get("resultTypeID") == 2]
                if not end:
                    continue
                t = int(dt.datetime.fromisoformat(m["matchDateTimeUTC"].replace("Z", "+00:00")).timestamp())
                aus.append(spiel(2, s, t, cl_kennung(m["team1"]["teamName"]), cl_kennung(m["team2"]["teamName"]),
                                 end[0]["pointsTeam1"], end[0]["pointsTeam2"]))
            if fertig:
                break
    return aus


def cl_kennung(name):
    k = quellen.norm(name)
    return CL_NAMEN.get(k) or (0, CL_FREMDE.get(k, k))


# ------------------------------------------------------------------ Modell
_FAK = [math.factorial(k) for k in range(11)]


def tore_raster(lh, la, rho=0.0, n=11):
    """Wahrscheinlichkeit jedes Resultats; rho macht 0:0 und 1:1 etwas haeufiger (Dixon und Coles)."""
    ph = [math.exp(-lh) * lh ** k / _FAK[k] for k in range(n)]
    pa = [math.exp(-la) * la ** k / _FAK[k] for k in range(n)]
    r = [[x * y for y in pa] for x in ph]
    r[0][0] *= 1 - lh * la * rho
    r[0][1] *= 1 + lh * rho
    r[1][0] *= 1 + la * rho
    r[1][1] *= 1 - rho
    return r


def chancen(lh, la, rho=0.0):
    """Chancen in Prozent: Heimsieg, Unentschieden, Auswaertssieg."""
    w = [0.0, 0.0, 0.0]
    for i, z in enumerate(tore_raster(lh, la, rho)):
        for j, p in enumerate(z):
            w[0 if i > j else 1 if i == j else 2] += p
    s = sum(w)
    return [100 * x / s for x in w]


def markt_tore(lh, la, vorsprung):
    """Um wie viel (log) das Verhaeltnis der erwarteten Tore verschoben werden muss, damit der Vorsprung stimmt."""
    x = 0.0
    for _ in range(3):
        w = chancen(lh * math.exp(x), la * math.exp(-x))
        x += max(-0.5, min(0.5, 1.1 * (vorsprung - (w[0] - w[2]) / 100)))
    return x


def einstellung(lid):
    return HAUPT if lid in HAUPTLIGEN.values() or lid == 2 else OHNE_SCHUESSE


class Modell:
    def __init__(self):
        self.a, self.d = {}, {}            # Angriff und Abwehr je Team, verglichen mit dem Schnitt der Liga
        self.liga = {}                     # Team -> aktuelle Liga
        self.mu = {2: [1.54, 1.15]}        # Liga -> [Tore Heimteam, Tore Gastteam]
        self.schuss = {}                   # Liga -> Tore pro Schuss aufs Tor
        self.tipps = []

    def basis(self, lid):
        return self.mu.setdefault(lid, [1.5, 1.2])

    def liga_staerke(self, team, lid):
        """Nur in der Champions League und zwischen Ligen: Unterschied der Ligen."""
        eigene = self.liga.get(team)
        if eigene in ZWEITE:
            return LIGA_STAERKE.get(LAND[eigene], 0.0) - WECHSEL
        return FREMD if eigene is None else LIGA_STAERKE.get(eigene, 0.0)

    def werte(self, team, lid):
        z = self.liga_staerke(team, lid) if lid == 2 else 0.0
        return self.a.get(team, 0.0) + z, self.d.get(team, 0.0) + z

    def erwartet(self, lid, h, a):
        m = self.basis(lid)
        (ah, dh), (aa, da) = self.werte(h, lid), self.werte(a, lid)
        return (min(6.0, max(0.15, m[0] * math.exp(ah - da))), min(6.0, max(0.15, m[1] * math.exp(aa - dh))))

    def saisonstart(self, lid, teams):
        e = einstellung(lid)
        alte = [t for t in teams if self.liga.get(t) == lid]
        ma = sum(self.a[t] for t in alte) / len(alte) if alte else 0.0
        md = sum(self.d[t] for t in alte) / len(alte) if alte else 0.0
        for t in teams:
            if t not in self.a:
                self.a[t], self.d[t] = (ma - e["neu"], md - e["neu"]) if alte else (0.0, 0.0)
            else:
                if self.liga[t] != lid:    # Auf- oder Absteiger
                    v = WECHSEL if lid in ZWEITE else -WECHSEL
                    self.a[t] += v
                    self.d[t] += v
                self.a[t] += e["reg"] * (ma - self.a[t])
                self.d[t] += e["reg"] * (md - self.d[t])
            self.liga[t] = lid

    def lernen(self, z, lh, la):
        lid, e, m = z["l"], einstellung(z["l"]), self.basis(z["l"])
        q = self.schuss.setdefault(lid, 0.32)
        x, y = z["gh"], z["ga"]
        if z["xh"] is not None and z["xa"] is not None:
            x, y = (x + z["xh"]) / 2, (y + z["xa"]) / 2
        elif z["sh"] is not None and z["sa"] is not None:
            x, y = (x + q * z["sh"]) / 2, (y + q * z["sa"]) / 2
        if z["sh"] is not None and z["sa"] is not None and z["sh"] + z["sa"]:
            self.schuss[lid] += 0.01 * ((z["gh"] + z["ga"]) / (z["sh"] + z["sa"]) - q)
        for t in (z["h"], z["a"]):
            self.a.setdefault(t, 0.0)
            self.d.setdefault(t, 0.0)
        self.a[z["h"]] += e["k"] * (x - lh)
        self.d[z["a"]] -= e["k"] * (x - lh)
        self.a[z["a"]] += e["k"] * (y - la)
        self.d[z["h"]] -= e["k"] * (y - la)
        if z["markt"] is not None and e["km"]:
            # Einschaetzung der Fachleute vor dem Spiel: gleiche Tore im Total, Vorsprung wie erwartet
            u = e["km"] * markt_tore(lh, la, z["markt"])
            self.a[z["h"]] += u
            self.d[z["h"]] += u
            self.a[z["a"]] -= u
            self.d[z["a"]] -= u
        m[0] += 0.004 * (z["gh"] - lh)
        m[1] += 0.004 * (z["ga"] - la)

    def rechnen(self, spiele):
        """Alle Spiele der Reihe nach. Jeder Tipp entsteht nur aus Spielen frueherer Tage."""
        kader = {}
        for z in spiele:
            if z["l"] != 2:
                kader.setdefault((z["l"], z["s"]), {}).update({z["h"]: 1, z["a"]: 1})
        gestartet, i = set(), 0
        spiele = sorted(spiele, key=lambda z: z["t"])
        while i < len(spiele):
            tag, j = spiele[i]["t"] // 86400, i
            while j < len(spiele) and spiele[j]["t"] // 86400 == tag:
                j += 1
            heute = spiele[i:j]
            for z in heute:
                k = (z["l"], z["s"])
                if z["l"] != 2 and k not in gestartet:
                    gestartet.add(k)
                    self.saisonstart(z["l"], list(kader[k]))
            erw = [self.erwartet(z["l"], z["h"], z["a"]) for z in heute]
            for z, (lh, la) in zip(heute, erw):
                self.tipps.append((z, lh, la))
                self.lernen(z, lh, la)
            i = j
        return self


# ------------------------------------------------------------------ Zuordnung zu unseren Tabellen
def zuordnen(lid, kennungen, tabelle):
    """{Team-Kennung: Schluessel in der Tabelle}. Unklare Namen bleiben weg, statt falsch zu raten."""
    offen, aus, fest = set(tabelle), {}, NAMEN.get(lid, {})
    for t in kennungen:
        k = fest.get(t[1], quellen.norm(t[1]))
        if k in offen:
            aus[t] = k
            offen.discard(k)
    for t in kennungen:
        if t not in aus:
            c = [k for k in offen if quellen.gleich(t[1], k)]
            if len(c) == 1:
                aus[t] = c[0]
                offen.discard(c[0])
    return aus


def tabellen_schluessel(d, lid):
    t = (d.get("tabellen") or {}).get(str(lid)) or {}
    return [quellen.norm(r["team"]) for g in t.get("gruppen", []) for r in g]


def zuordnung(d, spiele, jahr):
    """{Liga: {Kennung: Schluessel}} fuer die laufende Saison, Champions League eingeschlossen."""
    aus = {}
    for lid in sorted({z["l"] for z in spiele}, key=lambda x: x == 2):
        tab = tabellen_schluessel(d, lid)
        if not tab:
            continue
        saison = max(z["s"] for z in spiele if z["l"] == lid)
        kenn = list(dict.fromkeys(t for z in spiele if z["l"] == lid and z["s"] == saison for t in (z["h"], z["a"])))
        if lid != 2:
            aus[lid] = zuordnen(lid, kenn, tab)
            continue
        ziel, rest = {}, []
        for t in kenn:
            k = aus.get(t[0], {}).get(t)
            if k in tab:
                ziel[t] = k
            else:
                rest.append(t)
        frei = [k for k in tab if k not in ziel.values()]
        ziel.update(zuordnen(2, rest, frei))
        aus[2] = ziel
    return aus


def aus_archiv(archiv, spiele, zuord, jahr):
    """Neueste Resultate (API-Football), die in den grossen Dateien noch fehlen."""
    da = {}
    for z in spiele:
        if z["s"] == jahr and z["datiert"]:
            da.setdefault((z["l"], z["h"], z["a"]), []).append(z["t"])
    neu = []
    for r in archiv.get("spiele") or []:
        lid, t, gh, ga, hk, ak = r[0], r[1], r[4], r[5], r[6], r[7]
        um = {k: kenn for kenn, k in zuord.get(lid, {}).items()}
        h, a = um.get(hk), um.get(ak)
        if lid in (2, 208) or not h or not a or any(abs(t - x) < 4 * 86400 for x in da.get((lid, h, a), [])):
            continue
        neu.append(spiel(lid, jahr, t, h, a, gh, ga))
    return neu


def sammeln(d, archiv, heute):
    jahr = quellen.saison_str(heute)[1]
    spiele = resultate_fd(jahr)
    for teil, fkt in (("Challenge League", resultate_challenge), ("Champions League", resultate_cl)):
        try:
            spiele += fkt(jahr)
        except Exception as e:  # eine Quelle darf die anderen nicht stoppen
            print("  Statistik: %s fehlt (%r)." % (teil, e))
    zuord = zuordnung(d, spiele, jahr)
    neu = aus_archiv(archiv, spiele, zuord, jahr)
    return spiele + neu, zuord, len(neu)


# ------------------------------------------------------------------ Ausgabe
def _r(x, n=3):
    return None if x is None else round(x, n)


def liga_datei(lid, spiele, modell, zuord, d):
    zu, tab = zuord[lid], {}
    for g in d["tabellen"][str(lid)]["gruppen"]:
        for r in g:
            tab[quellen.norm(r["team"])] = r
    ls = sorted((z for z in spiele if z["l"] == lid), key=lambda z: z["t"])
    saison = max(z["s"] for z in ls)
    teams = {}
    for kenn, k in zu.items():
        eig = [z for z in ls if z["s"] == saison and kenn in (z["h"], z["a"])]
        a, da = modell.werte(kenn, 2)     # mit Liga-Unterschied: so sind auch Teams verschiedener Ligen vergleichbar
        x = {"a": _r(a), "d": _r(da), "sp": len(eig)}
        if eig:
            x["tf"] = _r(sum(z["gh"] if z["h"] == kenn else z["ga"] for z in eig) / len(eig), 2)
            x["tg"] = _r(sum(z["ga"] if z["h"] == kenn else z["gh"] for z in eig) / len(eig), 2)
            for heim, feld in ((True, "ph"), (False, "pa")):
                t = [(z["gh"] - z["ga"]) * (1 if heim else -1) for z in eig if (z["h"] == kenn) == heim]
                if len(t) >= 3:
                    x[feld] = _r(sum(3 if y > 0 else 1 if y == 0 else 0 for y in t) / len(t), 2)
            s = [z for z in eig if z["sh"] is not None and z["sa"] is not None]
            if len(s) >= 3:
                x["st"] = _r(sum(z["sh"] if z["h"] == kenn else z["sa"] for z in s) / len(s), 1)
                x["sg"] = _r(sum(z["sa"] if z["h"] == kenn else z["sh"] for z in s) / len(s), 1)
        teams[k] = x
    alle = [[z["t"] if z["datiert"] else 0, zu[z["h"]], zu[z["a"]], z["gh"], z["ga"], z["s"]]
            for z in ls if z["s"] >= saison - 3 and z["h"] in zu and z["a"] in zu]
    # Form braucht auch Gegner, die es in der Tabelle gibt: in der laufenden Saison sind das alle
    keys = sorted(teams)
    nr = {k: i for i, k in enumerate(keys)}
    return {"liga": lid, "saison": saison, "teams": teams, "keys": keys,
            "spiele": [[t, nr[h], nr[a], x, y, s] for t, h, a, x, y, s in alle]}


def spielplan_schweiz(d, kal, jahr, jetzt):
    """Restliche Spiele der Super League (openfootball/europe, CC0) in den Kalender."""
    text = holen("ch1_%d.txt" % jahr, "https://raw.githubusercontent.com/openfootball/europe/master/switzerland/%d-%02d_ch1.txt"
                 % (jahr, (jahr + 1) % 100), True, lambda x: " v " in x)
    tab = tabellen_schluessel(d, 207)
    namen = {quellen.norm(r["team"]): r["team"] for g in ((d.get("tabellen") or {}).get("207") or {}).get("gruppen", []) for r in g}
    monate = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}

    def key(name):
        k = SPIELPLAN_CH.get(quellen.norm(name), quellen.norm(name))
        c = [x for x in tab if x == k] or [x for x in tab if quellen.gleich(k, x)]
        return c[0] if len(c) == 1 else None
    tag, uhr, neu = None, None, 0
    vorhanden = [(z[5], z[6], z[2]) for z in kal["spiele"] if z[1] == 207]
    for zeile in (text or "").splitlines():
        m = re.match(r"\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) ([A-Z][a-z]{2}) (\d{1,2})\b", zeile)
        if m and m.group(1) in monate:
            mo = monate[m.group(1)]
            tag, uhr = dt.date(jahr if mo >= 7 else jahr + 1, mo, int(m.group(2))), None
            continue
        m = re.match(r"\s*(?:(\d{1,2})[:.](\d{2})\s+)?(\S.*?)\s+v\s+(\S.*?)\s*$", zeile)
        if not m or not tag:
            continue
        if m.group(1):
            uhr = (int(m.group(1)), int(m.group(2)))
        if not uhr or re.search(r"\d+-\d+", m.group(4)):   # ohne Zeit oder schon gespielt
            continue
        h, a = key(m.group(3)), key(m.group(4))
        if not h or not a:
            continue
        t = schweizer_zeit(tag, uhr)
        if t < jetzt or any(x == h and y == a and abs(t - z) < 10 * 86400 for x, y, z in vorhanden):
            continue
        kal["spiele"].append([quellen.tipp_schluessel(207, jahr, namen[h], namen[a]) + ":%s" % tag.isoformat(),
                              207, t, namen[h], namen[a], h, a])
        vorhanden.append((h, a, t))
        neu += 1
    kal["spiele"].sort(key=lambda z: z[2])
    return neu


def schweizer_zeit(tag, uhr):
    def letzter_sonntag(j, m):
        x = dt.date(j, m, 31)
        return x - dt.timedelta(days=(x.weekday() + 1) % 7)
    sommer = letzter_sonntag(tag.year, 3) <= tag < letzter_sonntag(tag.year, 10)
    return int(dt.datetime(tag.year, tag.month, tag.day, *uhr, tzinfo=dt.timezone.utc).timestamp()) - (7200 if sommer else 3600)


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


def aus_dateien():
    """Fertige Werte fuer andere Skripte: (index, {Liga: Datei})."""
    ix = lesen(os.path.join(ORDNER, "index.json"), {})
    return ix, {int(l): lesen(os.path.join(ORDNER, "%s.json" % l), {}) for l in ix.get("ligen", {})}


def erwartete_tore(ix, ligen, lid, hk, ak, neutral=False):
    """Erwartete Tore aus den gespeicherten Werten oder None, wenn ein Team fehlt."""
    t, m = (ligen.get(lid) or {}).get("teams", {}), (ix.get("ligen") or {}).get(str(lid))
    if not m or hk not in t or ak not in t:
        return None
    mh, ma = (math.sqrt(m["mh"] * m["ma"]),) * 2 if neutral else (m["mh"], m["ma"])
    return (min(6.0, max(0.15, mh * math.exp(t[hk]["a"] - t[ak]["d"]))),
            min(6.0, max(0.15, ma * math.exp(t[ak]["a"] - t[hk]["d"]))))


def main():
    t0 = time.time()
    heute = dt.date.today()
    d = lesen(os.path.join(REPO, "daten.json"), {})
    archiv = lesen(os.path.join(REPO, "archiv.json"), {})
    spiele, zuord, frisch = sammeln(d, archiv, heute)
    if len(spiele) < 20000:
        sys.exit("Statistik: nur %d Spiele gefunden, behalte die letzte Fassung." % len(spiele))
    m = Modell().rechnen(spiele)
    os.makedirs(ORDNER, exist_ok=True)
    ix, tipps = {}, []
    for lid, zu in zuord.items():
        soll = len(tabellen_schluessel(d, lid))
        if len(zu) < soll:
            print("  Statistik: Liga %d, %d von %d Teams zugeordnet." % (lid, len(zu), soll))
        if not zu:
            continue
        schreiben(os.path.join(ORDNER, "%d.json" % lid), liga_datei(lid, spiele, m, zuord, d))
        mu = m.basis(lid)
        ix[str(lid)] = {"mh": _r(mu[0]), "ma": _r(mu[1]), "rho": einstellung(lid)["rho"], "datiert": lid != 208,
                        "vergleich": LAND.get(lid, lid) in LIGA_STAERKE or lid == 2}
    jahr = quellen.saison_str(heute)[1]
    for z, lh, la in m.tipps:     # nachgerechnete Tipps der laufenden Saison fuer bilanz.py
        zu = zuord.get(z["l"], {})
        if z["s"] == jahr and z["datiert"] and z["h"] in zu and z["a"] in zu:
            tipps.append([z["l"], z["t"], zu[z["h"]], zu[z["a"]], z["gh"], z["ga"]]
                         + [round(x, 1) for x in chancen(lh, la, einstellung(z["l"])["rho"])])
    schreiben(os.path.join(ORDNER, "index.json"), {
        "stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "spiele": len(spiele), "ligen": ix})
    schreiben(os.path.join(SAMMLUNG, "modell-tipps.json"), tipps)
    kal = lesen(os.path.join(REPO, "kalender.json"), {})
    plan = 0
    if kal.get("spiele"):
        try:
            plan = spielplan_schweiz(d, kal, jahr, time.time())
            schreiben(os.path.join(REPO, "kalender.json"), kal)
        except Exception as e:
            print("  Statistik: Spielplan Super League fehlt (%r)." % e)
    print("Statistik: %d Spiele, %d Ligen, %d frische Resultate, %d Spiele Super League im Kalender, %.0f s." % (
        len(spiele), len(ix), frisch, plan, time.time() - t0))


if __name__ == "__main__":
    main()
