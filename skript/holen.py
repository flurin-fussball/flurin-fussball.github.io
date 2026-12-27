#!/usr/bin/env python3
"""Holt Fussballdaten von API-Football und schreibt daten.json fuer die Seite.

Nur Python-Standardbibliothek. Der API-Schluessel kommt NIE in dieses Repository:
  - Umgebungsvariable API_FOOTBALL_KEY, oder
  - Datei aus API_FOOTBALL_KEY_FILE, oder
  - ../../api-football-key.txt (neben dem Repository-Ordner)

Aufruf:
  python3 holen.py                 # erkennt den Plan selbst (Gratis oder Pro)
  Gratis: gestern, heute, morgen. Pro: 2 Tage zurueck, 7 Tage voraus, Tabellen.
  Gratis hoechstens 45 Abfragen pro Lauf, damit zwei Laeufe pro Tag ins Tageslimit (100) passen.
"""
import argparse
import difflib
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quellen  # noqa: E402

API = "https://v3.football.api-sports.io"
HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
ZIEL = os.path.join(REPO, "daten.json")
ARCHIV = os.path.join(REPO, "archiv.json")       # Resultate der Saison (Formkurve im Team-Steckbrief)
KALENDER = os.path.join(REPO, "kalender.json")   # kommende Spiele der Saison (Kalender-Abo)
LIVE = os.environ.get("FF_LIVE", os.path.expanduser("~/.local/share/flurin-tippspiel/live.json"))

# Start-Ligen (Schritt 1). Reihenfolge = Reihenfolge auf der Seite.
TOP_LIGEN = [
    207,  # Super League (Schweiz)
    208,  # Challenge League (Schweiz)
    78,   # Bundesliga
    2,    # Champions League
    39,   # Premier League
    140,  # La Liga
    135,  # Serie A
    61,   # Ligue 1
    88,   # Eredivisie
    94,   # Primeira Liga
    1,    # Weltmeisterschaft
    4,    # Europameisterschaft
    5,    # Nations League
    1040, # Nations League Frauen
    960,  # EM-Qualifikation
    8,    # Frauen-WM
]
FERTIG = {"FT", "AET", "PEN"}


def schluessel():
    k = os.environ.get("API_FOOTBALL_KEY")
    if k:
        return k.strip()
    pfad = os.environ.get("API_FOOTBALL_KEY_FILE") or os.path.join(
        os.path.dirname(REPO), "api-football-key.txt")
    with open(pfad) as f:
        return f.read().strip()


class Api:
    def __init__(self, key, pause):
        self.key, self.pause, self.calls, self.letzter = key, pause, 0, 0.0
        self.fehler = []

    def get(self, pfad):
        for versuch in range(3):
            warte = self.pause - (time.time() - self.letzter)
            if warte > 0:
                time.sleep(warte)
            req = urllib.request.Request(API + pfad, headers={"x-apisports-key": self.key})
            self.letzter = time.time()
            self.calls += 1
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    d = json.load(r)
            except (urllib.error.URLError, TimeoutError) as e:
                print("  Netzfehler:", e, file=sys.stderr)
                time.sleep(10)
                continue
            err = d.get("errors")
            if err and isinstance(err, dict) and "rateLimit" in err:
                print("  Zu schnell, warte 60 s", file=sys.stderr)
                time.sleep(60)
                continue
            if err:
                print("  API meldet:", err, "bei", pfad, file=sys.stderr)
                self.fehler.append("API-Fehler bei %s: %s" % (pfad.split("?")[0], "; ".join(
                    str(v) for v in (err.values() if isinstance(err, dict) else err))[:160]))
            return d
        self.fehler.append("Keine Antwort von API-Football bei %s" % pfad.split("?")[0])
        return {"response": [], "errors": {"abbruch": pfad}}


def flagge(url):
    # https://media.api-sports.io/flags/ch.svg -> "ch"
    if not url:
        return ""
    return url.rsplit("/", 1)[-1].split(".")[0]


