#!/usr/bin/env python3
"""Tippspiel-Server fuer Flurin Fussball.

Laeuft auf dem M5 hinter Tailscale Funnel. Nur Python-Standardbibliothek + SQLite.
Die Datenbank liegt AUSSERHALB des Repositorys (Standard: ~/.local/share/flurin-tippspiel/tipps.db).

Start:     python3 server.py                       (hoert auf 127.0.0.1:8090)
Admin:     python3 server.py admin-anlegen NAME     (gibt ein Startpasswort aus)
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
sys.path[:0] = [os.path.join(REPO, "skript"), HIER]   # der Dienst laeuft mit python3 -I, ohne eigenen Ordner im Suchpfad
import auswahl  # noqa: E402
import quellen  # noqa: E402
import quartett  # noqa: E402
DATEN = os.environ.get("FF_DATEN", os.path.join(REPO, "daten.json"))
DB = os.environ.get("FF_DB", os.path.expanduser("~/.local/share/flurin-tippspiel/tipps.db"))
PORT = int(os.environ.get("FF_PORT", "8090"))
LIVE = os.environ.get("FF_LIVE", os.path.expanduser("~/.local/share/flurin-tippspiel/live.json"))
SEITE = os.environ.get("FF_SEITE", "https://flurin-fussball.github.io")
AUDIO = os.environ.get("FF_AUDIO", os.path.expanduser("~/.local/share/flurin-tippspiel/audio"))
FERTIG = {"FT", "AET", "PEN"}
SITZUNG_TAGE = 30
SPERRE_DAUER = 600      # so lange bremst die Anmeldesperre
SPERRE_MERKEN = 3600    # so lange nach dem letzten falschen Versuch bleiben Spitzname und Internet-Adresse gemerkt
COOKIE = "ff_sitzung"
ZH = None  # Zeitzone Zuerich, siehe woche()

try:
    from zoneinfo import ZoneInfo
    ZH = ZoneInfo("Europe/Zurich")
except Exception:  # pragma: no cover
    ZH = dt.timezone(dt.timedelta(hours=1))

WOERTER = ["tor", "ball", "pass", "flanke", "elfer", "kopfball", "pokal", "stadion", "trikot", "dribbel",
           "fallrueckzieher", "abseits", "konter", "freistoss", "ecke", "sturm", "libero", "joker"]

# ---------------------------------------------------------------- Datenbank
_lock = threading.Lock()


class Verbindung(sqlite3.Connection):
    """Schliesst sich am Ende von "with db() as c". Sonst bleibt jeder Zugriff offen, bis bei rund
    1000 offenen Dateien nichts mehr geht (so geschehen am 25.12.2026)."""
    def __exit__(self, *a):
        try:
            return super().__exit__(*a)
        finally:
            self.close()


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=10, check_same_thread=False, factory=Verbindung)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def schema():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS benutzer(
            id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
            hash TEXT NOT NULL, salz TEXT NOT NULL, admin INTEGER DEFAULT 0,
            muss_wechseln INTEGER DEFAULT 1, erstellt INTEGER);
        CREATE TABLE IF NOT EXISTS sitzung(
            token TEXT PRIMARY KEY, benutzer_id INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            ablauf INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS spiel(
            tk TEXT PRIMARY KEY, liga INTEGER, t INTEGER, heim TEXT, gast TEXT,
            gh INTEGER, ga INTEGER, fertig INTEGER DEFAULT 0, status TEXT);
        CREATE TABLE IF NOT EXISTS tipp(
            benutzer_id INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            tk TEXT NOT NULL, h INTEGER NOT NULL, a INTEGER NOT NULL, zeit INTEGER,
            PRIMARY KEY(benutzer_id, tk));
        CREATE TABLE IF NOT EXISTS sperre(schluessel TEXT PRIMARY KEY, anzahl INTEGER, bis INTEGER);
        CREATE TABLE IF NOT EXISTS arena_schluessel(
            hash TEXT PRIMARY KEY, benutzer_id INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            erstellt INTEGER, benutzt INTEGER);
        CREATE TABLE IF NOT EXISTS arena(
            benutzer_id INTEGER PRIMARY KEY REFERENCES benutzer(id) ON DELETE CASCADE, daten TEXT, zeit INTEGER);
        CREATE TABLE IF NOT EXISTS joker(
            benutzer_id INTEGER NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            tk TEXT NOT NULL, zeit INTEGER, PRIMARY KEY(benutzer_id, tk));
        CREATE TABLE IF NOT EXISTS auswahl(bereich TEXT PRIMARY KEY, aus TEXT NOT NULL, zeit INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS ligawahl(id INTEGER PRIMARY KEY, zeit INTEGER NOT NULL, aus TEXT NOT NULL);
        """ + quartett.SCHEMA)
    os.chmod(DB, 0o600)


def sperre_aufraeumen():
    """Loescht alte Eintraege der Anmeldesperre ("bis" = letzter falscher Versuch + SPERRE_DAUER)."""
    with db() as c:
        c.execute("DELETE FROM sperre WHERE bis<=?", (int(time.time()) - SPERRE_MERKEN + SPERRE_DAUER,))


def aufraeumen_laufend():
    while True:
        try:
            sperre_aufraeumen()
        except Exception as e:  # der Server laeuft weiter
            sys.stderr.write("FEHLER Aufraeumen: %r\n" % e)
        time.sleep(60)


def pw_hash(pw, salz=None):
    salz = salz or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salz), 300_000).hex()
    return h, salz


def startpasswort():
    return "%s-%04d-%s" % (secrets.choice(WOERTER), secrets.randbelow(10000), secrets.choice(WOERTER))


def name_ok(name):
    return bool(re.fullmatch(r"[A-Za-zÀ-ÿ0-9][A-Za-zÀ-ÿ0-9 _.\-]{1,19}", name or ""))


# ---------------------------------------------------------------- Spieldaten
_cache = {"mtime": 0, "daten": None}


def daten():
    """Liest daten.json neu, wenn es sich geaendert hat, und archiviert Spiele/Resultate in der DB."""
    try:
        m = os.path.getmtime(DATEN)
    except OSError:
        return _cache["daten"] or {"spiele": [], "ligen": {}, "top": [], "wappen": {}}
    if m != _cache["mtime"]:
        with open(DATEN) as f:
            d = json.load(f)
        with _lock, db() as c:
            for s in d.get("spiele", []):
                tk = s.get("tk")
                if not tk:
                    continue
                fertig = 1 if s.get("s") in FERTIG else 0
                alt = c.execute("SELECT fertig FROM spiel WHERE tk=?", (tk,)).fetchone()
                if alt and alt["fertig"] and not fertig:
                    continue  # fertiges Resultat nie ueberschreiben
                c.execute("""INSERT INTO spiel(tk,liga,t,heim,gast,gh,ga,fertig,status) VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(tk) DO UPDATE SET liga=excluded.liga, t=excluded.t, heim=excluded.heim,
                    gast=excluded.gast, gh=excluded.gh, ga=excluded.ga, fertig=excluded.fertig, status=excluded.status""",
                          (tk, s["l"], s["t"], s["h"], s["a"], s.get("gh"), s.get("ga"), fertig, s.get("s")))
        _cache.update(mtime=m, daten=d)
    return _cache["daten"]


def punkte(th, ta, gh, ga):
    if gh is None or ga is None:
        return None
    if th == gh and ta == ga:
        return 4
    if th - ta == gh - ga:
        return 3
    if (th > ta) - (th < ta) == (gh > ga) - (gh < ga):
        return 2
    return 0


