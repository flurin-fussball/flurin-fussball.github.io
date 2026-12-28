"""Quartett-Duell: zwei Tippspiel-Konten spielen das Team-Quartett der Arena gegeneinander.

Der Server mischt, verteilt und vergleicht die Karten. Die Karte des Gegners verlaesst ihn erst, wenn der Wert
gewaehlt ist, so kann niemand vorher nachschauen. Gespielt wird abwechselnd, auch wenn nicht beide gleichzeitig da sind.
Die Stapel stehen in quartett.json (auch fuer das Spiel gegen den Computer), 0 = alle Teams der Liga.
"""
import json
import math
import os
import secrets
import time

WERTE = [("a", True), ("d", True), ("tf", True), ("tg", False), ("ph", True), ("pa", True)]   # wie QU_WERTE in index.html
LAENGEN = (8, 12, 18)
FRIST = 7 * 86400        # so lange wartet eine Herausforderung oder ein Zug
HOECHSTENS = 10          # offene Duelle pro Konto
SCHEMA = """
CREATE TABLE IF NOT EXISTS quartett(
    id INTEGER PRIMARY KEY,
    von INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
    an INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
    stapel TEXT NOT NULL, runden INTEGER NOT NULL, status TEXT NOT NULL,
    karten TEXT, verlauf TEXT NOT NULL DEFAULT '[]', dran INTEGER, sieger INTEGER,
    erstellt INTEGER NOT NULL, zeit INTEGER NOT NULL);
"""
# status: offen (Herausforderung), laeuft, fertig, aufgegeben, abgelehnt, zurueck, abgelaufen


