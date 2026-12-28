"""Freie Zusatzquellen ohne API-Football-Abo.

- Spielplan (Vorschau) eine Woche voraus:
    * OpenLigaDB (api.openligadb.de): Bundesliga, Champions League. Genaue Anstosszeiten.
    * openfootball/football.json (CC0, gemeinfrei): weitere grosse Ligen.
- Tabellen: englische Wikipedia, Saisonartikel (CC BY-SA 4.0, Quelle wird genannt).
- Wappen: Wikidata (Logo, P154) -> Wikimedia Commons, nur gemeinfreie Dateien.

Nur Python-Standardbibliothek, laeuft ab Python 3.8.
"""
import datetime as dt
import difflib
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = "FlurinFussball/1.0 (private, nicht kommerzielle Fan-Seite; https://flurin-fussball.github.io/)"
try:
    from zoneinfo import ZoneInfo
    ZH = ZoneInfo("Europe/Zurich")
except Exception:  # aeltere Python-Version
    ZH = dt.timezone(dt.timedelta(hours=1))


def zuerich(t):
    return dt.datetime.fromtimestamp(t, ZH)


def _get(url, pause=1.5, als_json=True, versuche=3):
    for i in range(versuche):
        time.sleep(pause)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                daten = r.read()
            return json.loads(daten) if als_json else daten
        except urllib.error.HTTPError as e:
            if e.code == 429:
                warte = int(e.headers.get("Retry-After") or 30)
                print("  429 bei", url[:80], "warte", warte, file=sys.stderr)
                time.sleep(min(warte, 120))
                continue
            if e.code == 404:
                return None
            print("  HTTP", e.code, url[:100], file=sys.stderr)
        except Exception as e:  # Netzfehler
            print("  Fehler", e, url[:100], file=sys.stderr)
            time.sleep(5)
    return None


# ------------------------------------------------------------------ Namen
STOPP = {"fc", "afc", "cf", "sc", "ac", "as", "ssc", "sv", "club", "de", "the", "calcio", "cd", "ud",
         "rc", "sd", "real", "fk", "sk", "bsc", "1", "vfb", "vfl", "tsg", "us", "ss", "ogc", "losc",
         "rcd", "ca", "sporting", "cp", "sad", "fsv", "bv", "borussia", "football", "hotspur"}
ERSATZ = {"munchen": "munich", "koln": "cologne", "monchengladbach": "gladbach", "internazionale": "inter",
          "atletico": "atletico", "wolverhampton": "wolves", "brighton": "brighton", "nottm": "nottingham"}


VERBAND = re.compile(r"Football (Federation|Association)|Federation of|Association of", re.I)


def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s.replace("&", " "))
    w = [ERSATZ.get(x, x) for x in s.split()]
    k = [x for x in w if x not in STOPP and not re.fullmatch(r"\d{2,4}", x)]
    return " ".join(k or w)