def joker_alle(c):
    """{(Konto, Spiel)} mit Joker: Die Punkte dieses Tipps zaehlen doppelt."""
    return {(r["benutzer_id"], r["tk"]) for r in c.execute("SELECT benutzer_id, tk FROM joker")}


def mal(p, joker):
    return p * 2 if p and joker else p


# ---------------------------------------------------------------- Ligen im Tippspiel (waehlt der Admin)
TIPP_LIGEN = [
    ("Schweiz", [(207, "Super League"), (208, "Challenge League")]),
    ("Europas Ligen", [(78, "Bundesliga (Deutschland)"), (39, "Premier League (England)"), (140, "La Liga (Spanien)"),
                       (135, "Serie A (Italien)"), (61, "Ligue 1 (Frankreich)"), (88, "Eredivisie (Niederlande)"),
                       (94, "Primeira Liga (Portugal)"), (2, "Champions League")]),
    ("Nationalteams", [(1, "WM"), (4, "EM"), (960, "EM-Qualifikation"), (5, "Nations League"),
                       (8, "Frauen-WM"), (1040, "Nations League Frauen")]),
]
LIGA_NAME = {lid: n for _, ligen in TIPP_LIGEN for lid, n in ligen}


def ligawahl():
    """Verlauf der Ligawahl [(Zeit, abgewaehlte Ligen)], aelteste zuerst. Leer = alle Ligen dabei."""
    with db() as c:
        return [(r["zeit"], set(json.loads(r["aus"]))) for r in c.execute("SELECT zeit, aus FROM ligawahl ORDER BY id")]


def aktive_ligen():
    verlauf = ligawahl()
    return set(LIGA_NAME) - (verlauf[-1][1] if verlauf else set())


def zaehler():
    """Funktion (Liga, Anpfiff) -> zaehlt das Spiel? Entscheidend ist die Ligawahl beim Anpfiff,
    so aendert eine spaetere Umstellung nie Punkte aus schon gespielten Spielen."""
    verlauf = ligawahl()

    def zaehlt(liga, t):
        aus = set()
        for zeit, a in verlauf:
            if zeit > t:
                break
            aus = a
        return liga not in aus
    return zaehlt


NATIONAL = {lid for g, ligen in TIPP_LIGEN if g == "Nationalteams" for lid, _ in ligen}


def wappen_fuer(d, teams):
    """{Name: Wappen} wie in den Tabellen der Hauptseite. teams: [(Liga, Name)]"""
    tab = {}
    for t in (d.get("tabellen") or {}).values():
        if not t.get("national"):
            for g in t.get("gruppen") or []:
                for r in g:
                    tab.setdefault(quellen.norm(r["team"]), r["team"])
    alias, bilder, farben = (d.get(x) or {} for x in ("alias", "wappen", "farben"))
    out = {}
    for lid, name in set(teams):
        n = quellen.norm(name)
        k = alias.get(n, n)
        w = {"nat": 1} if lid in NATIONAL else {"n": tab.get(k), "f": bilder.get(k) or bilder.get(n), "c": farben.get(k) or farben.get(n)}
        out[name] = {x: y for x, y in w.items() if y}
    return out


# ---------------------------------------------------------------- Arena (Quiz, Elfmeter, Abzeichen der Hauptseite)
_DATUM = re.compile(r"\d{4}-\d{2}-\d{2}")
STAT_FELDER = ("steckbriefe", "live", "radio", "ansagen", "duelle", "zeitung", "app",
               "quartett", "quartettS", "raetsel", "raetselB", "wenn", "stadien", "freundS")


def _zahl(x, hoch=10 ** 6):
    try:
        return max(0, min(hoch, int(x)))
    except (TypeError, ValueError):
        return 0


def _datum(x):
    return x if isinstance(x, str) and _DATUM.fullmatch(x) else None


def _zeitliste(x, muster, max_eintraege=400):
    """Lieblingsteams/angepinnte Ligen: {Eintrag: Zeit}. Zeit > 0: an seit, Zeit < 0: entfernt um (Millisekunden)."""
    x = x if isinstance(x, dict) else {}
    out = {}
    for k, v in list(x.items())[:2000]:
        k = str(k)
        if not re.fullmatch(muster, k) or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        v = int(v)
        if v and abs(v) < 10 ** 14:
            out[k] = v
    if len(out) > max_eintraege:   # die neusten Aenderungen behalten
        out = dict(sorted(out.items(), key=lambda kv: -abs(kv[1]))[:max_eintraege])
    return out


FAV_MUSTER = r"k:[^\x00-\x1f]{1,80}"
PIN_MUSTER = r"\d{1,6}"


def _zeiten_mischen(a, b):
    """Pro Eintrag gilt die juengere Aenderung (an oder entfernt)."""
    out = dict(b)
    for k, v in a.items():
        if k not in out or abs(v) > abs(out[k]) or (abs(v) == abs(out[k]) and v > out[k]):
            out[k] = v
    return out


def arena_sauber(d):
    """Nur bekannte Felder mit gueltigen Werten (der Stand kommt aus dem Browser)."""
    d = d if isinstance(d, dict) else {}
    abz = d.get("abz") if isinstance(d.get("abz"), dict) else {}
    abz = {k: _datum(v) for k, v in list(abz.items())[:60] if re.fullmatch(r"[a-z0-9]{1,12}", str(k)) and _datum(v)}
    e = d.get("elfer") if isinstance(d.get("elfer"), dict) else {}
    elfer = {k: _zahl(e.get(k)) for k in ("best", "tore", "schuesse")}
    st = d.get("stats") if isinstance(d.get("stats"), dict) else {}
    tabs = st.get("tabellen") if isinstance(st.get("tabellen"), list) else []
    stats = {k: _zahl(st.get(k)) for k in STAT_FELDER}
    stats["tabellen"] = sorted({str(t)[:8] for t in tabs[:80] if re.fullmatch(r"\d{1,6}", str(t))})
    b = d.get("besuch") if isinstance(d.get("besuch"), dict) else {}
    besuch = {"letzter": _datum(b.get("letzter")), "serie": _zahl(b.get("serie"), 100000)}
    q = d.get("quiz") if isinstance(d.get("quiz"), dict) else {}
    qs = q.get("stat") if isinstance(q.get("stat"), dict) else {}
    antw = q.get("antworten") if isinstance(q.get("antworten"), list) else []
    quiz = {"datum": _datum(q.get("datum")), "antworten": [_zahl(a, 9) for a in antw[:10]],
            "stat": {"tage": _zahl(qs.get("tage")), "perfekt": _zahl(qs.get("perfekt")), "serie": _zahl(qs.get("serie")),
                     "letzter": _datum(qs.get("letzter"))}}
    return {"abz": abz, "elfer": elfer, "stats": stats, "besuch": besuch, "quiz": quiz,
            "fav": _zeitliste(d.get("fav"), FAV_MUSTER), "pins": _zeitliste(d.get("pins"), PIN_MUSTER, 200)}


def _folgetag(frueher, spaeter):
    try:
        return dt.date.fromisoformat(spaeter) - dt.date.fromisoformat(frueher) == dt.timedelta(days=1)
    except (TypeError, ValueError):
        return False