def spiel_kurz(f):
    fx, lg, tm, g, sc = f["fixture"], f["league"], f["teams"], f["goals"], f["score"]
    s = {
        "id": fx["id"],
        "l": lg["id"],
        "t": fx["timestamp"],
        "s": fx["status"]["short"],
        "m": fx["status"]["elapsed"],
        "r": lg.get("round") or "",
        "h": tm["home"]["name"],
        "a": tm["away"]["name"],
        "hi": tm["home"]["id"],
        "ai": tm["away"]["id"],
        "gh": g["home"],
        "ga": g["away"],
    }
    p = sc.get("penalty") or {}
    if p.get("home") is not None:
        s["ph"], s["pa"] = p["home"], p["away"]
    return s


def tore(ereignisse, heim_id):
    out = []
    for e in ereignisse:
        if e.get("type") != "Goal" or e.get("detail") == "Missed Penalty":
            continue
        if "shootout" in (e.get("comments") or "").lower():
            continue  # Penaltyschiessen zaehlt nicht zum Resultat
        out.append({
            "min": e["time"]["elapsed"],
            "plus": e["time"].get("extra"),
            "seite": "h" if e["team"]["id"] == heim_id else "a",
            "wer": e["player"]["name"],
            "vorlage": (e.get("assist") or {}).get("name"),
            "art": {"Own Goal": "Eigentor", "Penalty": "Penalty"}.get(e.get("detail"), ""),
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", action="store_true", help="Pro-Paket erzwingen")
    ap.add_argument("--gratis", action="store_true", help="Gratisplan erzwingen")
    ap.add_argument("--max-calls", type=int, default=None)
    a = ap.parse_args()

    api = Api(schluessel(), pause=6.5)
    if not a.pro and not a.gratis:
        # Plan automatisch erkennen: nach einem Pro-Kauf muss niemand etwas aendern.
        st = api.get("/status").get("response") or {}
        plan = ((st.get("subscription") or {}).get("plan") or "Free") if isinstance(st, dict) else "Free"
        a.pro = plan.lower() != "free"
        print("Plan:", plan)
    if a.pro:
        api.pause = 0.25
    zurueck, voraus = (2, 7) if a.pro else (1, 1)
    max_calls = a.max_calls or (6000 if a.pro else 45)

    alt = {}
    if os.path.exists(ZIEL):
        with open(ZIEL) as f:
            alt = json.load(f)
    alte_tore = {int(k): v for k, v in (alt.get("tore") or {}).items()}

    heute = dt.datetime.now(dt.timezone.utc).date()
    tage = [heute + dt.timedelta(days=i) for i in range(-zurueck, voraus + 1)]

    fehler = []
    ligen = dict(alt.get("ligen") or {})
    spiele = {}
    # Alte Resultate der letzten 7 Tage behalten (so waechst ein Archiv).
    grenze = int(dt.datetime.combine(heute - dt.timedelta(days=7), dt.time()).replace(
        tzinfo=dt.timezone.utc).timestamp())
    alte_vorschau = []
    for s in alt.get("spiele") or []:
        if isinstance(s["id"], str):
            alte_vorschau.append(s)
        elif s["t"] >= grenze:
            spiele[s["id"]] = s
    tkmap = {int(k): v for k, v in (alt.get("tkmap") or {}).items()}

    for tag in tage:
        print("Hole Spiele vom", tag)
        d = api.get("/fixtures?date=%s&timezone=Europe/Zurich" % tag.isoformat())
        if d.get("errors"):
            fehler.append("Spiele vom %s konnten nicht geladen werden." % tag.strftime("%d.%m."))
        for f in d.get("response", []):
            lg = f["league"]
            ist_top = lg["id"] in TOP_LIGEN
            # Weltweit nur Resultate rund um heute; kommende Spiele nur Top-Ligen.
            if tag > heute and not ist_top:
                continue
            ligen[str(lg["id"])] = {"n": lg["name"], "c": lg["country"], "f": flagge(lg.get("flag"))}
            spiele[f["fixture"]["id"]] = spiel_kurz(f)

    # Spielplan eine Woche voraus aus freien Quellen (wenn kein Pro).
    print("Hole Vorschau (OpenLigaDB, openfootball)")
    ol_resultate = []
    saisonplan, vf = quellen.vorschau(heute, tage=150, resultate=ol_resultate)
    woche = int(time.time()) + 8 * 86400
    vorschau = [v for v in saisonplan if v["t"] < woche]
    fehler += vf
    if vf:  # Quelle ausgefallen: alte Vorschau behalten
        bekannt = {v["id"] for v in vorschau}
        for v in alte_vorschau:
            if v.get("zo"):
                v["t"] = max(v["t"], quellen.spaet(heute + dt.timedelta(days=2)))
        vorschau += [v for v in alte_vorschau if v["id"] not in bekannt and v["t"] > time.time() - 86400]
    saison_jahr = quellen.saison_str(heute)[1]
    def abstand(v, t):
        """Sekunden zwischen Vorschau-Termin und t; bei offenem Termin zaehlt der Tag laut Quelle."""
        return abs((quellen.spaet(dt.date.fromisoformat(v["zo"])) - 12 * 3600 if v.get("zo") else v["t"]) - t)

    # Tipp-Schluessel: verbindet Vorschau-Spiele mit den spaeteren API-Football-Spielen.
    for s in spiele.values():
        if s["l"] not in TOP_LIGEN:
            continue
        if s["id"] in tkmap:
            s["tk"] = tkmap[s["id"]]
            continue
        treffer = [v for v in vorschau + alte_vorschau if v["l"] == s["l"]
                   and abstand(v, s["t"]) < (15 if v.get("zo") else 5) * 86400 and quellen.gleiches_spiel(v, s["h"], s["a"])]
        treffer.sort(key=lambda v: abstand(v, s["t"]))
        s["tk"] = treffer[0]["tk"] if treffer else quellen.tipp_schluessel(s["l"], saison_jahr, s["h"], s["a"])
        tkmap[s["id"]] = s["tk"]
    # Spiele mit offenem Termin, die schon gespielt oder bei API-Football bekannt sind, fallen weg
    try:
        with open(ARCHIV) as f:
            gespielt = [(z[0], z[1], z[2], z[3]) for z in json.load(f).get("spiele") or []]
    except (OSError, ValueError):
        gespielt = []
    bekannte = [(s["l"], s["t"], s["h"], s["a"]) for s in spiele.values() if s["l"] in TOP_LIGEN] + gespielt
    def erledigt(v):
        return bool(v.get("zo")) and any(l == v["l"] and abstand(v, t) < 15 * 86400 and quellen.gleiches_spiel(v, h, a_)
                                         for l, t, h, a_ in bekannte)
    grenze_zo = (heute + dt.timedelta(days=16)).isoformat()
    # Verstrichene Runden nur weiterfuehren, wenn das Spiel schon beim letzten Lauf noch offen war
    vorher = {v["tk"] for v in alte_vorschau}
    weg = {v["tk"] for v in saisonplan + vorschau if v.get("zo") and v["zo"] <= grenze_zo
           and (erledigt(v) or (v["zo"] < heute.isoformat() and v["tk"] not in vorher))}
    saisonplan = [v for v in saisonplan if v["tk"] not in weg]
    vorschau = [v for v in vorschau if v["tk"] not in weg]
    vergeben = {s.get("tk") for s in spiele.values()}
    for v in vorschau:
        if v["tk"] not in vergeben and v["t"] > time.time() - 3 * 3600:
            spiele[v["id"]] = v
            ligen.setdefault(str(v["l"]), {"n": {39: "Premier League", 40: "Championship", 140: "La Liga", 135: "Serie A",
                                                   61: "Ligue 1", 88: "Eredivisie", 94: "Primeira Liga", 78: "Bundesliga",
                                                   2: "UEFA Champions League"}.get(v["l"], "Liga"), "c": "", "f": ""})

    # Torschuetzen und Vorlagen fuer beendete Spiele der Top-Ligen.
    neue_tore = {}
    live = {}
    try:  # Torschuetzen, die der Live-Lauf tagsueber schon gesammelt hat, sparen Abfragen
        with open(LIVE) as f:
            live = {int(k): v for k, v in (json.load(f).get("spiele") or {}).items()}
    except (OSError, ValueError):
        pass
    kandidaten = sorted(
        (s for s in spiele.values() if s["l"] in TOP_LIGEN and s["s"] in FERTIG and isinstance(s["id"], int)),
        key=lambda s: (TOP_LIGEN.index(s["l"]), -s["t"]))
    ohne_tore = 0
    for s in kandidaten:
        if s["id"] in alte_tore:
            neue_tore[s["id"]] = alte_tore[s["id"]]
            continue
        if (s["gh"] or 0) + (s["ga"] or 0) == 0:
            neue_tore[s["id"]] = []
            continue
        lt = (live.get(s["id"]) or {}).get("tore")
        if lt is not None and len(lt) == (s["gh"] or 0) + (s["ga"] or 0):
            neue_tore[s["id"]] = lt
            continue
        if api.calls >= max_calls:
            ohne_tore += 1
            continue
        d = api.get("/fixtures/events?fixture=%d" % s["id"])
        if d.get("errors"):
            ohne_tore += 1
            continue
        neue_tore[s["id"]] = tore(d.get("response", []), s["hi"])
    if ohne_tore:
        fehler.append("%d Top-Spiele noch ohne Torsch\u00fctzen (Abfrage-Grenze oder Fehler)." % ohne_tore)
    luecken = [s for s in kandidaten if s["id"] in neue_tore
               and len(neue_tore[s["id"]]) != (s["gh"] or 0) + (s["ga"] or 0)]
    if luecken:
        fehler.append("Torsch\u00fctzen unvollst\u00e4ndig bei %d Spiel(en), z. B. %s gegen %s." % (
            len(luecken), luecken[0]["h"], luecken[0]["a"]))

    tabellen = alt.get("tabellen") or {}
    if not a.pro:
        print("Hole Tabellen (Wikipedia)")
        neu, tf = quellen.tabellen(heute)
        tabellen.update(neu)
        fehler += tf
        print("Hole Tabellen der Nationalteams (Wikipedia)")
        try:
            neu, tf = quellen.laender_tabellen(heute)
            tabellen.update(neu)
            fehler += tf
        except Exception as e:  # Nationalteams sind eine Zugabe
            fehler.append("Tabellen der Nationalteams nicht geholt (%s)." % type(e).__name__)
    if a.pro:
        jahr = heute.year
        for lid in TOP_LIGEN:
            if api.calls >= max_calls:
                break
            for saison in (jahr, jahr - 1):
                d = api.get("/standings?league=%d&season=%d" % (lid, saison))
                r = d.get("response") or []
                if r:
                    tabellen[str(lid)] = {
                        "saison": saison,
                        "gruppen": [[{
                            "rang": t["rank"], "team": t["team"]["name"], "id": t["team"]["id"],
                            "sp": t["all"]["played"], "s": t["all"]["win"], "u": t["all"]["draw"],
                            "n": t["all"]["lose"], "td": t["goalsDiff"], "pkt": t["points"],
                            "gruppe": t.get("group") or "", "form": t.get("form") or "",
                        } for t in g] for g in r[0]["league"]["standings"]],
                    }
                    break

    # Gemeinfreie Wappen (Wikimedia Commons), schrittweise pro Lauf.
    namen = {}  # Reihenfolge = Wichtigkeit: Tabellen (Schweiz zuerst), dann Spiele der Top-Ligen
    reihe = [str(x[0]) for x in quellen.TABELLEN]
    for lid in sorted(tabellen, key=lambda k: reihe.index(k) if k in reihe else 99):
        if tabellen[lid].get("national"):   # Nationalteams zeigen eine Flagge statt eines Wappens
            continue
        for g in tabellen[lid].get("gruppen", []):
            for r in g:
                namen.setdefault(quellen.norm(r["team"]), (r["team"], r.get("wiki")))
    print("Pruefe Wappen (Wikidata/Commons)")
    try:
        widx = quellen.wappen_aktualisieren([(k, v[0], v[1]) for k, v in namen.items()], REPO, max_neu=int(os.environ.get("WAPPEN_MAX", "400")))
    except Exception as e:  # Wappen sind nur Schmuck
        widx = {}
        fehler.append("Wappen konnten nicht gepr\u00fcft werden (%s)." % type(e).__name__)
    wappen = {k: v["f"] for k, v in widx.items() if "f" in v}
    try:
        fidx = quellen.farben_aktualisieren([(k, v[0], v[1]) for k, v in namen.items()], REPO)
    except Exception as e:  # Farben sind nur Schmuck
        fidx = {}
        print("  Farben nicht geholt:", type(e).__name__)
    farben = {k: v["c"] + ([v["m"]] if v.get("m") else []) for k, v in fidx.items() if "c" in v and k not in wappen}
    # Spielnamen (API-Football, openfootball) den Tabellennamen zuordnen
    tabnamen = [(quellen.norm(n), n) for n, _ in namen.values()]
    for s in spiele.values():
        if s["l"] not in TOP_LIGEN and s["l"] not in (207, 208):
            continue
        for nm in (s["h"], s["a"]):
            k = quellen.norm(nm)
            if k in wappen:
                continue
            for tk_, tn in tabnamen:
                if tk_ in wappen and quellen.gleich(nm, tn):
                    wappen[k] = wappen[tk_]
                    break
            if k in wappen or k in farben:
                continue
            for tk_, tn in tabnamen:
                if tk_ in farben and quellen.gleich(nm, tn):
                    farben[k] = farben[tk_]
                    break

    # Team-Schluessel: verschiedene Schreibweisen (API-Football, openfootball) -> Name in der Tabelle
    tab_nach_liga = {}
    for lid, t in tabellen.items():
        for g in t.get("gruppen", []):
            for r in g:
                tab_nach_liga.setdefault(int(lid), []).append(quellen.norm(r["team"]))
    alle_tab = {k for v in tab_nach_liga.values() for k in v}
    alias = {k: v for k, v in quellen.ALIAS.items() if v in alle_tab}

    def schluessel_von(name, lid):
        k = quellen.norm(name)
        if k in alle_tab or k in alias:
            return alias.get(k, k)
        for kandidaten_ in (tab_nach_liga.get(lid, []), alle_tab):
            treffer = [tkey for tkey in kandidaten_ if quellen.gleich(k, tkey)]
            if treffer:
                # "Espanyol Barcelona" gehoert zu "Espanyol", nicht zu "Barcelona": erstes Wort zaehlt
                w = set(k.split())
                tkey = max(treffer, key=lambda x: (x.split()[0] == k.split()[0],
                                                   len(w & set(x.split())) / len(w | set(x.split())),
                                                   difflib.SequenceMatcher(None, k, x).ratio()))
                alias[k] = tkey
                return tkey
        alias[k] = k
        return k

    wichtig = set(TOP_LIGEN) | {207, 208}
    for s in list(spiele.values()) + saisonplan + ol_resultate:
        if s["l"] in wichtig:
            schluessel_von(s["h"], s["l"])
            schluessel_von(s["a"], s["l"])

    # Archiv der Saison: fertige Spiele der Top-Ligen (API-Football + OpenLigaDB)
    try:
        with open(ARCHIV) as f:
            archiv = json.load(f)
    except (OSError, ValueError):
        archiv = {}
    if archiv.get("saison") != saison_jahr:
        archiv = {"saison": saison_jahr, "spiele": []}
    zeilen = {}
    def merke(s):
        if s["l"] not in wichtig or s.get("gh") is None or s.get("s") not in FERTIG:
            return
        h, a_ = schluessel_von(s["h"], s["l"]), schluessel_von(s["a"], s["l"])
        tag = dt.datetime.fromtimestamp(s["t"], dt.timezone.utc).date().isoformat()
        zeilen[(s["l"], tag, h, a_)] = [s["l"], s["t"], s["h"], s["a"], s["gh"], s["ga"], h, a_]
    for z in archiv["spiele"]:
        merke({"l": z[0], "t": z[1], "h": z[2], "a": z[3], "gh": z[4], "ga": z[5], "s": "FT"})
    for s in ol_resultate + [x for x in spiele.values() if isinstance(x["id"], int)]:
        merke(s)
    archiv["spiele"] = sorted(zeilen.values(), key=lambda z: z[1])
    archiv["stand"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    # Kalender: kommende Spiele der Saison; bekannte Anstosszeiten von API-Football haben Vorrang
    jetzt_ = int(time.time())
    kal = {}
    for v in saisonplan:
        if v["t"] > jetzt_ - 3 * 3600:
            kal[v["tk"]] = [v["tk"], v["l"], v["t"], v["h"], v["a"]]
    for s in spiele.values():
        if s.get("tk") and s["l"] in wichtig and s["t"] > jetzt_ - 3 * 3600 and s["s"] not in FERTIG \
                and s["s"] not in ("PST", "CANC", "ABD"):
            kal[s["tk"]] = [s["tk"], s["l"], s["t"], s["h"], s["a"]]
    offen_ = {v["tk"]: v["zo"] for v in saisonplan + [s for s in spiele.values() if isinstance(s["id"], str)] if v.get("zo")}
    for s in spiele.values():
        if isinstance(s["id"], int):
            offen_.pop(s.get("tk"), None)
    kalender = {"spiele": sorted(kal.values(), key=lambda z: z[2])}
    for z in kalender["spiele"]:
        z += [schluessel_von(z[3], z[1]), schluessel_von(z[4], z[1])]
        if z[0] in offen_:                 # Termin noch offen: Feld 8 nennt den ungefaehren Tag laut Quelle
            z += ["", offen_[z[0]]]

    for pfad, inhalt in ((ARCHIV, archiv), (KALENDER, kalender)):
        with open(pfad + ".tmp", "w") as f:
            json.dump(inhalt, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(pfad + ".tmp", pfad)

    daten = {
        "stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "plan": "pro" if a.pro else "gratis",
        "tage": [t.isoformat() for t in tage],
        "top": TOP_LIGEN,
        "ligen": ligen,
        "spiele": sorted(spiele.values(), key=lambda s: s["t"]),
        "tore": {str(k): v for k, v in neue_tore.items()},
        "tabellen": tabellen,
        "tabellen_reihe": [str(x[0]) for x in quellen.TABELLEN + quellen.LAENDER_TABELLEN if str(x[0]) in tabellen],
        "wappen": wappen,
        "farben": farben,
        "alias": {k: v for k, v in alias.items() if k != v},
        "tkmap": {str(k): v for k, v in tkmap.items() if k in spiele},
        "fehler": fehler + api.fehler,
    }
    tmp = ZIEL + ".tmp"
    with open(tmp, "w") as f:
        json.dump(daten, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, ZIEL)
    print("Fertig: %d Spiele, %d mit Toren, %d Abfragen, %d Fehler." % (
        len(daten["spiele"]), len(neue_tore), api.calls, len(daten["fehler"])))
    for f in daten["fehler"]:
        print("  FEHLER:", f)


if __name__ == "__main__":
    main()