def gleich(a, b):
    """Sind zwei Teamnamen aus verschiedenen Quellen dasselbe Team?"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    sa, sb = set(na.split()), set(nb.split())
    if sa <= sb or sb <= sa:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.82


# Namen, die sich automatisch nicht zuordnen lassen (openfootball schreibt sie ganz anders als API-Football/Wikipedia)
ALIAS = {"clube portugal": "sporting cp", "olympique lyonnais": "lyon", "stade rennais": "rennes", "stade brestois": "brest",
         "queens park rangers": "qpr", "west bromwich albion": "west brom"}


def gleiches_spiel(v, h, a):
    """Ist das Vorschau-Spiel v die Partie h gegen a?"""
    def team(x, y):
        x, y = (ALIAS.get(norm(n), norm(n)) for n in (x, y))
        return gleich(x, y)
    return team(v["h"], h) and team(v["a"], a)


def spaet(tag):
    """Zeitstempel 23:59 Uhr (Schweiz) an diesem Tag"""
    return int(dt.datetime.combine(tag, dt.time(23, 59), ZH).timestamp())


# ------------------------------------------------------------------ Vorschau
OPENFOOTBALL = {  # Datei -> API-Football-Liga-ID
    "en.1": 39, "en.2": 40, "es.1": 140, "it.1": 135, "fr.1": 61, "nl.1": 88, "pt.1": 94,
}
OPENLIGADB = {"bl1": 78, "ucl": 2}
# Anstosszeiten bei openfootball sind Ortszeit des Landes (Winter).
OF_UTC_OFFSET = {"en.1": 0, "en.2": 0, "pt.1": 0, "es.1": 1, "it.1": 1, "fr.1": 1, "nl.1": 1}


def saison_str(heute):
    j = heute.year if heute.month >= 7 else heute.year - 1
    return "%d-%02d" % (j, (j + 1) % 100), j


def vorschau(heute, tage=7, resultate=None):
    """Kommende Spiele aus freien Quellen. Rueckgabe: Liste von Spiel-Dicts (Format wie spiel_kurz).

    Nennt openfootball keine Uhrzeit, ist auch der Tag nur der ungefaehre Spieltag der Runde. Solche Spiele bekommen
    "zo" (Zeit offen) = Tag laut Quelle, und "t" liegt fruehestens uebermorgen: API-Football nennt den echten Termin
    immer mindestens am Vortag. Verstrichene Runden bleiben noch 14 Tage drin, der Aufrufer nimmt gespielte heraus.

    resultate: optionale Liste; bekommt fertige Spiele von OpenLigaDB (zuverlaessige Resultate mit Datum).
    """
    bis = heute + dt.timedelta(days=tage)
    s_str, s_jahr = saison_str(heute)
    out, fehler = [], []
    for datei, lid in OPENFOOTBALL.items():
        d = _get("https://raw.githubusercontent.com/openfootball/football.json/master/%s/%s.json" % (s_str.replace("-", "-"), datei), pause=0.3)
        if not d:
            fehler.append("Spielplan %s (openfootball) nicht erreichbar." % datei)
            continue
        for m in d.get("matches", []):
            try:
                tag = dt.date.fromisoformat(m["date"])
            except Exception:
                continue
            offen = not m.get("time")
            if not (heute - dt.timedelta(days=14 if offen else 0) <= tag <= bis) or m.get("score"):
                continue
            if offen:
                t = dt.datetime.fromtimestamp(spaet(max(tag, heute + dt.timedelta(days=2))), dt.timezone.utc)
                out.append(dict(_vorschau_spiel("of", lid, t, m["team1"], m["team2"], m.get("round", ""), s_jahr), zo=tag.isoformat()))
                continue
            hh, mm = m["time"].split(":")[:2]
            off = OF_UTC_OFFSET.get(datei, 1)
            t = dt.datetime(tag.year, tag.month, tag.day, int(hh), int(mm), tzinfo=dt.timezone.utc) - dt.timedelta(hours=off)
            out.append(_vorschau_spiel("of", lid, t, m["team1"], m["team2"], m.get("round", ""), s_jahr))
    for kuerzel, lid in OPENLIGADB.items():
        d = _get("https://api.openligadb.de/getmatchdata/%s/%d" % (kuerzel, s_jahr), pause=0.3)
        if d is None:
            fehler.append("Spielplan %s (OpenLigaDB) nicht erreichbar." % kuerzel)
            continue
        for m in d:
            if m.get("matchIsFinished"):
                if resultate is not None:
                    end = [r for r in (m.get("matchResults") or []) if r.get("resultTypeID") == 2]
                    try:
                        t = dt.datetime.fromisoformat(m["matchDateTimeUTC"].replace("Z", "+00:00"))
                    except Exception:
                        end = []
                    if end:
                        v = _vorschau_spiel("ol", lid, t, m["team1"]["teamName"], m["team2"]["teamName"], "", s_jahr)
                        v.update(s="FT", gh=end[0]["pointsTeam1"], ga=end[0]["pointsTeam2"])
                        resultate.append(v)
                continue
            try:
                t = dt.datetime.fromisoformat(m["matchDateTimeUTC"].replace("Z", "+00:00"))
            except Exception:
                continue
            if not (heute <= t.date() <= bis):
                continue
            out.append(_vorschau_spiel("ol", lid, t, m["team1"]["teamName"], m["team2"]["teamName"],
                                       (m.get("group") or {}).get("groupName", ""), s_jahr))
    return out, fehler


def tipp_schluessel(lid, saison, heim, gast):
    return "%d:%d:%s:%s" % (lid, saison, norm(heim).replace(" ", "-"), norm(gast).replace(" ", "-"))


def _vorschau_spiel(quelle, lid, t, heim, gast, runde, saison):
    tk = tipp_schluessel(lid, saison, heim, gast)
    return {"id": quelle + ":" + tk, "tk": tk, "l": lid, "t": int(t.timestamp()), "s": "NS", "m": None,
            "r": runde, "h": heim, "a": gast, "hi": None, "ai": None, "gh": None, "ga": None, "q": quelle}


# ------------------------------------------------------------------ Tabellen (Wikipedia)
# API-Liga-ID -> (Name, Land-Code fuer Flagge, Artikel-Titel ohne Saison, Saisonart)
# Saisonart "eu" = "2026-27 ...", "jahr" = "2026 ...".
TABELLEN = [
    (207, "Super League", "ch", "Swiss Super League", "eu"),
    (208, "Challenge League", "ch", "Swiss Challenge League", "eu"),
    (78, "Bundesliga", "de", "Bundesliga", "eu"),
    (79, "2. Bundesliga", "de", "2. Bundesliga", "eu"),
    (218, "Bundesliga", "at", "Austrian Football Bundesliga", "eu"),
    (39, "Premier League", "gb-eng", "Premier League", "eu"),
    (40, "Championship", "gb-eng", "EFL Championship", "eu"),
    (179, "Premiership", "gb-sct", "Scottish Premiership", "eu"),
    (140, "La Liga", "es", "La Liga", "eu"),
    (135, "Serie A", "it", "Serie A", "eu"),
    (61, "Ligue 1", "fr", "Ligue 1", "eu"),
    (88, "Eredivisie", "nl", "Eredivisie", "eu"),
    (94, "Primeira Liga", "pt", "Primeira Liga", "eu"),
    (144, "Pro League", "be", "Belgian Pro League", "eu"),
    (203, "Süper Lig", "tr", "Süper Lig", "eu"),
    (197, "Super League", "gr", "Super League Greece", "eu"),
    (119, "Superliga", "dk", "Danish Superliga", "eu"),
    (106, "Ekstraklasa", "pl", "Ekstraklasa", "eu"),
    (345, "Chance Liga", "cz", "Czech First League", "eu"),
    (2, "Champions League", "eu", "UEFA Champions League league phase", "eu"),
    (71, "Série A", "br", "Campeonato Brasileiro Série A", "jahr"),
    (253, "MLS", "us", "Major League Soccer season", "jahr"),
    (98, "J1 League", "jp", "J1 League", "eu"),
    (292, "K League 1", "kr", "K League 1", "jahr"),
    (307, "Saudi Pro League", "sa", "Saudi Pro League", "eu"),
    (188, "A-League", "au", "A-League Men", "eu"),
    (233, "Premier League", "eg", "Egyptian Premier League", "eu"),
    (288, "Premiership", "za", "South African Premiership", "eu"),
    (200, "Botola Pro", "ma", "Botola Pro", "eu"),
]


class _TabellenParser(HTMLParser):
    """Sammelt alle <table class="wikitable"> als Listen von Zeilen (Zellen-Text)."""

    def __init__(self):
        super().__init__()
        self.tabellen, self._tab, self._zeile, self._zelle, self._tiefe = [], None, None, None, 0
        self._skip = 0
        self.links, self._zlinks, self._link = [], None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._tiefe += 1
            if self._tab is None and "wikitable" in (a.get("class") or ""):
                self._tab, self._tiefe_start, self._tablinks, self._spans = [], self._tiefe, [], {}
        elif self._tab is not None:
            if tag == "tr":
                self._zeile, self._zlinks, self._zrs = [], [], []
            elif tag in ("td", "th") and self._zeile is not None:
                self._zelle, self._link = [], None
                try:
                    self._rs = max(1, min(50, int(a.get("rowspan") or 1)))
                except ValueError:
                    self._rs = 1
            elif tag == "a" and self._zelle is not None and self._link is None:
                h = a.get("href") or ""
                if h.startswith("/wiki/") and ":" not in h[6:]:
                    ziel = urllib.parse.unquote(h[6:].split("#")[0]).replace("_", " ")
                    if not VERBAND.search(ziel):   # die Flagge vor dem Vereinsnamen verweist auf den Landesverband
                        self._link = ziel
            elif tag in ("sup", "style") or "display:none" in (a.get("style") or "").replace(" ", ""):
                self._skip += 1

    def handle_endtag(self, tag):
        if self._tab is None:
            if tag == "table":
                self._tiefe -= 1
            return
        if tag in ("sup", "style") and self._skip:
            self._skip -= 1
        elif tag in ("td", "th") and self._zelle is not None and self._zeile is not None:
            self._zeile.append(re.sub(r"\s+", " ", "".join(self._zelle)).strip())
            self._zlinks.append(self._link)
            self._zrs.append(self._rs)
            self._zelle = None
        elif tag == "tr" and self._zeile is not None:
            if self._zeile or self._spans:
                # Zellen mit rowspan aus frueheren Zeilen an ihrer Spalte einsetzen
                zeile, links, eigene, sp = [], [], list(zip(self._zeile, self._zlinks, self._zrs)), 0
                while eigene or any(c >= len(zeile) and r > 0 for c, (r, _, _) in self._spans.items()):
                    c = len(zeile)
                    if c in self._spans and self._spans[c][0] > 0:
                        r, txt, lk = self._spans[c]
                        self._spans[c] = (r - 1, txt, lk)
                        zeile.append(txt)
                        links.append(lk)
                    elif eigene:
                        txt, lk, rs = eigene.pop(0)
                        if rs > 1:
                            self._spans[c] = (rs - 1, txt, lk)
                        zeile.append(txt)
                        links.append(lk)
                    else:
                        zeile.append("")
                        links.append(None)
                    sp += 1
                    if sp > 200:
                        break
                if zeile:
                    self._tab.append(zeile)
                    self._tablinks.append(links)
            self._zeile = None
        elif tag == "table":
            if self._tiefe == self._tiefe_start:
                self.tabellen.append(self._tab)
                self.links.append(self._tablinks)
                self._tab = None
            self._tiefe -= 1

    def handle_data(self, data):
        if self._zelle is not None and not self._skip:
            self._zelle.append(data)


def _zahl(x):
    x = (x or "").replace("−", "-").replace("–", "-").replace("+", "").strip()
    m = re.match(r"-?\d+", x)
    return int(m.group()) if m else None


def _tabellen_aus_html(text, min_zeilen=4):
    p = _TabellenParser()
    p.feed(text)
    gefunden = []
    for tab, links in zip(p.tabellen, p.links):
        if not tab:
            continue
        kopf = [c.lower() for c in tab[0]]
        def idx(*namen, anfang=False):
            for n in namen:
                for i, c in enumerate(kopf):
                    if c == n or (anfang and c.startswith(n)):
                        return i
            return None
        i_pos, i_team = idx("pos", "#", "rank"), idx("team", "club", anfang=True)
        i_sp, i_s, i_u, i_n = idx("pld", "mp", "p", "gp"), idx("w"), idx("d", "t"), idx("l")
        i_gd, i_pkt, i_gf, i_ga = idx("gd"), idx("pts", "points"), idx("gf"), idx("ga")
        if None in (i_team, i_sp, i_s, i_u, i_n, i_pkt):
            continue
        zeilen = []
        for zi, z in enumerate(tab[1:], 1):
            # Die letzte Spalte (Qualifikation) ist oft zusammengefasst: nur benoetigte Spalten pruefen
            if len(z) <= max(i for i in (i_pos, i_team, i_sp, i_s, i_u, i_n, i_gd, i_pkt) if i is not None):
                continue
            try:
                team = re.sub(r"\s*\([A-Z]\)\s*", " ", z[i_team])
                team = re.sub(r"\[\w+\]", "", team).strip()
                r = {"rang": _zahl(z[i_pos]) if i_pos is not None else len(zeilen) + 1, "team": team,
                     "sp": _zahl(z[i_sp]), "s": _zahl(z[i_s]), "u": _zahl(z[i_u]), "n": _zahl(z[i_n]),
                     "td": _zahl(z[i_gd]) if i_gd is not None else None, "pkt": _zahl(z[i_pkt]),
                     "wiki": links[zi][i_team] if zi < len(links) and i_team < len(links[zi]) else None}
            except IndexError:
                continue
            if r["pkt"] is None or r["sp"] is None or not team:
                continue
            if r["rang"] is None:
                r["rang"] = len(zeilen) + 1
            for feld, i in (("tf", i_gf), ("tg", i_ga)):   # Tore und Gegentore, wo die Tabelle sie zeigt
                if i is not None and i < len(z) and _zahl(z[i]) is not None:
                    r[feld] = _zahl(z[i])
            zeilen.append(r)
        if len(zeilen) >= min_zeilen:
            gefunden.append(zeilen)
    return gefunden


def _torjaeger_aus_html(text, max_zeilen=15):
    """Torjaegerliste (Rank/Player/Club/Goals) aus einem Wikipedia-Saisonartikel."""
    p = _TabellenParser()
    p.feed(text)
    for tab in p.tabellen:
        if len(tab) < 4:
            continue
        kopf = [c.lower() for c in tab[0]]
        i_sp = next((i for i, c in enumerate(kopf) if c.startswith("player")), None)
        i_tore = next((i for i, c in enumerate(kopf) if c.startswith("goal")), None)
        i_club = next((i for i, c in enumerate(kopf) if c.startswith(("club", "team"))), None)
        if None in (i_sp, i_tore, i_club) or kopf[0] not in ("rank", "pos", "#"):
            continue
        zeilen, rang = [], None
        for z in tab[1:]:
            if len(z) == len(kopf) - 1:      # Rang-Zelle gilt fuer mehrere Zeilen (rowspan)
                z = [str(rang or "")] + z
            if len(z) < len(kopf):
                continue
            r, tore = _zahl(z[0]), _zahl(z[i_tore])
            name = re.sub(r"\[\w+\]", "", z[i_sp]).strip()
            if tore is None or not name:
                continue
            rang = r or rang
            zeilen.append({"rang": rang, "name": name, "team": re.sub(r"\[\w+\]", "", z[i_club]).strip(), "tore": tore})
            if len(zeilen) >= max_zeilen:
                break
        if len(zeilen) >= 3:
            return zeilen
    return []


def tabellen(heute, nur=None):
    """Holt Tabellen von Wikipedia. Rueckgabe: (dict lid -> Tabelle, fehlerliste)."""
    s_str, s_jahr = saison_str(heute)
    eu = "%d–%02d" % (s_jahr, (s_jahr + 1) % 100)
    out, fehler = {}, []
    for lid, name, flagge, titel, art in TABELLEN:
        if nur and lid not in nur:
            continue
        kandidaten = ["%s %s" % (eu, titel)] if art == "eu" else ["%d %s" % (heute.year, titel), "%d %s" % (heute.year - 1, titel)]
        if lid == 98:
            kandidaten.append("%d %s" % (heute.year, titel))
        geladen = False
        for k in kandidaten:
            url = ("https://en.wikipedia.org/w/api.php?action=parse&format=json&prop=text|revid&redirects=1"
                   "&disabletoc=1&page=" + urllib.parse.quote(k))
            d = _get(url, pause=1.2)
            if not d or "error" in d:
                continue
            tabs = _tabellen_aus_html(d["parse"]["text"]["*"])
            if not tabs:
                continue
            gruppen = tabs[:2] if lid in (253,) else tabs[:1]
            torj = _torjaeger_aus_html(d["parse"]["text"]["*"])
            if not torj and k.endswith(" league phase"):  # Torjaeger stehen im Hauptartikel
                h = _get("https://en.wikipedia.org/w/api.php?action=parse&format=json&prop=text&redirects=1&page="
                         + urllib.parse.quote(k[:-len(" league phase")]), pause=1.2)
                if h and "error" not in h:
                    torj = _torjaeger_aus_html(h["parse"]["text"]["*"])
            out[str(lid)] = {
                "name": name, "f": flagge, "saison": k.split(" ")[0], "quelle": "Wikipedia",
                "artikel": d["parse"]["title"],
                "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(d["parse"]["title"].replace(" ", "_")),
                "gruppen": [[dict(r, gruppe="", id=None, form="") for r in g] for g in gruppen],
            }
            if torj:
                out[str(lid)]["torjaeger"] = torj
            geladen = True
            break
        if not geladen:
            fehler.append("Tabelle %s (%s) nicht gefunden." % (name, flagge.upper()))
    return out, fehler


# ------------------------------------------------------------------ Nationalteams
# Eigene Nummern (ab 9000), damit sie sich nicht mit den Liga-Nummern von API-Football kreuzen.
# Die Artikel-Titel gelten fuer die laufende Runde und muessen fuer die naechste angepasst werden.
LAENDER_TABELLEN = [
    (9051, "Nations League A", "eu", "%(eu)s UEFA Nations League A", "", False),
    (9052, "Nations League B", "eu", "%(eu)s UEFA Nations League B", "", False),
    (9053, "Nations League C", "eu", "%(eu)s UEFA Nations League C", "", False),
    (9054, "Nations League D", "eu", "%(eu)s UEFA Nations League D", "", False),
    (9070, "EM-Quali 2028", "eu", "UEFA Euro 2028 qualifying", "", False),
    (9061, "Frauen-Nations League A", "eu", "2027 UEFA Women's Nations League", "A", True),
    (9062, "Frauen-Nations League B", "eu", "2027 UEFA Women's Nations League", "B", True),
    (9063, "Frauen-Nations League C", "eu", "2027 UEFA Women's Nations League", "C", True),
    (9080, "Frauen-WM 2027", "", "2027 FIFA Women's World Cup", "", True),
]
_PLATZHALTER = [(r"\bWinners?\b", "Sieger"), (r"\bLosers?\b", "Verlierer"), (r"\bQuarter-finals?\b", "NL-Viertelfinal"),
                (r"\bPlay-offs?\b", "Playoff"), (r"\bPath\b", "Weg"), (r"\bSecond place\b", "Zweiter"),
                (r"\bGroup\b", "Gruppe"), (r"\bMatch\b", "Spiel")]


def _gruppen_abschnitte(text):
    """Teilt den Artikel an den Ueberschriften 'Group_...' auf: Liste von (Kennung, HTML)."""
    marken = [(m.start(), m.group(1)) for m in re.finditer(r'<h[234][^>]*\bid="([^"]+)"', text)]
    out = []
    for i, (pos, kennung) in enumerate(marken):
        if not re.fullmatch(r"Group_[A-Z]?\d*", kennung):
            continue
        ende = marken[i + 1][0] if i + 1 < len(marken) else len(text)
        out.append((kennung[6:], text[pos:ende]))
    return out


# K.-o.-Runde (Viertelfinal bis Final) aus den "footballbox"-Kaesten des Wikipedia-Artikels
KO_RUNDEN = {"Quarter-finals": "Viertelfinals", "Semi-finals": "Halbfinals", "Third_place_play-off": "Spiel um Platz 3",
             "Final": "Final"}
_KO_NAMEN = [(r"\bWinner\b", "Sieger"), (r"\bLoser\b", "Verlierer"), (r"\bquarter-final\b", "Viertelfinal"),
             (r"\bMatch 1\b", "Halbfinal 1"), (r"\bMatch 2\b", "Halbfinal 2"), (r"\bsemi-final\b", "Halbfinal")]
_MONATE = {m: i + 1 for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                          "September", "October", "November", "December"])}


def _klartext(x):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x))).strip()


def _ko_runden(text):
    marken = [(m.start(), m.group(1)) for m in re.finditer(r'<h[234][^>]*\bid="([^"]+)"', text)]
    runden = []
    for i, (pos, kennung) in enumerate(marken):
        if kennung not in KO_RUNDEN:
            continue
        # Unterabschnitte (Seeding, Summary, Matches) gehoeren noch zur Runde
        ende = next((p for p, k in marken[i + 1:] if k in KO_RUNDEN or not re.match(r"(Seeding|Summary|Matches|Bracket)", k)), len(text))
        spiele = []
        for kasten in text[pos:ende].split('class="footballbox"')[1:]:
            feld = {}
            for c in ("fdate", "ftime", "fhome", "fscore", "faway", "fright"):
                m = re.search(r'class="%s"[^>]*>(.*?)</(?:div|th|td)>' % c, kasten, re.S)
                feld[c] = _klartext(m.group(1)) if m else ""
            iso = re.search(r"\(\s*(\d{4}-\d{2}(?:-\d{2})?)\s*\)", feld["fdate"])
            tage = re.match(r"(\d{1,2})(?:[–-](\d{1,2}))?\s+([A-Z][a-z]+)\s+(\d{4})", feld["fdate"])
            erg = re.match(r"(\d+)\s*[–−-]\s*(\d+)", feld["fscore"])
            namen = []
            for t in (feld["fhome"], feld["faway"]):
                t = re.sub(r"\s*\[\w+\]", "", t).strip()
                offen = bool(re.match(r"(Winner|Loser)", t))
                for a, b in _KO_NAMEN:
                    t = re.sub(a, b, t, flags=re.I)
                namen.append((t, offen))
            spiele.append({
                "datum": iso.group(1) if iso else "",
                "tage": "%s.%s" % (tage.group(1), ("–%s." % tage.group(2)) if tage.group(2) else "") if tage else "",
                "monat": _MONATE.get(tage.group(3)) if tage else None,
                "zeit": (re.match(r"\d{1,2}:\d{2}", feld["ftime"]) or [""])[0],
                "h": namen[0][0], "a": namen[1][0], "h_offen": namen[0][1] or None, "a_offen": namen[1][1] or None,
                "gh": int(erg.group(1)) if erg else None, "ga": int(erg.group(2)) if erg else None,
                "zusatz": _klartext(re.sub(r"^\d+\s*[–−-]\s*\d+", "", feld["fscore"])) if erg else "",
                "ort": feld["fright"].replace(" , ", ", "),
            })
        if spiele:
            runden.append({"runde": KO_RUNDEN[kennung], "spiele": spiele})
    return runden


def laender_tabellen(heute):
    """Tabellen der Nationalteams (Nations League, EM-Quali, Frauen-WM) von Wikipedia."""
    s_str, s_jahr = saison_str(heute)
    eu = "%d–%02d" % (s_jahr, (s_jahr + 1) % 100)
    out, fehler, cache = {}, [], {}
    for lid, name, flagge, titel, buchstabe, frauen in LAENDER_TABELLEN:
        titel = titel % {"eu": eu}
        if titel not in cache:
            d = _get("https://en.wikipedia.org/w/api.php?action=parse&format=json&prop=text&redirects=1&disabletoc=1&page="
                     + urllib.parse.quote(titel), pause=1.2)
            cache[titel] = d if d and "error" not in d else None
        d = cache[titel]
        if not d:
            fehler.append("Tabelle %s nicht gefunden." % name)
            continue
        text = d["parse"]["text"]["*"]
        gruppen, gnamen = [], []
        for kennung, abschnitt in _gruppen_abschnitte(text):
            if buchstabe and not kennung.startswith(buchstabe):
                continue
            tabs = _tabellen_aus_html(abschnitt, min_zeilen=3)
            if not tabs:
                continue
            zeilen = []
            for z in tabs[0]:
                team = re.sub(r"\s*\((?:[A-Z]{1,2}(?:,\s*)?)+\)", "", z["team"]).strip()
                platzhalter = bool(re.match(r"(Winner|Loser|Second|Best|Play-off|Path|Match|TBD)", team, re.I)) or " or " in team
                team = team.replace(" or ", " oder ")
                if platzhalter:
                    for a, b in _PLATZHALTER:
                        team = re.sub(a, b, team, flags=re.I)
                elif frauen:
                    team += " W"     # wie bei API-Football: Frauen-Nationalteam
                zeilen.append(dict(z, team=team, gruppe=kennung, id=None, form="", platzhalter=platzhalter or None))
            gruppen.append(zeilen)
            gnamen.append("Gruppe " + kennung)
        if not gruppen:
            fehler.append("Tabelle %s: keine Gruppen gefunden." % name)
            continue
        out[str(lid)] = {
            "name": name, "f": flagge, "national": True, "frauen": frauen or None,
            "saison": titel.split(" ")[0] if titel[0].isdigit() else "%d–%02d" % (int(re.sub(r"\D", "", titel)[:4]) - 1, int(re.sub(r"\D", "", titel)[:4]) % 100),
            "quelle": "Wikipedia", "artikel": d["parse"]["title"],
            "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(d["parse"]["title"].replace(" ", "_")),
            "gruppen": gruppen, "gnamen": gnamen,
        }
        if lid == 9051:     # Liga A: Viertelfinals bis Final
            ko = _ko_runden(text)
            if ko:
                out[str(lid)]["ko"] = ko
    return out, fehler


# ------------------------------------------------------------------ Wappen
FUSSBALL_TYPEN = {"Q476028", "Q6979593", "Q15944511", "Q1478437", "Q847017", "Q2367225"}


def _ist_frei(meta):
    lic = ((meta.get("LicenseShortName") or {}).get("value") or "").lower()
    code = ((meta.get("License") or {}).get("value") or "").lower()
    return "public domain" in lic or lic.startswith("pd") or code.startswith("pd") or "cc0" in lic or "cc0" in code


def wappen_suchen(name, land=""):
    """Sucht ein gemeinfreies Wappen. Rueckgabe dict oder None (gesucht, nichts gefunden)."""
    q = _get("https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=en&type=item&limit=6&search="
             + urllib.parse.quote(name), pause=2.5)
    if q is None:
        raise RuntimeError("wikidata nicht erreichbar")
    for kand in q.get("search", []):
        label = kand.get("label") or ""
        if not gleich(label, name) and not any(gleich(x, name) for x in (kand.get("aliases") or [])):
            continue
        ent = _get("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims&ids=" + kand["id"], pause=2.5)
        if not ent:
            continue
        claims = ent["entities"][kand["id"]].get("claims", {})
        typen = {c["mainsnak"].get("datavalue", {}).get("value", {}).get("id") for c in claims.get("P31", [])}
        if not typen & FUSSBALL_TYPEN:
            continue
        logos = claims.get("P154", [])
        if not logos:
            return None
        datei = logos[0]["mainsnak"]["datavalue"]["value"]
        info = _get("https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo&iiprop=url|extmetadata"
                    "&iiurlwidth=96&titles=" + urllib.parse.quote("File:" + datei), pause=2.5)
        if not info:
            return None
        seite = list(info["query"]["pages"].values())[0]
        ii = (seite.get("imageinfo") or [{}])[0]
        if not _ist_frei(ii.get("extmetadata") or {}):
            return None
        return {"q": kand["id"], "datei": datei, "thumb": ii.get("thumburl") or ii.get("url")}
    return None


def _stapel(liste, n=50):
    for i in range(0, len(liste), n):
        yield liste[i:i + n]


def wappen_aktualisieren(teams, repo, max_neu=400):
    """teams: Liste von (schluessel, name, wikipedia_titel_oder_None).

    Sucht gemeinfreie Logos (Wikidata P154 -> Commons) in Stapeln zu 50 und speichert
    Vorschaubilder unter repo/wappen/. Index: repo/wappen/index.json
    schluessel -> {"f": Pfad, ...} oder {"x": Datum} (gesucht, nichts Freies gefunden).
    repo/wappen/auswahl.json: von Hand angesehene Commons-Dateien fuer Vereine, bei denen Wikidata kein
    (brauchbares) Logo nennt. Auch dort wird die Lizenz geprueft, bevor das Bild uebernommen wird.
    """
    ordner = os.path.join(repo, "wappen")
    os.makedirs(ordner, exist_ok=True)
    pfad = os.path.join(ordner, "index.json")
    idx = {}
    if os.path.exists(pfad):
        with open(pfad) as f:
            idx = json.load(f)
    auswahl = {}
    if os.path.exists(os.path.join(ordner, "auswahl.json")):
        with open(os.path.join(ordner, "auswahl.json"), encoding="utf-8") as f:
            auswahl = json.load(f)
    heute = dt.date.today()
    offen = []
    for schluessel, name, titel in teams:
        e = idx.get(schluessel)
        if schluessel in auswahl and (e or {}).get("c") != auswahl[schluessel] and (e or {}).get("n") != auswahl[schluessel]:
            pass                                      # neue Wahl von Hand
        elif e and ("f" in e or (heute - dt.date.fromisoformat(e["x"])).days < 30):
            continue
        if titel and schluessel not in [o[0] for o in offen]:
            offen.append((schluessel, name, titel))
    offen = offen[:max_neu]
    if not offen:
        return idx
    print("  Wappen: pruefe %d Vereine" % len(offen))
    # 1) Wikipedia-Titel -> Wikidata-ID
    q_von = {}
    for st in _stapel(offen):
        d = _get("https://en.wikipedia.org/w/api.php?action=query&format=json&prop=pageprops&ppprop=wikibase_item&redirects=1&titles="
                 + urllib.parse.quote("|".join(t for _, _, t in st)), pause=1.0)
        if not d:
            raise RuntimeError("wikipedia")
        umweg = {}
        for x in d["query"].get("normalized", []) + d["query"].get("redirects", []):
            umweg[x["from"]] = x["to"]
        seiten = {p_["title"]: (p_.get("pageprops") or {}).get("wikibase_item") for p_ in d["query"]["pages"].values()}
        for _, _, t in st:
            z = t
            for _ in range(3):
                z = umweg.get(z, z)
            q_von[t] = seiten.get(z)
    # 2) Wikidata-ID -> Logo-Datei
    qs = sorted({q for q in q_von.values() if q})
    datei_von = {}
    for st in _stapel(qs):
        d = _get("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims&ids=" + "|".join(st), pause=1.0)
        if not d:
            raise RuntimeError("wikidata")
        for q, ent in d.get("entities", {}).items():
            logos = (ent.get("claims") or {}).get("P154") or []
            if logos:
                try:
                    datei_von[q] = logos[0]["mainsnak"]["datavalue"]["value"]
                except KeyError:
                    pass
    # 3) Commons: Lizenz pruefen + Vorschaubild
    info = {}
    dateien = sorted(set(datei_von.values()) | {auswahl[k] for k, _, _ in offen if k in auswahl})
    for st in _stapel(dateien):
        d = _get("https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo&iiprop=url|extmetadata"
                 "&iiurlwidth=96&titles=" + urllib.parse.quote("|".join("File:" + x for x in st)), pause=1.0)
        if not d:
            raise RuntimeError("commons")
        norm_ = {x["to"]: x["from"] for x in d["query"].get("normalized", [])}
        for p_ in d["query"]["pages"].values():
            ii = (p_.get("imageinfo") or [{}])[0]
            name = norm_.get(p_["title"], p_["title"])[5:]
            info[name] = (ii.get("thumburl") or ii.get("url"), _ist_frei(ii.get("extmetadata") or {}))
    # 4) Herunterladen
    gefunden = 0
    for schluessel, name, titel in offen:
        q = q_von.get(titel)
        datei = auswahl.get(schluessel) or datei_von.get(q)
        url, frei = info.get(datei, (None, False)) if datei else (None, False)
        if not (url and frei):
            idx[schluessel] = dict({"x": heute.isoformat()}, **({"n": datei} if schluessel in auswahl else {}))
            continue
        bild = _get(url, pause=0.3, als_json=False)
        if not bild or len(bild) > 200000:
            idx[schluessel] = dict({"x": heute.isoformat()}, **({"n": datei} if schluessel in auswahl else {}))
            continue
        ziel = hashlib.sha1(schluessel.encode()).hexdigest()[:12] + ".png"
        with open(os.path.join(ordner, ziel), "wb") as f:
            f.write(bild)
        idx[schluessel] = {"f": "wappen/" + ziel, "q": q, "c": datei}
        gefunden += 1
    print("  Wappen: %d gemeinfreie gefunden" % gefunden)
    with open(pfad + ".tmp", "w") as f:
        json.dump(idx, f, ensure_ascii=False, indent=0, sort_keys=True)
    os.replace(pfad + ".tmp", pfad)
    return idx


# ------------------------------------------------------------------ Vereinsfarben
# Fuer Vereine ohne freies Wappen zeichnet die Seite ein eigenes Schild in den
# Vereinsfarben. Farben: Trikotfarben aus der Wikipedia-Infobox, dazu Wikidata
# "offizielle Farbe" (P6364) -> Farbwert (P465). Farben sind keine geschuetzten Werke.
# Grelle Grundfarben werden etwas weicher gemacht.
WEICHER = {"FF0000": "D7263D", "0000FF": "1F4FD1", "FFFF00": "FFD23F", "00FF00": "2DB34A",
           "008000": "1E8C45", "000000": "15161C", "800080": "6A2C91", "FFA500": "F28C1E"}


# Von Hand nachgetragen, wo Wikipedia und Wikidata keine Farbwerte nennen: Schluessel -> [Farben ..., Muster]
HAND_FARBEN = {
    "celta vigo": ["6CACE4", "FFFFFF", "haelfte"],            # Celeste laut Markenhandbuch des Vereins (Pantone 284 C)
    "fortuna sittard": ["FFD23F", "1E8C45"],
    "st mirren": ["15161C", "FFFFFF", "streifen"],
    "dallas": ["D7263D", "1F3F8F", "ringel"],
    "kashiwa reysol": ["FFD23F", "15161C"],
    "kaizer chiefs": ["FFB81C", "15161C"],
    "ir tanger": ["1F4FD1", "FFFFFF"],
}


def farben_aktualisieren(teams, repo):
    """teams: Liste von (schluessel, name, wikipedia_titel_oder_None).
    Speichert repo/wappen/farben.json: schluessel -> {"c": ["RRGGBB", ...]} oder {"x": Datum}."""
    pfad = os.path.join(repo, "wappen", "farben.json")
    idx = {}
    if os.path.exists(pfad):
        with open(pfad) as f:
            idx = json.load(f)
    for k, v in HAND_FARBEN.items():
        idx[k] = {"c": [x for x in v if re.fullmatch(r"[0-9A-F]{6}", x)]}
        if not re.fullmatch(r"[0-9A-F]{6}", v[-1]):
            idx[k]["m"] = v[-1]
    heute = dt.date.today()
    offen = []
    for schluessel, name, titel in teams:
        e = idx.get(schluessel)
        if e and ("c" in e or (heute - dt.date.fromisoformat(e["x"])).days < 30):
            continue
        if titel and schluessel not in [o[0] for o in offen]:
            offen.append((schluessel, name, titel))
    if not offen:
        return idx
    print("  Farben: pruefe %d Vereine" % len(offen))
    q_von = {}
    for st in _stapel(offen):
        d = _get("https://en.wikipedia.org/w/api.php?action=query&format=json&prop=pageprops&ppprop=wikibase_item&redirects=1&titles="
                 + urllib.parse.quote("|".join(t for _, _, t in st)), pause=1.0)
        if not d:
            raise RuntimeError("wikipedia")
        umweg = {}
        for x in d["query"].get("normalized", []) + d["query"].get("redirects", []):
            umweg[x["from"]] = x["to"]
        seiten = {p_["title"]: (p_.get("pageprops") or {}).get("wikibase_item") for p_ in d["query"]["pages"].values()}
        for _, _, t in st:
            z = t
            for _ in range(3):
                z = umweg.get(z, z)
            q_von[t] = seiten.get(z)
    farb_ids = {}
    for st in _stapel(sorted({q for q in q_von.values() if q})):
        d = _get("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims&ids=" + "|".join(st), pause=1.0)
        if not d:
            raise RuntimeError("wikidata")
        for q, ent in d.get("entities", {}).items():
            liste = []
            for c in (ent.get("claims") or {}).get("P6364") or []:
                try:
                    liste.append(c["mainsnak"]["datavalue"]["value"]["id"])
                except KeyError:
                    pass
            farb_ids[q] = liste
    hex_von = {}
    for st in _stapel(sorted({i for v in farb_ids.values() for i in v})):
        d = _get("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims&ids=" + "|".join(st), pause=1.0)
        if not d:
            raise RuntimeError("wikidata")
        for i, ent in d.get("entities", {}).items():
            for c in (ent.get("claims") or {}).get("P465") or []:
                try:
                    h = c["mainsnak"]["datavalue"]["value"].strip().lstrip("#").upper()
                except (KeyError, AttributeError):
                    continue
                if re.fullmatch(r"[0-9A-F]{6}", h):
                    hex_von[i] = WEICHER.get(h, h)
                    break
    # Trikotfarben aus der Infobox des Wikipedia-Artikels (body1, shorts1, socks1, leftarm1)
    trikot = {}
    for st in _stapel(offen):
        d = _get("https://en.wikipedia.org/w/api.php?action=query&format=json&formatversion=2&prop=revisions&rvprop=content"
                 "&rvslots=main&redirects=1&titles=" + urllib.parse.quote("|".join(t for _, _, t in st)), pause=1.0)
        if not d:
            raise RuntimeError("wikipedia")
        umweg = {}
        for x in d["query"].get("normalized", []) + d["query"].get("redirects", []):
            umweg[x["from"]] = x["to"]
        texte = {}
        for p_ in d["query"].get("pages", []):
            texte[p_["title"]] = ((p_.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content") or "")
        for _, _, t in st:
            z = t
            for _ in range(3):
                z = umweg.get(z, z)
            txt = texte.get(z, "")
            feld = lambda n: (re.search(r"\|\s*" + n + r"\s*=\s*#?([0-9A-Fa-f]{6})\b", txt) or [None, None])[1]
            muster = (re.search(r"\|\s*pattern_b1\s*=\s*([^\n|}]*)", txt) or [None, ""])[1].lower()
            m = ("streifen" if "stripe" in muster else "ringel" if "hoop" in muster else
                 "haelfte" if "half" in muster or "halves" in muster else "schaerpe" if "sash" in muster else "")
            trikot[t] = ([feld(n) for n in ("body1", "shorts1", "socks1", "leftarm1")], m)

    def nah(a, b):
        return sum(abs(int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) for i in (0, 2, 4)) < 90

    gefunden = 0
    for schluessel, name, titel in offen:
        kit, m = trikot.get(titel, ([None] * 4, ""))
        wd = [hex_von.get(i) for i in farb_ids.get(q_von.get(titel), [])]
        liste = []
        for h in [kit[0]] + wd + kit[1:]:
            if not h:
                continue
            h = h.upper()
            h = WEICHER.get(h, h)
            if not any(nah(h, x) for x in liste):
                liste.append(h)
        if liste:
            idx[schluessel] = {"c": liste[:3]}
            if m:
                idx[schluessel]["m"] = m
            gefunden += 1
        else:
            idx[schluessel] = {"x": heute.isoformat()}
    print("  Farben: %d Vereine mit Farben" % gefunden)
    with open(pfad + ".tmp", "w") as f:
        json.dump(idx, f, ensure_ascii=False, indent=0, sort_keys=True)
    os.replace(pfad + ".tmp", pfad)
    return idx