def _serie_mischen(x, y, feld="serie"):
    """Serie aus zwei Geraeten: am selben Tag das Maximum, am Folgetag weitergezaehlt."""
    if (x["letzter"] or "") == (y["letzter"] or ""):
        return x["letzter"], max(x[feld], y[feld])
    neu, alt = (x, y) if (x["letzter"] or "") > (y["letzter"] or "") else (y, x)
    if _folgetag(alt["letzter"], neu["letzter"]):
        return neu["letzter"], max(neu[feld], alt[feld] + 1)
    return neu["letzter"], neu[feld]


def arena_mischen(a, b):
    """Zwei Staende zusammenfuehren, ohne dass etwas verloren geht."""
    a, b = arena_sauber(a), arena_sauber(b)
    abz = dict(b["abz"])
    for k, v in a["abz"].items():
        abz[k] = min(v, abz[k]) if k in abz else v
    elfer = {k: max(a["elfer"][k], b["elfer"][k]) for k in a["elfer"]}
    stats = {k: max(a["stats"][k], b["stats"][k]) for k in STAT_FELDER}
    stats["tabellen"] = sorted(set(a["stats"]["tabellen"]) | set(b["stats"]["tabellen"]))
    letzter, serie = _serie_mischen(a["besuch"], b["besuch"])
    besuch = {"letzter": letzter, "serie": serie}
    qa, qb = a["quiz"], b["quiz"]
    if (qa["datum"] or "") == (qb["datum"] or ""):
        tag = qa if len(qa["antworten"]) >= len(qb["antworten"]) else qb
    else:
        tag = qa if (qa["datum"] or "") > (qb["datum"] or "") else qb
    sa, sb = qa["stat"], qb["stat"]
    letzter, serie = _serie_mischen(sa, sb)
    if (sa["letzter"] or "") == (sb["letzter"] or ""):
        tage = max(sa["tage"], sb["tage"])
    else:
        neuer, alter = (sa, sb) if (sa["letzter"] or "") > (sb["letzter"] or "") else (sb, sa)
        tage = max(neuer["tage"], alter["tage"] + 1 if alter["letzter"] else 0)
    stat = {"tage": tage, "perfekt": max(sa["perfekt"], sb["perfekt"]), "serie": serie, "letzter": letzter}
    quiz = {"datum": tag["datum"], "antworten": tag["antworten"], "stat": stat}
    fav = _zeitliste(_zeiten_mischen(a["fav"], b["fav"]), FAV_MUSTER)
    pins = _zeitliste(_zeiten_mischen(a["pins"], b["pins"]), PIN_MUSTER, 200)
    return {"abz": abz, "elfer": elfer, "stats": stats, "besuch": besuch, "quiz": quiz, "fav": fav, "pins": pins}


def woche(t):
    d = dt.datetime.fromtimestamp(t, ZH).date()
    j, w, _ = d.isocalendar()
    return "%d-W%02d" % (j, w)


def tippwoche(ich):
    """Tippspiel der letzten abgeschlossenen Woche, fuer die Wochen-Zeitung verbundener Geraete."""
    letzte = woche(time.time() - 7 * 86400)
    with db() as c:
        leute = {p["id"]: p["name"] for p in c.execute("SELECT id, name FROM benutzer")}
        rows = c.execute("""SELECT t.benutzer_id, t.tk, t.h, t.a, s.gh, s.ga, s.t, s.liga FROM tipp t JOIN spiel s ON s.tk=t.tk
                            WHERE s.fertig=1 AND s.t>=?""", (int(time.time()) - 16 * 86400,)).fetchall()
        joker = joker_alle(c)
    w, zaehlt = {}, zaehler()
    for r in rows:
        if not zaehlt(r["liga"], r["t"]):
            continue
        p = mal(punkte(r["h"], r["a"], r["gh"], r["ga"]), (r["benutzer_id"], r["tk"]) in joker)
        if p is None or woche(r["t"]) != letzte or r["benutzer_id"] not in leute:
            continue
        w[r["benutzer_id"]] = w.get(r["benutzer_id"], 0) + p
    liste = sorted(({"name": leute[i], "pkt": v, "ich": i == ich} for i, v in w.items()), key=lambda x: (-x["pkt"], x["name"].lower()))
    return {"kw": letzte, "liste": liste[:5] + [x for x in liste[5:] if x["ich"]]}