class Nein(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code, self.text = code, text


def lesen(pfad):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def stapel_liste(repo):
    return lesen(os.path.join(repo, "quartett.json")).get("stapel", [])


def note(x):   # wie staerkeNote in index.html
    return max(1, min(99, math.floor(50 + 45 * x + 0.5)))


def teams(repo, tabellen, norm, lid):
    stat, tab, aus = lesen(os.path.join(repo, "statistik", "%s.json" % lid)).get("teams", {}), tabellen.get(str(lid)), []
    for gruppe in (tab or {}).get("gruppen", []):
        for r in gruppe:
            x = stat.get(norm(r["team"]))
            if x and all(x.get(w) is not None for w, _ in WERTE):
                werte = {w: x[w] for w, _ in WERTE}
                aus.append((x["a"] + x["d"], {"team": r["team"], "liga": tab["name"],
                                              "x": dict(werte, a=note(x["a"]), d=note(x["d"]))}))
    return [k for _, k in sorted(aus, key=lambda z: -z[0])]


def karten_mischen(repo, tabellen, norm, stapel, runden):
    """Zwei gleich grosse Haende, zufaellig gemischt."""
    s = next((s for s in stapel_liste(repo) if s["id"] == stapel), None)
    if not s:
        raise Nein(400, "Diesen Stapel gibt es nicht.")
    alle = []
    for lid, n in s["ligen"].items():
        t = teams(repo, tabellen, norm, lid)
        alle += t[:n] if n else t
    n = min(runden, len(alle) // 2)
    if n < 3:
        raise Nein(503, "Die Karten konnten nicht geladen werden. Versuch es später nochmals.")
    secrets.SystemRandom().shuffle(alle)
    return {"von": alle[:n], "an": alle[n:2 * n]}


def vergleich(wert, a, b):
    feld, hoch = WERTE[wert]
    x, y = round(a["x"][feld], 2), round(b["x"][feld], 2)
    return 0 if x == y else 1 if (x > y) == hoch else -1


def stand(verlauf):
    """(Karten von, Karten an, Karten im Topf)"""
    von = an = topf = 0
    for z in verlauf:
        topf += 2
        if z["e"] > 0:
            von, topf = von + topf, 0
        elif z["e"] < 0:
            an, topf = an + topf, 0
    return von, an, topf


def aufraeumen(c, jetzt):
    c.execute("UPDATE quartett SET status='abgelaufen', zeit=? WHERE status IN ('offen','laeuft') AND zeit<?", (jetzt, jetzt - FRIST))
    c.execute("DELETE FROM quartett WHERE status NOT IN ('offen','laeuft','fertig','aufgegeben') AND zeit<?", (jetzt - 14 * 86400,))


def zeigen(r, ich, namen, voll=False):
    """Ein Duell aus der Sicht von ich. Nie dabei: die verdeckte Karte des Gegners und kommende Karten."""
    bin_von = r["von"] == ich
    verlauf = json.loads(r["verlauf"])
    v, a, topf = stand(verlauf)
    d = {"id": r["id"], "gegner": namen.get(r["an"] if bin_von else r["von"], "?"), "gefordert": bin_von,
         "stapel": r["stapel"], "runden": r["runden"], "runde": len(verlauf), "status": r["status"],
         "dran": r["status"] == "laeuft" and r["dran"] == ich, "meine": v if bin_von else a, "seine": a if bin_von else v,
         "topf": topf, "zeit": r["zeit"],
         "sieg": None if r["status"] not in ("fertig", "aufgegeben") else 0 if r["sieger"] is None else 1 if r["sieger"] == ich else -1}
    if voll and r["karten"]:
        k = json.loads(r["karten"])
        meine, seine = (k["von"], k["an"]) if bin_von else (k["an"], k["von"])
        d["verlauf"] = [{"w": z["w"], "e": z["e"] if bin_von else -z["e"], "ich": meine[i], "er": seine[i], "meineWahl": z["wer"] == ich}
                        for i, z in enumerate(verlauf)]
        if r["status"] == "laeuft":
            d["karte"] = meine[len(verlauf)]
    return d


def lage(c, ich):
    """Kurzfassung fuer Hinweise: wer fordert mich heraus, wo bin ich am Zug?"""
    jetzt = int(time.time())
    aufraeumen(c, jetzt)
    return {
        "fordern": [r["name"] for r in c.execute("""SELECT b.name FROM quartett q JOIN benutzer b ON b.id=q.von
                    WHERE q.an=? AND q.status='offen' ORDER BY q.id""", (ich,))],
        "dran": [r["name"] for r in c.execute("""SELECT b.name FROM quartett q JOIN benutzer b
                    ON b.id=CASE WHEN q.von=? THEN q.an ELSE q.von END
                    WHERE q.status='laeuft' AND q.dran=? ORDER BY q.id""", (ich, ich))]}


def liste(c, ich):
    aufraeumen(c, int(time.time()))
    namen = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM benutzer")}
    bilanz = {}
    for r in c.execute("SELECT von, an, sieger FROM quartett WHERE status IN ('fertig','aufgegeben') AND (von=? OR an=?)", (ich, ich)):
        b = bilanz.setdefault(r["an"] if r["von"] == ich else r["von"], [0, 0, 0])
        b[1 if r["sieger"] is None else 0 if r["sieger"] == ich else 2] += 1
    mit = {r["benutzer_id"] for r in c.execute("SELECT DISTINCT benutzer_id FROM arena_schluessel")}
    spieler = [{"id": r["id"], "name": r["name"], "verbunden": r["id"] in mit, "bilanz": bilanz.get(r["id"], [0, 0, 0])}
               for r in c.execute("""SELECT id, name FROM benutzer WHERE id<>? AND admin=0 AND muss_wechseln=0
                                     ORDER BY name COLLATE NOCASE""", (ich,))]
    duelle = c.execute("""SELECT * FROM quartett WHERE (von=? OR an=?) AND status IN ('offen','laeuft') ORDER BY zeit DESC""", (ich, ich)).fetchall()
    alte = c.execute("""SELECT * FROM quartett WHERE (von=? OR an=?) AND status NOT IN ('offen','laeuft','zurueck')
                        ORDER BY zeit DESC, id DESC LIMIT 8""", (ich, ich)).fetchall()
    return {"spieler": spieler, "duelle": [zeigen(r, ich, namen) for r in duelle], "alte": [zeigen(r, ich, namen) for r in alte],
            "siege": sum(b[0] for b in bilanz.values())}


def ausfuehren(c, ich, b, repo, tabellen, norm):
    """Eine Anfrage der Arena. c: offene Datenbank (der Aufrufer sperrt), ich: Konto-Nummer, b: Anfrage."""
    aktion, jetzt = b.get("aktion"), int(time.time())
    if aktion == "liste":
        return liste(c, ich)
    aufraeumen(c, jetzt)

    def zahl(k):
        x = b.get(k)
        if isinstance(x, bool) or not isinstance(x, int) or abs(x) > 10 ** 12:
            raise Nein(400, "Ungültige Anfrage.")
        return x

    def offene(wer):
        return c.execute("SELECT COUNT(*) FROM quartett WHERE (von=? OR an=?) AND status IN ('offen','laeuft')", (wer, wer)).fetchone()[0]

    def antwort(did):
        r = c.execute("SELECT * FROM quartett WHERE id=?", (did,)).fetchone()
        return zeigen(r, ich, {x["id"]: x["name"] for x in c.execute("SELECT id, name FROM benutzer")}, True)

    if aktion == "fordern":
        an, runden, stapel = zahl("an"), zahl("runden"), b.get("stapel")
        if runden not in LAENGEN or stapel not in [s["id"] for s in stapel_liste(repo)]:
            raise Nein(400, "Ungültige Anfrage.")
        g = c.execute("SELECT name FROM benutzer WHERE id=? AND admin=0 AND muss_wechseln=0", (an,)).fetchone()
        if not g or an == ich:
            raise Nein(404, "Diesen Mitspieler gibt es nicht.")
        if c.execute("SELECT 1 FROM quartett WHERE status IN ('offen','laeuft') AND ((von=? AND an=?) OR (von=? AND an=?))",
                     (ich, an, an, ich)).fetchone():
            raise Nein(409, "Zwischen dir und %s ist schon ein Duell offen." % g["name"])
        if offene(ich) >= HOECHSTENS:
            raise Nein(409, "Du hast schon %d offene Duelle. Spiel zuerst eines fertig." % HOECHSTENS)
        if offene(an) >= HOECHSTENS:
            raise Nein(409, "%s hat gerade zu viele offene Duelle." % g["name"])
        did = c.execute("INSERT INTO quartett(von,an,stapel,runden,status,erstellt,zeit) VALUES(?,?,?,?,'offen',?,?)",
                        (ich, an, stapel, runden, jetzt, jetzt)).lastrowid
        return antwort(did)

    did = zahl("id")
    r = c.execute("SELECT * FROM quartett WHERE id=? AND (von=? OR an=?)", (did, ich, ich)).fetchone()
    if not r:
        raise Nein(404, "Dieses Duell gibt es nicht mehr.")
    if aktion == "spiel":
        return antwort(did)
    if aktion in ("annehmen", "ablehnen", "zurueck"):
        if r["status"] != "offen" or (r["von"] == ich) != (aktion == "zurueck"):
            raise Nein(409, "Das geht bei diesem Duell nicht mehr.")
        if aktion == "annehmen":
            k = karten_mischen(repo, tabellen, norm, r["stapel"], r["runden"])
            c.execute("UPDATE quartett SET status='laeuft', karten=?, runden=?, dran=?, zeit=? WHERE id=?",
                      (json.dumps(k, ensure_ascii=False), len(k["von"]), secrets.choice([r["von"], r["an"]]), jetzt, did))
        else:
            c.execute("UPDATE quartett SET status=?, zeit=? WHERE id=?", ("zurueck" if aktion == "zurueck" else "abgelehnt", jetzt, did))
        return antwort(did)
    gegner = r["an"] if r["von"] == ich else r["von"]
    if r["status"] != "laeuft":
        raise Nein(409, "Dieses Duell ist schon zu Ende.")
    if aktion == "aufgeben":
        c.execute("UPDATE quartett SET status='aufgegeben', sieger=?, dran=NULL, zeit=? WHERE id=?", (gegner, jetzt, did))
        return antwort(did)
    if aktion == "waehlen":
        verlauf, wert = json.loads(r["verlauf"]), zahl("wert")
        if not 0 <= wert < len(WERTE):
            raise Nein(400, "Ungültige Anfrage.")
        if r["dran"] != ich or zahl("runde") != len(verlauf):
            raise Nein(409, "Du bist gerade nicht am Zug.")
        k, i = json.loads(r["karten"]), len(verlauf)
        e = vergleich(wert, k["von"][i], k["an"][i])
        verlauf.append({"w": wert, "e": e, "wer": ich})
        dran = r["von"] if e > 0 else r["an"] if e < 0 else ich   # bei Gleichstand waehlt der gleiche nochmals
        status, sieger = "laeuft", None
        if len(verlauf) >= r["runden"]:
            v, a, _ = stand(verlauf)
            status, dran, sieger = "fertig", None, r["von"] if v > a else r["an"] if a > v else None
        c.execute("UPDATE quartett SET verlauf=?, dran=?, status=?, sieger=?, zeit=? WHERE id=?",
                  (json.dumps(verlauf), dran, status, sieger, jetzt, did))
        return antwort(did)
    raise Nein(400, "Ungültige Anfrage.")
