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
ZH = dt.timezone(dt.timedelta(hours=1))  # nur fuer Datumsgrenzen grob genug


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


def vorschau(heute, tage=7):
    """Kommende Spiele aus freien Quellen. Rueckgabe: Liste von Spiel-Dicts (Format wie spiel_kurz)."""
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
            if not (heute <= tag <= bis) or m.get("score"):
                continue
            hh, mm = (m.get("time") or "15:00").split(":")[:2]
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
                self._tab, self._tiefe_start, self._tablinks = [], self._tiefe, []
        elif self._tab is not None:
            if tag == "tr":
                self._zeile, self._zlinks = [], []
            elif tag in ("td", "th") and self._zeile is not None:
                self._zelle, self._link = [], None
            elif tag == "a" and self._zelle is not None and self._link is None:
                h = a.get("href") or ""
                if h.startswith("/wiki/") and ":" not in h[6:]:
                    self._link = urllib.parse.unquote(h[6:].split("#")[0]).replace("_", " ")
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
            self._zelle = None
        elif tag == "tr" and self._zeile is not None:
            if self._zeile:
                self._tab.append(self._zeile)
                self._tablinks.append(self._zlinks)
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


def _tabellen_aus_html(text):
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
        i_gd, i_pkt = idx("gd"), idx("pts", "points")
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
            zeilen.append(r)
        if len(zeilen) >= 4:
            gefunden.append(zeilen)
    return gefunden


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
            out[str(lid)] = {
                "name": name, "f": flagge, "saison": k.split(" ")[0], "quelle": "Wikipedia",
                "artikel": d["parse"]["title"],
                "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(d["parse"]["title"].replace(" ", "_")),
                "gruppen": [[dict(r, gruppe="", id=None, form="") for r in g] for g in gruppen],
            }
            geladen = True
            break
        if not geladen:
            fehler.append("Tabelle %s (%s) nicht gefunden." % (name, flagge.upper()))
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
    """
    ordner = os.path.join(repo, "wappen")
    os.makedirs(ordner, exist_ok=True)
    pfad = os.path.join(ordner, "index.json")
    idx = {}
    if os.path.exists(pfad):
        with open(pfad) as f:
            idx = json.load(f)
    heute = dt.date.today()
    offen = []
    for schluessel, name, titel in teams:
        e = idx.get(schluessel)
        if e and ("f" in e or (heute - dt.date.fromisoformat(e["x"])).days < 30):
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
    dateien = sorted(set(datei_von.values()))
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
        datei = datei_von.get(q)
        url, frei = info.get(datei, (None, False)) if datei else (None, False)
        if not (url and frei):
            idx[schluessel] = {"x": heute.isoformat()}
            continue
        bild = _get(url, pause=0.3, als_json=False)
        if not bild or len(bild) > 200000:
            idx[schluessel] = {"x": heute.isoformat()}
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
