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
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://v3.football.api-sports.io"
HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
ZIEL = os.path.join(REPO, "daten.json")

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
    1,    # Weltmeisterschaft
    4,    # Europameisterschaft
    5,    # Nations League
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
    for s in alt.get("spiele") or []:
        if s["t"] >= grenze:
            spiele[s["id"]] = s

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

    # Torschuetzen und Vorlagen fuer beendete Spiele der Top-Ligen.
    neue_tore = {}
    kandidaten = sorted(
        (s for s in spiele.values() if s["l"] in TOP_LIGEN and s["s"] in FERTIG),
        key=lambda s: (TOP_LIGEN.index(s["l"]), -s["t"]))
    ohne_tore = 0
    for s in kandidaten:
        if s["id"] in alte_tore:
            neue_tore[s["id"]] = alte_tore[s["id"]]
            continue
        if (s["gh"] or 0) + (s["ga"] or 0) == 0:
            neue_tore[s["id"]] = []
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

    daten = {
        "stand": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "plan": "pro" if a.pro else "gratis",
        "tage": [t.isoformat() for t in tage],
        "top": TOP_LIGEN,
        "ligen": ligen,
        "spiele": sorted(spiele.values(), key=lambda s: s["t"]),
        "tore": {str(k): v for k, v in neue_tore.items()},
        "tabellen": tabellen,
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