# ---------------------------------------------------------------- HTTP
class Fehler(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code, self.text = code, text


class Handler(BaseHTTPRequestHandler):
    server_version = "FlurinTippspiel/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):  # keine IPs ins Log
        sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args if "/api/login" not in str(args) else "login"))

    # ---- Hilfen
    def ip(self):
        xff = self.headers.get("X-Forwarded-For", "")
        return xff.split(",")[0].strip() if xff and self.client_address[0] in ("127.0.0.1", "::1") else self.client_address[0]

    def senden(self, code, body, typ="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10000:
            raise Fehler(413, "Zu gross.")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise Fehler(400, "Ungültige Anfrage.")

    def benutzer(self, pflicht=True):
        roh = self.headers.get("Cookie", "")
        k = cookies.SimpleCookie()
        try:
            k.load(roh)
        except cookies.CookieError:
            pass
        token = k[COOKIE].value if COOKIE in k else ""
        if token:
            th = hashlib.sha256(token.encode()).hexdigest()
            with db() as c:
                r = c.execute("""SELECT b.* FROM sitzung s JOIN benutzer b ON b.id=s.benutzer_id
                                 WHERE s.token=? AND s.ablauf>?""", (th, int(time.time()))).fetchone()
            if r:
                return r
        if pflicht:
            raise Fehler(401, "Bitte anmelden.")
        return None

    # ---- Routen
    def do_GET(self):
        self.verteilen("GET")

    def do_POST(self):
        self.verteilen("POST")

    def do_OPTIONS(self):  # Vorabfrage des Browsers fuer /api/arena und /api/quartett (Hauptseite auf GitHub Pages)
        if urlparse(self.path).path not in ("/api/arena", "/api/quartett"):
            return self.senden(404, {"fehler": "Nicht gefunden."})
        self.send_response(204)
        for k, v in self.arena_cors() + [("Access-Control-Allow-Methods", "POST"),
                                         ("Access-Control-Allow-Headers", "Authorization, Content-Type"),
                                         ("Access-Control-Max-Age", "86400"), ("Content-Length", "0")]:
            self.send_header(k, v)
        self.end_headers()

    def verteilen(self, methode):
        pfad = urlparse(self.path).path
        try:
            if methode == "GET" and pfad in ("/", "/index.html"):
                with open(os.path.join(HIER, "tippspiel.html"), "rb") as f:
                    return self.senden(200, f.read(), "text/html; charset=utf-8")
            if methode == "GET" and re.fullmatch(r"/wappen/[0-9a-f]{12}\.png", pfad):
                p = os.path.join(REPO, pfad.lstrip("/"))
                if os.path.exists(p):
                    with open(p, "rb") as f:
                        return self.senden(200, f.read(), "image/png", [("Cache-Control", "max-age=86400")])
                raise Fehler(404, "Nicht gefunden.")
            if methode == "GET" and pfad == "/api/live":
                return self.live()
            if methode == "GET" and pfad == "/api/audio":
                return self.audio_index()
            m = re.fullmatch(r"/audio/((?:(?:radio|woche)-\d{4}-\d{2}-\d{2})|(?:tor-\d{1,12}-\d{1,2}))\.mp3", pfad) if methode == "GET" else None
            if m:
                return self.audio_datei(m.group(1) + ".mp3")
            m = re.fullmatch(r"/kalender/([a-z0-9 ]{2,60})\.ics", unquote(pfad)) if methode == "GET" else None
            if m:
                return self.kalender(m.group(1))
            if methode == "POST" and pfad == "/api/arena":
                return self.arena_abgleich()
            if methode == "POST" and pfad == "/api/quartett":
                return self.quartett_duell()
            if not pfad.startswith("/api/"):
                raise Fehler(404, "Nicht gefunden.")
            if methode == "POST" and self.headers.get("X-Tippspiel") != "1":
                raise Fehler(403, "Nicht erlaubt.")
            name = (methode + " " + pfad[5:]).replace("/", "_").replace(" ", "_")
            f = getattr(self, "api_" + name, None)
            if not f:
                raise Fehler(404, "Nicht gefunden.")
            f()
        except Fehler as e:
            self.senden(e.code, {"fehler": e.text})
        except Exception as e:  # nie Details an Besucher
            sys.stderr.write("FEHLER %s: %r\n" % (pfad, e))
            self.senden(500, {"fehler": "Da ist etwas schiefgegangen."})

    # ---- Anmelden
    def sperre_pruefen(self, schluessel):
        with db() as c:
            r = c.execute("SELECT * FROM sperre WHERE schluessel=?", (schluessel,)).fetchone()
        # Pro Name 5 Versuche; pro Internetanschluss 20 (eine Familie teilt sich oft einen Anschluss)
        grenze = 20 if schluessel.startswith("ip:") else 5
        if r and r["anzahl"] >= grenze and r["bis"] > time.time():
            raise Fehler(429, "Zu viele falsche Versuche. Bitte 10 Minuten warten.")

    def sperre_zaehlen(self, schluessel, ok):
        with db() as c:
            if ok:
                c.execute("DELETE FROM sperre WHERE schluessel=?", (schluessel,))
            else:
                c.execute("""INSERT INTO sperre VALUES(?,1,?) ON CONFLICT(schluessel) DO UPDATE SET
                             anzahl=CASE WHEN bis<? THEN 1 ELSE anzahl+1 END, bis=?""",
                          (schluessel, int(time.time()) + SPERRE_DAUER, int(time.time()), int(time.time()) + SPERRE_DAUER))

    # ---- Oeffentlich: Live-Resultate fuer die Hauptseite (GitHub Pages)
    def live(self):
        try:
            with open(LIVE, "rb") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        try:   # Lebenszeichen von skript/live.py fuer die Ampel
            with open(os.path.join(os.path.dirname(LIVE), "status.json"), "rb") as f:
                status = json.load(f)
        except (OSError, ValueError):
            status = {}
        body = {"stand": d.get("stand"), "spiele": d.get("spiele") or {},
                "andere": d.get("andere") or {}, "andere_stand": d.get("andere_stand"),
                "geprueft": status.get("ok"), "grund": status.get("grund") or ""}
        self.senden(200, body, extra=[("Access-Control-Allow-Origin", SEITE), ("Vary", "Origin")])

    # ---- Oeffentlich: Morgen-Radio und Tor-Ansagen (Dateien von skript/radio.py)
    def audio_index(self):
        try:
            with open(os.path.join(AUDIO, "index.json")) as f:
                ix = json.load(f)
        except (OSError, ValueError):
            ix = {}
        tore = {fid: {i: v["datei"] for i, v in t.items()} for fid, t in (ix.get("tore") or {}).items()}
        self.senden(200, {"radio": ix.get("radio"), "woche": ix.get("woche"), "tore": tore}, extra=[("Access-Control-Allow-Origin", SEITE), ("Vary", "Origin")])

    def audio_datei(self, datei):
        p = os.path.join(AUDIO, datei)
        try:
            with open(p, "rb") as f:
                daten_ = f.read()
        except OSError:
            raise Fehler(404, "Nicht gefunden.")
        n, von, bis, code = len(daten_), 0, len(daten_) - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if m and (m.group(1) or m.group(2)):  # Safari spielt Audio nur mit Teil-Abrufen
            if m.group(1):
                von = int(m.group(1))
                bis = min(int(m.group(2)), n - 1) if m.group(2) else n - 1
            else:
                von, bis = max(0, n - int(m.group(2))), n - 1
            if von > bis or von >= n:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % n)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            code = 206
        teil = daten_[von:bis + 1]
        self.send_response(code)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(teil)))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (von, bis, n))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", SEITE)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(teil)

    # ---- Arena: Stand der Hauptseite beim Konto speichern (Schluessel pro Geraet statt Cookie)
    def arena_cors(self):
        return [("Access-Control-Allow-Origin", SEITE), ("Vary", "Origin")]

    def quartett_duell(self):
        """Quartett gegen andere Konten, angemeldet mit dem Arena-Schluessel des Geraets."""
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        try:
            b = self.json_body()
            if not isinstance(b, dict):
                raise Fehler(400, "Ungültige Anfrage.")
            d = daten()
            with _lock, db() as c:
                r = c.execute("SELECT benutzer_id FROM arena_schluessel WHERE hash=?",
                              (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
                if not r:
                    raise Fehler(401, "Nicht verbunden.")
                tabellen = {str(k): v for k, v in (d.get("tabellen") or {}).items()}
                body = quartett.ausfuehren(c, r["benutzer_id"], b, REPO, tabellen, quellen.norm)
        except (Fehler, quartett.Nein) as e:
            return self.senden(e.code, {"fehler": e.text}, extra=self.arena_cors())
        self.senden(200, body, extra=self.arena_cors())

    def api_GET_quartett(self):
        """Hinweis im Tippspiel: offene Herausforderungen und Duelle, bei denen man am Zug ist."""
        ich = self.benutzer()
        with _lock, db() as c:
            self.senden(200, quartett.lage(c, ich["id"]))

    def arena_abgleich(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        if not re.fullmatch(r"[A-Za-z0-9_\-]{30,80}", token):
            return self.senden(401, {"fehler": "Nicht verbunden."}, extra=self.arena_cors())
        th = hashlib.sha256(token.encode()).hexdigest()
        with _lock, db() as c:
            r = c.execute("""SELECT b.id, b.name FROM arena_schluessel a JOIN benutzer b ON b.id=a.benutzer_id
                             WHERE a.hash=?""", (th,)).fetchone()
            if not r:
                return self.senden(401, {"fehler": "Nicht verbunden."}, extra=self.arena_cors())
            try:
                neu = self.json_body()
            except Fehler as e:
                return self.senden(e.code, {"fehler": e.text}, extra=self.arena_cors())
            alt = c.execute("SELECT daten FROM arena WHERE benutzer_id=?", (r["id"],)).fetchone()
            try:
                alt = json.loads(alt["daten"]) if alt else {}
            except ValueError:
                alt = {}
            stand = arena_mischen(alt, neu)
            c.execute("""INSERT INTO arena(benutzer_id, daten, zeit) VALUES(?,?,?)
                         ON CONFLICT(benutzer_id) DO UPDATE SET daten=excluded.daten, zeit=excluded.zeit""",
                      (r["id"], json.dumps(stand, separators=(",", ":")), int(time.time())))
            c.execute("UPDATE arena_schluessel SET benutzt=? WHERE hash=?", (int(time.time()), th))
        self.senden(200, {"name": r["name"], "stand": stand, "tippwoche": tippwoche(r["id"])}, extra=self.arena_cors())

    def api_POST_arena_verbinden(self):
        """Angemeldetes Konto erzeugt einen Schluessel fuer die Arena auf diesem Geraet."""
        ich = self.benutzer()
        if ich["muss_wechseln"]:
            raise Fehler(403, "Bitte zuerst ein eigenes Passwort wählen.")
        token = secrets.token_urlsafe(32)
        with _lock, db() as c:
            c.execute("INSERT INTO arena_schluessel VALUES(?,?,?,?)",
                      (hashlib.sha256(token.encode()).hexdigest(), ich["id"], int(time.time()), int(time.time())))
            # hoechstens 10 Geraete pro Konto, die aeltesten fallen weg
            c.execute("""DELETE FROM arena_schluessel WHERE benutzer_id=? AND hash NOT IN
                         (SELECT hash FROM arena_schluessel WHERE benutzer_id=? ORDER BY benutzt DESC LIMIT 10)""",
                      (ich["id"], ich["id"]))
        self.senden(200, {"schluessel": token, "name": ich["name"], "ziel": SEITE + "/"})

    def api_POST_arena_trennen(self):
        ich = self.benutzer()
        with db() as c:
            n = c.execute("DELETE FROM arena_schluessel WHERE benutzer_id=?", (ich["id"],)).rowcount
        self.senden(200, {"getrennt": n})

    def api_GET_arena_geraete(self):
        ich = self.benutzer()
        with db() as c:
            n = c.execute("SELECT COUNT(*) FROM arena_schluessel WHERE benutzer_id=?", (ich["id"],)).fetchone()[0]
        self.senden(200, {"geraete": n})

    # ---- Oeffentlich: Kalender-Abo fuer ein Team (iCalendar)
    def kalender(self, team):
        try:
            with open(os.path.join(REPO, "kalender.json")) as f:
                kal = json.load(f).get("spiele") or []
        except (OSError, ValueError):
            kal = []
        d = daten()
        ligen = d.get("ligen", {})
        tab = {str(k): v for k, v in (d.get("tabellen") or {}).items()}
        spiele = [z for z in kal if len(z) >= 7 and team in (z[5], z[6])]
        anzeige = next((z[3] if z[5] == team else z[4] for z in spiele), team)

        def esc(x):
            return str(x).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", " ")

        def zeit(t):
            return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        jetzt = zeit(int(time.time()))
        z_ = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Flurin Fussball//Kalender//DE", "CALSCALE:GREGORIAN",
              "METHOD:PUBLISH", "X-WR-CALNAME:" + esc("⚽ " + anzeige), "X-WR-TIMEZONE:Europe/Zurich",
              "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H"]
        for z in spiele:
            tk, lid, t, h, a = z[:5]
            liga = (tab.get(str(lid)) or {}).get("name") or (ligen.get(str(lid)) or {}).get("n", "")
            wann, zusatz, text = ["DTSTART:" + zeit(t), "DTEND:" + zeit(t + 2 * 3600)], "", "Anstosszeit ohne Gewähr."
            if len(z) > 8:   # Termin noch offen: ganzer Tag statt erfundener Uhrzeit
                tag = dt.datetime.fromtimestamp(t, ZH).date()
                wann = ["DTSTART;VALUE=DATE:" + tag.strftime("%Y%m%d"),
                        "DTEND;VALUE=DATE:" + (tag + dt.timedelta(days=1)).strftime("%Y%m%d")]
                zusatz, text = " (Termin offen)", "Der genaue Termin steht noch nicht fest."
            z_ += ["BEGIN:VEVENT", "UID:" + hashlib.sha1(tk.encode()).hexdigest() + "@flurin-fussball",
                   "DTSTAMP:" + jetzt] + wann + [
                   "SUMMARY:" + esc("⚽ %s gegen %s%s" % (h, a, zusatz)),
                   "DESCRIPTION:" + esc("%s. %s %s" % (liga, text, SEITE)),
                   "END:VEVENT"]
        z_.append("END:VCALENDAR")
        self.senden(200, "\r\n".join(z_) + "\r\n", "text/calendar; charset=utf-8",
                    [("Content-Disposition", 'inline; filename="kalender.ics"')])

    def api_POST_login(self):
        b = self.json_body()
        name, pw = str(b.get("name", "")).strip(), str(b.get("passwort", ""))
        for s in ("n:" + name.lower(), "ip:" + self.ip()):
            self.sperre_pruefen(s)
        with db() as c:
            r = c.execute("SELECT * FROM benutzer WHERE name=?", (name,)).fetchone()
        ok = bool(r) and hmac.compare_digest(pw_hash(pw, r["salz"])[0], r["hash"])
        if not r:
            pw_hash(pw)  # gleiche Rechenzeit
        for s in ("n:" + name.lower(), "ip:" + self.ip()):
            self.sperre_zaehlen(s, ok)
        if not ok:
            raise Fehler(401, "Name oder Passwort falsch.")
        token = secrets.token_urlsafe(32)
        with db() as c:
            c.execute("DELETE FROM sitzung WHERE ablauf<?", (int(time.time()),))
            c.execute("INSERT INTO sitzung VALUES(?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), r["id"],
                                                          int(time.time()) + SITZUNG_TAGE * 86400))
        sicher = "" if self.headers.get("Host", "").startswith(("localhost", "127.0.0.1")) else "; Secure"
        self.senden(200, {"ok": True}, extra=[("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s"
                                                % (COOKIE, token, SITZUNG_TAGE * 86400, sicher))])

    def api_POST_logout(self):
        roh = self.headers.get("Cookie", "")
        k = cookies.SimpleCookie()
        k.load(roh)
        if COOKIE in k:
            with db() as c:
                c.execute("DELETE FROM sitzung WHERE token=?", (hashlib.sha256(k[COOKIE].value.encode()).hexdigest(),))
        self.senden(200, {"ok": True}, extra=[("Set-Cookie", "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0" % COOKIE)])

    def api_GET_ich(self):
        u = self.benutzer()
        self.senden(200, {"name": u["name"], "admin": bool(u["admin"]), "muss_wechseln": bool(u["muss_wechseln"])})

    def api_POST_passwort(self):
        u = self.benutzer()
        b = self.json_body()
        alt, neu = str(b.get("alt", "")), str(b.get("neu", ""))
        if not hmac.compare_digest(pw_hash(alt, u["salz"])[0], u["hash"]):
            raise Fehler(400, "Das bisherige Passwort stimmt nicht.")
        if len(neu) < 6 or len(neu) > 100:
            raise Fehler(400, "Das neue Passwort braucht mindestens 6 Zeichen.")
        if neu == alt:
            raise Fehler(400, "Bitte ein anderes Passwort wählen.")
        h, s = pw_hash(neu)
        with db() as c:
            c.execute("UPDATE benutzer SET hash=?, salz=?, muss_wechseln=0 WHERE id=?", (h, s, u["id"]))
        self.senden(200, {"ok": True})

    # ---- Tippen
    def api_GET_spiele(self):
        u = self.benutzer()
        if u["muss_wechseln"]:
            raise Fehler(403, "Bitte zuerst ein eigenes Passwort wählen.")
        d = daten()
        jetzt = int(time.time())
        top, zaehlt = aktive_ligen(), zaehler()
        with db() as c:
            meine = {r["tk"]: r for r in c.execute("SELECT * FROM tipp WHERE benutzer_id=?", (u["id"],))}
            offen = [s for s in d.get("spiele", []) if s.get("tk") and s["l"] in top
                     and s.get("s") not in FERTIG and s["t"] > jetzt and s["t"] < jetzt + 8 * 86400
                     and s.get("s") not in ("PST", "CANC", "ABD")]
            seit = jetzt - 10 * 86400
            vorbei = c.execute("SELECT * FROM spiel WHERE t<=? AND t>? ORDER BY t DESC", (jetzt, seit)).fetchall()
            joker = joker_alle(c)
            # Wochen, in denen der Joker schon gespielt ist: {Woche: Spiel}
            fest = {woche(r["t"]): "%s gegen %s" % (r["heim"], r["gast"]) for r in self.joker_spiele(c, u["id"])
                    if self.joker_fest(r, jetzt)}
            alle_tipps = {}
            for r in c.execute("""SELECT t.benutzer_id, t.tk, t.h, t.a, b.name FROM tipp t JOIN benutzer b ON b.id=t.benutzer_id
                                  JOIN spiel s ON s.tk=t.tk WHERE s.t<=? AND s.t>?""", (jetzt, seit)):
                alle_tipps.setdefault(r["tk"], []).append(r)
        ligen = d.get("ligen", {})
        def liga(lid):
            return (ligen.get(str(lid)) or {}).get("n") or LIGA_NAME.get(lid, "")
        out_offen = [{"tk": s["tk"], "liga": liga(s["l"]), "l": s["l"], "t": s["t"], "h": s["h"], "a": s["a"],
                      "tipp": [meine[s["tk"]]["h"], meine[s["tk"]]["a"]] if s["tk"] in meine else None,
                      "woche": woche(s["t"]), "joker": (u["id"], s["tk"]) in joker, "zo": s.get("zo")}
                     for s in sorted(offen, key=lambda s: (bool(s.get("zo")), s["t"]))]
        out_vorbei = []
        for s in vorbei:
            if not zaehlt(s["liga"], s["t"]):
                continue
            tipps = alle_tipps.get(s["tk"], [])
            if not tipps and s["tk"] not in meine:
                continue
            m = meine.get(s["tk"])
            out_vorbei.append({
                "tk": s["tk"], "liga": liga(s["liga"]), "t": s["t"], "h": s["heim"], "a": s["gast"],
                "gh": s["gh"], "ga": s["ga"], "fertig": bool(s["fertig"]), "status": s["status"],
                "tipp": [m["h"], m["a"]] if m else None,
                "punkte": mal(punkte(m["h"], m["a"], s["gh"], s["ga"]), (u["id"], s["tk"]) in joker) if m and s["fertig"] else None,
                "joker": (u["id"], s["tk"]) in joker,
                "andere": sorted([{"name": r["name"], "tipp": [r["h"], r["a"]],
                                   "joker": (r["benutzer_id"], s["tk"]) in joker,
                                   "punkte": mal(punkte(r["h"], r["a"], s["gh"], s["ga"]), (r["benutzer_id"], s["tk"]) in joker) if s["fertig"] else None}
                                  for r in tipps], key=lambda x: x["name"].lower()),
            })
        self.senden(200, {"offen": out_offen, "vorbei": out_vorbei, "joker_fest": fest,
                          "wappen": wappen_fuer(d, [(s["l"], s[x]) for s in out_offen for x in "ha"]
                                                + [(s["liga"], s[x]) for s in vorbei for x in ("heim", "gast")]),
                          "ligen": [n for lid, n in LIGA_NAME.items() if lid in top]})

    def api_POST_tipp(self):
        u = self.benutzer()
        if u["muss_wechseln"]:
            raise Fehler(403, "Bitte zuerst ein eigenes Passwort wählen.")
        b = self.json_body()
        tk = str(b.get("tk", ""))
        try:
            h, a = int(b.get("h")), int(b.get("a"))
        except (TypeError, ValueError):
            raise Fehler(400, "Bitte zwei Zahlen eingeben.")
        if not (0 <= h <= 20 and 0 <= a <= 20):
            raise Fehler(400, "Bitte Zahlen zwischen 0 und 20.")
        d = daten()
        s = next((x for x in d.get("spiele", []) if x.get("tk") == tk), None)
        with db() as c:
            r = c.execute("SELECT * FROM spiel WHERE tk=?", (tk,)).fetchone()
        anpfiff = s["t"] if s else (r["t"] if r else None)
        if anpfiff is None:
            raise Fehler(404, "Spiel nicht gefunden.")
        if time.time() >= anpfiff or (r and r["fertig"]):
            raise Fehler(409, "Zu spät: Das Spiel hat schon begonnen.")
        if (s["l"] if s else r["liga"]) not in aktive_ligen():
            raise Fehler(409, "Diese Liga ist im Tippspiel gerade nicht dabei.")
        with db() as c:
            c.execute("""INSERT INTO tipp VALUES(?,?,?,?,?) ON CONFLICT(benutzer_id,tk)
                         DO UPDATE SET h=excluded.h, a=excluded.a, zeit=excluded.zeit""",
                      (u["id"], tk, h, a, int(time.time())))
        self.senden(200, {"ok": True})

    @staticmethod
    def joker_spiele(c, bid):
        return c.execute("SELECT s.* FROM joker j JOIN spiel s ON s.tk=j.tk WHERE j.benutzer_id=?", (bid,)).fetchall()

    @staticmethod
    def joker_fest(r, jetzt):
        """Der Joker laesst sich nicht mehr verschieben, sobald sein Spiel begonnen hat (ausser es faellt aus)."""
        return r["t"] <= jetzt and r["status"] not in ("PST", "CANC", "ABD")

    def api_POST_joker(self):
        """Joker setzen oder wegnehmen: ein Spiel pro Kalenderwoche (Montag bis Sonntag) zaehlt doppelt."""
        u = self.benutzer()
        if u["muss_wechseln"]:
            raise Fehler(403, "Bitte zuerst ein eigenes Passwort wählen.")
        b = self.json_body()
        tk, an, jetzt = str(b.get("tk", "")), b.get("an") is True, int(time.time())
        daten()
        with _lock, db() as c:
            s = c.execute("SELECT * FROM spiel WHERE tk=?", (tk,)).fetchone()
            if not s:
                raise Fehler(404, "Spiel nicht gefunden.")
            if jetzt >= s["t"] or s["fertig"]:
                raise Fehler(409, "Zu spät: Das Spiel hat schon begonnen.")
            if s["liga"] not in LIGA_NAME:
                raise Fehler(409, "Diese Liga ist im Tippspiel nicht dabei.")
            if an and any(x.get("tk") == tk and x.get("zo") for x in daten().get("spiele", [])):
                raise Fehler(409, "Der Termin steht noch nicht fest. Den Joker kannst du setzen, sobald er bekannt ist.")
            if not c.execute("SELECT 1 FROM tipp WHERE benutzer_id=? AND tk=?", (u["id"], tk)).fetchone():
                raise Fehler(409, "Tippe zuerst das Resultat, dann setze den Joker.")
            andere = [r for r in self.joker_spiele(c, u["id"]) if r["tk"] != tk and woche(r["t"]) == woche(s["t"])] if an else []
            if any(self.joker_fest(r, jetzt) for r in andere):
                raise Fehler(409, "Dein Joker dieser Woche ist schon gespielt.")
            for r in andere:
                c.execute("DELETE FROM joker WHERE benutzer_id=? AND tk=?", (u["id"], r["tk"]))
            if an:
                c.execute("INSERT OR IGNORE INTO joker VALUES(?,?,?)", (u["id"], tk, jetzt))
            else:
                c.execute("DELETE FROM joker WHERE benutzer_id=? AND tk=?", (u["id"], tk))
        self.senden(200, {"ok": True, "joker": an})

    def api_GET_rangliste(self):
        self.benutzer()
        daten()
        with db() as c:
            leute = c.execute("SELECT id, name FROM benutzer ORDER BY name COLLATE NOCASE").fetchall()
            rows = c.execute("""SELECT t.benutzer_id, t.tk, t.h, t.a, s.gh, s.ga, s.t, s.liga FROM tipp t
                                JOIN spiel s ON s.tk=t.tk WHERE s.fertig=1""").fetchall()
            joker = joker_alle(c)
        gesamt = {p["id"]: {"name": p["name"], "pkt": 0, "exakt": 0, "tipps": 0} for p in leute}
        wochen, zaehlt = {}, zaehler()
        for r in rows:
            if not zaehlt(r["liga"], r["t"]):
                continue
            p = punkte(r["h"], r["a"], r["gh"], r["ga"])
            g = gesamt.get(r["benutzer_id"])
            if g is None or p is None:
                continue
            g["tipps"] += 1
            g["exakt"] += p == 4
            p = mal(p, (r["benutzer_id"], r["tk"]) in joker)
            g["pkt"] += p
            w = wochen.setdefault(woche(r["t"]), {})
            w[r["benutzer_id"]] = w.get(r["benutzer_id"], 0) + p
        liste = sorted(gesamt.values(), key=lambda x: (-x["pkt"], -x["exakt"], x["name"].lower()))
        diese = woche(time.time())
        sieger = []
        for kw in sorted(wochen, reverse=True):
            w = wochen[kw]
            if kw == diese or not w:
                continue
            best = max(w.values())
            if best > 0:
                sieger.append({"kw": kw, "pkt": best, "namen": sorted(gesamt[i]["name"] for i, v in w.items() if v == best and i in gesamt)})
        pokale = {}
        for s in sieger:
            for n in s["namen"]:
                pokale[n] = pokale.get(n, 0) + 1
        for x in liste:
            x["pokale"] = pokale.get(x["name"], 0)
        woche_liste = sorted(({"name": gesamt[i]["name"], "pkt": v} for i, v in wochen.get(diese, {}).items() if i in gesamt),
                             key=lambda x: (-x["pkt"], x["name"].lower()))
        self.senden(200, {"gesamt": liste, "woche": {"kw": diese, "liste": woche_liste}, "sieger": sieger[:10]})

    def api_GET_abzeichen(self):
        """Abzeichen des angemeldeten Kontos, nur aus Tipps und fertigen Resultaten berechnet."""
        ich = self.benutzer()
        daten()
        with db() as c:
            alle = c.execute("SELECT COUNT(*) FROM tipp WHERE benutzer_id=?", (ich["id"],)).fetchone()[0]
            rows = c.execute("""SELECT t.tk, t.h, t.a, s.gh, s.ga, s.t, s.liga FROM tipp t JOIN spiel s ON s.tk=t.tk
                                WHERE s.fertig=1 AND t.benutzer_id=? ORDER BY s.t""", (ich["id"],)).fetchall()
            andere = c.execute("""SELECT t.benutzer_id, t.tk, t.h, t.a, s.gh, s.ga, s.t, s.liga FROM tipp t
                                  JOIN spiel s ON s.tk=t.tk WHERE s.fertig=1""").fetchall()
            joker = joker_alle(c)
        zaehlt = zaehler()
        rows = [r for r in rows if zaehlt(r["liga"], r["t"])]
        andere = [r for r in andere if zaehlt(r["liga"], r["t"])]
        pkt = exakt = serie = beste_serie = joker_exakt = 0
        for r in rows:
            p = punkte(r["h"], r["a"], r["gh"], r["ga"]) or 0
            exakt += p == 4
            joker_exakt += p == 4 and (ich["id"], r["tk"]) in joker
            pkt += mal(p, (ich["id"], r["tk"]) in joker)
            serie = serie + 1 if p >= 2 else 0
            beste_serie = max(beste_serie, serie)
        summe, wochen = {}, {}
        for r in andere:
            p = mal(punkte(r["h"], r["a"], r["gh"], r["ga"]) or 0, (r["benutzer_id"], r["tk"]) in joker)
            summe[r["benutzer_id"]] = summe.get(r["benutzer_id"], 0) + p
            w = wochen.setdefault(woche(r["t"]), {})
            w[r["benutzer_id"]] = w.get(r["benutzer_id"], 0) + p
        diese = woche(time.time())
        siege = sum(1 for kw, w in wochen.items() if kw != diese and w.get(ich["id"], 0) > 0
                    and w.get(ich["id"]) == max(w.values()))
        fuehrt = len(summe) >= 2 and pkt > 0 and pkt == max(summe.values())
        liste = [
            ("tipp1", "✍️", "Erster Tipp", "Den ersten Tipp abgegeben", alle >= 1),
            ("tipp10", "📝", "Tipp-Fan", "10 Tipps abgegeben", alle >= 10),
            ("tipp50", "📒", "Tipp-Profi", "50 Tipps abgegeben", alle >= 50),
            ("exakt1", "🎯", "Volltreffer", "Ein Resultat ganz genau getippt", exakt >= 1),
            ("exakt5", "🔮", "Hellseher", "5 Resultate ganz genau getippt", exakt >= 5),
            ("serie3", "🔥", "Heisse Serie", "3 Tipps in Folge mit Punkten", beste_serie >= 3),
            ("serie6", "⚡", "Unaufhaltsam", "6 Tipps in Folge mit Punkten", beste_serie >= 6),
            ("pkt25", "🪙", "Punktesammler", "25 Punkte gesammelt", pkt >= 25),
            ("pkt100", "💰", "Punkte-Millionär", "100 Punkte gesammelt", pkt >= 100),
            ("woche", "🏆", "Wochensieger", "Eine Woche gewonnen", siege >= 1),
            ("woche3", "👑", "Seriensieger", "3 Wochen gewonnen", siege >= 3),
            ("joker", "🃏", "Joker-Held", "Mit dem Joker ein Resultat ganz genau getroffen", joker_exakt >= 1),
            ("leader", "🥇", "Tabellenführer", "Auf Platz 1 der Gesamtwertung", fuehrt),
        ]
        self.senden(200, {"abzeichen": [{"id": i, "emo": e, "titel": t, "text": x, "hat": bool(h)} for i, e, t, x, h in liste],
                          "stand": {"tipps": alle, "exakt": exakt, "punkte": pkt, "serie": beste_serie, "siege": siege}})

    # ---- Admin
    def admin(self):
        u = self.benutzer()
        if not u["admin"]:
            raise Fehler(403, "Nur für den Admin.")
        return u

    def api_GET_admin_benutzer(self):
        self.admin()
        with db() as c:
            r = c.execute("""SELECT b.id, b.name, b.admin, b.muss_wechseln, b.erstellt,
                             (SELECT COUNT(*) FROM tipp t WHERE t.benutzer_id=b.id) AS tipps
                             FROM benutzer b ORDER BY b.name COLLATE NOCASE""").fetchall()
        self.senden(200, [dict(x) for x in r])

    def api_GET_admin_ligen(self):
        self.admin()
        d, jetzt, an = daten(), int(time.time()), aktive_ligen()
        spiele = {}
        for s in d.get("spiele", []):
            if s.get("tk") and jetzt < s["t"] < jetzt + 8 * 86400 and s.get("s") not in FERTIG \
                    and s.get("s") not in ("PST", "CANC", "ABD"):
                spiele[s["l"]] = spiele.get(s["l"], 0) + 1
        with db() as c:
            tipps = {r["liga"]: r["n"] for r in c.execute(
                "SELECT s.liga, COUNT(*) AS n FROM tipp t JOIN spiel s ON s.tk=t.tk WHERE s.t>? AND s.fertig=0 GROUP BY s.liga",
                (jetzt,))}
        self.senden(200, [{"gruppe": g, "ligen": [{"id": lid, "name": n, "an": lid in an, "spiele": spiele.get(lid, 0),
                                                   "tipps": tipps.get(lid, 0)} for lid, n in ligen]} for g, ligen in TIPP_LIGEN])

    def api_POST_admin_ligen(self):
        self.admin()
        an = self.json_body().get("an")
        if not isinstance(an, list) or any(isinstance(x, bool) or not isinstance(x, int) or x not in LIGA_NAME for x in an):
            raise Fehler(400, "Ungültige Auswahl.")
        if not an:
            raise Fehler(400, "Mindestens eine Liga muss dabei sein.")
        with _lock:
            if set(an) != aktive_ligen():
                with db() as c:
                    c.execute("INSERT INTO ligawahl(zeit, aus) VALUES(?,?)",
                              (int(time.time()), json.dumps(sorted(set(LIGA_NAME) - set(an)))))
        self.senden(200, {"ok": True, "anzahl": len(set(an))})

    @staticmethod
    def auswahl_gruppen(bereich):
        try:
            with open(os.path.join(REPO, "statistik", "index.json"), encoding="utf-8") as f:
                stat = json.load(f).get("ligen", {})
        except (OSError, ValueError):
            stat = {}
        return auswahl.gruppen(bereich, daten(), stat)

    def api_GET_admin_auswahl(self):
        """Ligen fuer das Quiz des Tages und die Überraschung der Woche (skript/auswahl.py)"""
        self.admin()
        aus = {}
        for b in auswahl.BEREICHE:
            weg = auswahl.abgewaehlt(b, DB)
            aus[b] = [{"gruppe": g, "ligen": [{"id": lid, "name": n, "an": lid not in weg} for lid, n in ligen]}
                      for g, ligen in self.auswahl_gruppen(b)]
        self.senden(200, aus)

    def api_POST_admin_auswahl(self):
        self.admin()
        b = self.json_body()
        bereich, an = b.get("bereich"), b.get("an")
        if not isinstance(bereich, str) or bereich not in auswahl.BEREICHE:
            raise Fehler(400, "Ungültige Auswahl.")
        alle = {lid for _, ligen in self.auswahl_gruppen(bereich) for lid, _ in ligen}
        if not isinstance(an, list) or any(isinstance(x, bool) or not isinstance(x, int) or x not in alle for x in an):
            raise Fehler(400, "Ungültige Auswahl.")
        if not an:
            raise Fehler(400, "Mindestens eine Liga muss dabei sein.")
        if bereich == "quiz" and not set(an) & auswahl.mit_tabelle(daten()):
            raise Fehler(400, "Für das Quiz braucht es mindestens eine Landesliga, sonst gibt es zu wenig Fragen.")
        with _lock, db() as c:
            c.execute("INSERT INTO auswahl VALUES(?,?,?) ON CONFLICT(bereich) DO UPDATE SET aus=excluded.aus, zeit=excluded.zeit",
                      (bereich, json.dumps(sorted(alle - set(an))), int(time.time())))
        self.senden(200, {"ok": True, "anzahl": len(set(an))})

    def api_POST_admin_anlegen(self):
        self.admin()
        name = str(self.json_body().get("name", "")).strip()
        if not name_ok(name):
            raise Fehler(400, "Spitzname: 2 bis 20 Zeichen, Buchstaben, Zahlen, Leerzeichen, Punkt oder Bindestrich.")
        pw = startpasswort()
        h, s = pw_hash(pw)
        try:
            with db() as c:
                c.execute("INSERT INTO benutzer(name,hash,salz,admin,muss_wechseln,erstellt) VALUES(?,?,?,0,1,?)",
                          (name, h, s, int(time.time())))
        except sqlite3.IntegrityError:
            raise Fehler(409, "Diesen Spitznamen gibt es schon.")
        self.senden(200, {"name": name, "startpasswort": pw})

    def api_POST_admin_zuruecksetzen(self):
        self.admin()
        bid = int(self.json_body().get("id", 0))
        pw = startpasswort()
        h, s = pw_hash(pw)
        with db() as c:
            n = c.execute("UPDATE benutzer SET hash=?, salz=?, muss_wechseln=1 WHERE id=?", (h, s, bid)).rowcount
            c.execute("DELETE FROM sitzung WHERE benutzer_id=?", (bid,))
            c.execute("DELETE FROM arena_schluessel WHERE benutzer_id=?", (bid,))
        if not n:
            raise Fehler(404, "Benutzer nicht gefunden.")
        self.senden(200, {"startpasswort": pw})

    def api_POST_admin_umbenennen(self):
        self.admin()
        b = self.json_body()
        bid, name = int(b.get("id", 0)), str(b.get("name", "")).strip()
        if not name_ok(name):
            raise Fehler(400, "Spitzname: 2 bis 20 Zeichen, Buchstaben, Zahlen, Leerzeichen, Punkt oder Bindestrich.")
        try:
            with db() as c:
                n = c.execute("UPDATE benutzer SET name=? WHERE id=?", (name, bid)).rowcount
        except sqlite3.IntegrityError:
            raise Fehler(409, "Diesen Spitznamen gibt es schon.")
        if not n:
            raise Fehler(404, "Benutzer nicht gefunden.")
        self.senden(200, {"ok": True, "name": name})

    def api_POST_admin_loeschen(self):
        u = self.admin()
        bid = int(self.json_body().get("id", 0))
        if bid == u["id"]:
            raise Fehler(400, "Du kannst dich nicht selbst löschen.")
        with db() as c:
            n = c.execute("DELETE FROM benutzer WHERE id=?", (bid,)).rowcount
        if not n:
            raise Fehler(404, "Benutzer nicht gefunden.")
        self.senden(200, {"ok": True})


def admin_anlegen(name):
    schema()
    pw = startpasswort()
    h, s = pw_hash(pw)
    with db() as c:
        if c.execute("SELECT 1 FROM benutzer WHERE name=?", (name,)).fetchone():
            c.execute("UPDATE benutzer SET hash=?, salz=?, admin=1, muss_wechseln=1 WHERE name=?", (h, s, name))
            c.execute("DELETE FROM sitzung WHERE benutzer_id=(SELECT id FROM benutzer WHERE name=?)", (name,))
            c.execute("DELETE FROM sperre WHERE schluessel=?", ("n:" + name.lower(),))
        else:
            c.execute("INSERT INTO benutzer(name,hash,salz,admin,muss_wechseln,erstellt) VALUES(?,?,?,1,1,?)",
                      (name, h, s, int(time.time())))
    print("Admin:", name)
    print("Startpasswort:", pw)


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "admin-anlegen":
        return admin_anlegen(sys.argv[2])
    schema()
    threading.Thread(target=aufraeumen_laufend, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print("Tippspiel laeuft auf http://127.0.0.1:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
