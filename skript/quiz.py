#!/usr/bin/env python3
"""Quiz des Tages: 5 Fragen, automatisch aus den echten Daten (daten.json) gebaut.

Laeuft im Nachtlauf nach holen.py und schreibt quiz.json. Gibt es fuer heute schon ein Quiz,
bleibt es unveraendert (alle Kinder bekommen am selben Tag dieselben Fragen).
Nur Satzbausteine mit echten Daten: nichts wird erfunden.
"""
import datetime as dt
import json
import os
import random
import sys

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
import auswahl  # noqa: E402
REPO = os.path.dirname(HIER)
DATEN = os.path.join(REPO, "daten.json")
ZIEL = os.path.join(REPO, "quiz.json")
FERTIG = {"FT", "AET", "PEN"}
WOCHENTAG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
try:
    from zoneinfo import ZoneInfo
    ZH = ZoneInfo("Europe/Zurich")
except Exception:  # pragma: no cover
    ZH = dt.timezone(dt.timedelta(hours=1))


def heute():
    return dt.datetime.now(ZH).date()


class Quiz:
    def __init__(self, d, tag, ohne=()):
        """ohne: Liga-Nummern, die der Admin abgewaehlt hat"""
        self.d, self.tag = d, tag
        self.rnd = random.Random(tag.isoformat())
        self.ligen = d.get("ligen", {})
        self.alle_tab = d.get("tabellen", {})
        self.tab = {k: v for k, v in self.alle_tab.items() if int(k) not in ohne}
        top = set(d.get("top", [])) - set(ohne)
        grenze = int(dt.datetime.combine(tag - dt.timedelta(days=3), dt.time(), ZH).timestamp())
        self.spiele = [s for s in d.get("spiele", []) if s["l"] in top and s.get("s") in FERTIG
                       and s.get("gh") is not None and s["t"] >= grenze]
        self.tore = d.get("tore", {})
        self.alle_schuetzen = sorted({t["wer"] for v in self.tore.values() for t in v if t.get("wer")})
        self.alle_vorlagen = sorted({t["vorlage"] for v in self.tore.values() for t in v if t.get("vorlage")})

    # ---- Hilfen
    LAND = {"ch": "Schweiz", "de": "Deutschland", "at": "Österreich", "gr": "Griechenland", "gb-eng": "England",
            "eg": "Ägypten", "gb-sct": "Schottland", "za": "Südafrika", "es": "Spanien", "br": "Brasilien", "it": "Italien"}

    def liga(self, lid):
        t = self.alle_tab.get(str(lid)) or {}
        name = t.get("name") or (self.ligen.get(str(lid)) or {}).get("n", "")
        doppelt = sum(1 for v in self.alle_tab.values() if v.get("name") == name) > 1
        if doppelt and t.get("f") in self.LAND:
            return "%s (%s)" % (name, self.LAND[t["f"]])
        return name

    def wann(self, t):
        tag = dt.datetime.fromtimestamp(t, ZH).date()
        diff = (self.tag - tag).days
        return "gestern" if diff == 1 else "heute" if diff == 0 else "am " + WOCHENTAG[tag.weekday()]

    def frage(self, typ, text, richtig, falsch, erklaerung):
        falsch = [f for f in dict.fromkeys(falsch) if f != richtig]
        if len(falsch) < 3:
            return None
        antworten = [richtig] + self.rnd.sample(falsch, 3)
        self.rnd.shuffle(antworten)
        return {"typ": typ, "frage": text, "antworten": [str(a) for a in antworten],
                "r": antworten.index(richtig), "info": erklaerung}

    def zahlen(self, wert, schritt=1, minimum=0):
        kand = [wert + i * schritt for i in (-3, -2, -1, 1, 2, 3)]
        return [k for k in kand if k >= minimum]

    # ---- Fragetypen
    def torschuetze(self):
        kand = [(s, t) for s in self.spiele for t in self.tore.get(str(s["id"]), [])
                if t.get("wer") and t.get("art") != "Eigentor"]
        if not kand:
            return None
        s, t = self.rnd.choice(kand)
        team, gegner = (s["h"], s["a"]) if t["seite"] == "h" else (s["a"], s["h"])
        gleiche_liga = sorted({x["wer"] for o in self.spiele if o["l"] == s["l"]
                               for x in self.tore.get(str(o["id"]), []) if x.get("wer")} - {t["wer"]})
        anderes = gleiche_liga if len(gleiche_liga) >= 3 else [x for x in self.alle_schuetzen if x != t["wer"]]
        if len(anderes) < 3:
            return None
        minute = "%s%s" % (t["min"], "+%s" % t["plus"] if t.get("plus") else "")
        return self.frage("tor", "Wer hat %s für %s gegen %s in der %s. Minute getroffen?" % (
            self.wann(s["t"]), team, gegner, minute), t["wer"], self.rnd.sample(anderes, min(6, len(anderes))),
            "%s, Endstand %s %d:%d %s (%s)." % (t["wer"] + (" per Penalty" if t.get("art") == "Penalty" else ""),
                                               s["h"], s["gh"], s["ga"], s["a"], self.liga(s["l"])))

    def vorlage(self):
        kand = [(s, t) for s in self.spiele for t in self.tore.get(str(s["id"]), []) if t.get("vorlage")]
        if not kand:
            return None
        s, t = self.rnd.choice(kand)
        anderes = [x for x in self.alle_vorlagen + self.alle_schuetzen if x not in (t["vorlage"], t["wer"])]
        if len(anderes) < 3:
            return None
        return self.frage("vorlage", "Wer hat %s das Tor von %s in der %s. Minute aufgelegt (%s gegen %s)?" % (
            self.wann(s["t"]), t["wer"], t["min"], s["h"], s["a"]), t["vorlage"], self.rnd.sample(anderes, min(6, len(anderes))),
            "Die Vorlage kam von %s." % t["vorlage"])

    def resultat(self):
        if not self.spiele:
            return None
        s = self.rnd.choice(self.spiele)
        r = "%d:%d" % (s["gh"], s["ga"])
        falsch = ["%d:%d" % (s["ga"], s["gh"]), "%d:%d" % (s["gh"] + 1, s["ga"]), "%d:%d" % (s["gh"], s["ga"] + 1),
                  "%d:%d" % (max(0, s["gh"] - 1), s["ga"]), "%d:%d" % (s["gh"] + 1, s["ga"] + 1), "%d:%d" % (s["gh"], max(0, s["ga"] - 1))]
        return self.frage("resultat", "Wie ist das Spiel %s gegen %s %s ausgegangen?" % (s["h"], s["a"], self.wann(s["t"])),
                          r, falsch, "%s %s %s (%s)." % (s["h"], r, s["a"], self.liga(s["l"])))

    def tabelle_lids(self):
        lids = [k for k, v in self.tab.items() if v.get("gruppen") and len(v["gruppen"][0]) >= 8 and k != "2"]
        # Schweiz und die grossen Ligen etwas haeufiger
        gewicht = {"207": 5, "78": 3, "39": 3, "140": 2, "135": 2, "61": 2, "2": 2}
        return [k for k in lids for _ in range(gewicht.get(k, 1))]

    def leader(self):
        lids = self.tabelle_lids()
        if not lids:
            return None
        lid = self.rnd.choice(lids)
        g = self.tab[lid]["gruppen"][0]
        return self.frage("leader", "Wer steht in der %s an der Tabellenspitze?" % self.liga(lid),
                          g[0]["team"], [r["team"] for r in g[1:6]],
                          "%s führt mit %s Punkten nach %s Spielen." % (g[0]["team"], g[0]["pkt"], g[0]["sp"]))

    def punkte(self):
        lids = self.tabelle_lids()
        if not lids:
            return None
        lid = self.rnd.choice(lids)
        r = self.rnd.choice(self.tab[lid]["gruppen"][0][:8])
        return self.frage("punkte", "Wie viele Punkte hat %s in der %s?" % (r["team"], self.liga(lid)),
                          r["pkt"], self.zahlen(r["pkt"], self.rnd.choice((1, 2, 3))),
                          "%s hat %s Punkte und ist auf Platz %s." % (r["team"], r["pkt"], r["rang"]))

    def platz(self):
        lids = self.tabelle_lids()
        if not lids:
            return None
        lid = self.rnd.choice(lids)
        g = self.tab[lid]["gruppen"][0]
        r = self.rnd.choice(g[:10])
        return self.frage("platz", "Auf welchem Platz steht %s in der %s?" % (r["team"], self.liga(lid)),
                          "%s." % r["rang"], ["%s." % x for x in self.zahlen(r["rang"], 1, 1) if x <= len(g)],
                          "%s ist auf Platz %s mit %s Punkten." % (r["team"], r["rang"], r["pkt"]))

    def torjaeger(self):
        lids = [k for k, v in self.tab.items() if len(v.get("torjaeger") or []) >= 4]
        if not lids:
            return None
        lid = self.rnd.choice(lids)
        tj = self.tab[lid]["torjaeger"]
        if self.rnd.random() < 0.5 and tj[0]["tore"] > tj[1]["tore"]:
            return self.frage("torjaeger", "Wer hat in der %s bisher die meisten Tore geschossen?" % self.liga(lid),
                              tj[0]["name"], [x["name"] for x in tj[1:7]],
                              "%s (%s) mit %s Toren." % (tj[0]["name"], tj[0]["team"], tj[0]["tore"]))
        x = self.rnd.choice(tj[:5])
        return self.frage("torjaeger", "Wie viele Tore hat %s (%s) in der %s bisher geschossen?" % (x["name"], x["team"], self.liga(lid)),
                          x["tore"], self.zahlen(x["tore"], 1, 1), "%s hat %s Tore." % (x["name"], x["tore"]))

    def bauen(self, anzahl=5):
        typen = [self.torschuetze, self.vorlage, self.resultat, self.leader, self.torjaeger, self.punkte, self.platz]
        fragen, texte, zaehler = [], set(), {}
        for _ in range(60):
            if len(fragen) >= anzahl:
                break
            f = self.rnd.choice(typen)
            if zaehler.get(f.__name__, 0) >= 2:
                continue
            q = f()
            if q and q["frage"] not in texte:
                fragen.append(q)
                texte.add(q["frage"])
                zaehler[f.__name__] = zaehler.get(f.__name__, 0) + 1
        return fragen


def main():
    tag = heute()
    try:
        with open(ZIEL) as f:
            alt = json.load(f)
        if alt.get("datum") == tag.isoformat() and "--neu" not in sys.argv:
            print("Quiz fuer heute gibt es schon.")
            return
    except (OSError, ValueError):
        pass
    with open(DATEN) as f:
        d = json.load(f)
    fragen = Quiz(d, tag, auswahl.abgewaehlt("quiz")).bauen()
    if len(fragen) < 3:
        print("Quiz: zu wenig Daten fuer Fragen.")
        return
    with open(ZIEL + ".tmp", "w") as f:
        json.dump({"datum": tag.isoformat(), "fragen": fragen}, f, ensure_ascii=False, indent=1)
    os.replace(ZIEL + ".tmp", ZIEL)
    print("Quiz: %d Fragen fuer %s." % (len(fragen), tag.isoformat()))


if __name__ == "__main__":
    main()
