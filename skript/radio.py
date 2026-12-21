#!/usr/bin/env python3
"""Morgen-Radio und Stadionsprecher-Ansagen (laeuft im Nachtlauf auf dem M5, mit der TTS-Python-Umgebung).

Die Texte entstehen nur aus Satzbausteinen und echten Daten aus daten.json (nichts wird erfunden).
Die Audiodateien liegen NICHT im Git, sondern auf dem M5 (AUDIO) und werden vom Tippspiel-Server ausgeliefert.

Aufruf:
  python -I skript/radio.py            # Radio fuer heute (falls noch nicht da) und neue Tor-Ansagen
  python -I skript/radio.py --nur-text # nur Texte zeigen, ohne Sprachmodell
"""
import datetime as dt
import json
import os
import re
import sys
import time

HIER = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HIER)
DATEN = os.environ.get("FF_DATEN", os.path.join(REPO, "daten.json"))
AUDIO = os.environ.get("FF_AUDIO", os.path.expanduser("~/.local/share/flurin-tippspiel/audio"))
FERTIG = {"FT", "AET", "PEN"}
MAX_TORE = int(os.environ.get("FF_MAX_TORANSAGEN", "40"))
BEHALTEN_TAGE = 4
try:
    from zoneinfo import ZoneInfo
    ZH = ZoneInfo("Europe/Zurich")
except Exception:  # pragma: no cover
    ZH = dt.timezone(dt.timedelta(hours=1))

# Reihenfolge im Radio: Schweiz zuerst, dann Europacup, dann die grossen Ligen
REIHE = [207, 208, 2, 3, 848, 78, 39, 140, 135, 61, 88, 94, 79, 218, 210]
WOCHENTAG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MONAT = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]

# ---------------------------------------------------------------- Zahlen in Worten
_EINS = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf", "zwölf",
         "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"]
_ZEHN = ["", "", "zwanzig", "dreissig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]


def zahl(n):
    n = int(n)
    if n < 0:
        return "minus " + zahl(-n)
    if n < 20:
        return _EINS[n]
    if n < 100:
        e, z = n % 10, n // 10
        return (("ein" if e == 1 else _EINS[e]) + "und" if e else "") + _ZEHN[z]
    if n < 1000:
        h, r = divmod(n, 100)
        return ("ein" if h == 1 else _EINS[h]) + "hundert" + (zahl(r) if r else "")
    return str(n)


def ordnung(n):
    """1 -> erste, 3 -> dritte, 20 -> zwanzigste (Stamm ohne Endung -n/-r)."""
    n = int(n)
    besonders = {1: "erste", 3: "dritte", 7: "siebte", 8: "achte"}
    if n in besonders:
        return besonders[n]
    w = zahl(n)
    return w + ("ste" if n >= 20 else "te")


def stand(a, b):
    return "%s zu %s" % (zahl(a), zahl(b))


def name(n):
    """Teamnamen aussprechbar machen."""
    n = re.sub(r"^1\.\s*", "Erster ", n or "")
    return n.replace("&", "und").replace(" FC", " F C").replace("FC ", "F C ").strip()


# ---------------------------------------------------------------- Daten
def zh(t):
    return dt.datetime.fromtimestamp(t, ZH)


def laden():
    with open(DATEN) as f:
        return json.load(f)


def liganame(d, lid):
    t = d.get("tabellen", {}).get(str(lid)) or {}
    return t.get("name") or (d.get("ligen", {}).get(str(lid)) or {}).get("n", "")


def reihenfolge(d):
    top = [int(x) for x in d.get("top", [])]
    return [l for l in REIHE if l in top] + [l for l in top if l not in REIHE]


def spiele_am(d, tag, nur_fertig=True):
    aus = {}
    for s in d.get("spiele", []):
        if zh(s["t"]).date() != tag or (nur_fertig and s.get("s") not in FERTIG) or s.get("gh") is None and nur_fertig:
            continue
        aus.setdefault(int(s["l"]), []).append(s)
    return aus


# ---------------------------------------------------------------- Radio-Text
def satz_resultat(s):
    h, a, gh, ga = name(s["h"]), name(s["a"]), s["gh"], s["ga"]
    if gh == ga:
        return "%s und %s trennen sich %s." % (h, a, stand(gh, ga))
    if gh > ga:
        return "%s gewinnt %s gegen %s." % (h, stand(gh, ga), a)
    return "%s gewinnt %s bei %s." % (a, stand(ga, gh), h)


def satz_tore(d, s):
    tore = [t for t in d.get("tore", {}).get(str(s["id"]), []) if t.get("wer") and t.get("art") != "Eigentor"]
    if not tore:
        return ""
    namen = list(dict.fromkeys(t["wer"] for t in tore))
    if len(namen) == 1:
        anz = sum(1 for t in tore if t["wer"] == namen[0])
        return "Das Tor schoss %s." % namen[0] if anz == 1 else "%s traf %s Mal." % (namen[0], zahl(anz))
    if len(namen) > 4:
        namen = namen[:4]
        return "Unter anderem trafen %s und %s." % (", ".join(namen[:-1]), namen[-1])
    return "Die Tore schossen %s und %s." % (", ".join(namen[:-1]), namen[-1])


def radio_text(d, heute):
    gestern = heute - dt.timedelta(days=1)
    teile = ["Guten Morgen! Heute ist %s, der %s %s. Hier ist das Morgen-Radio von Flurin Fussball." % (
        WOCHENTAG[heute.weekday()], ordnung(heute.day), MONAT[heute.month - 1])]
    vorbei = spiele_am(d, gestern)
    reihe = reihenfolge(d)
    ligen_gestern = [l for l in reihe if l in vorbei]
    if not ligen_gestern:
        teile.append("Gestern war in den grossen Ligen spielfrei.")
    platz = 9  # hoechstens so viele Resultate insgesamt, damit das Radio kurz bleibt
    ueberleitung = ["Wir starten mit der %s.", "Weiter geht es mit der %s.", "Jetzt zur %s.", "Und in der %s."]
    for nr, l in enumerate(ligen_gestern):
        if platz <= 0:
            break
        sp = sorted(vorbei[l], key=lambda s: -(s["gh"] + s["ga"]))
        schweiz = l in (207, 208)
        auswahl = sp[:max(1, min(len(sp), 5 if schweiz else 3, platz))]
        platz -= len(auswahl)
        satz = [ueberleitung[min(nr, len(ueberleitung) - 1)] % liganame(d, l)]
        for s in auswahl:
            satz.append(satz_resultat(s))
            if schweiz or len(auswahl) <= 2:
                t = satz_tore(d, s)
                if t:
                    satz.append(t)
        if len(sp) > len(auswahl):
            rest = len(sp) - len(auswahl)
            satz.append("Dazu kommt ein weiteres Spiel." if rest == 1 else "Dazu kommen %s weitere Spiele." % zahl(rest))
        teile.append(" ".join(satz))
    # Tabellenfuehrer der Ligen von gestern
    fuehrer = []
    for l in ligen_gestern[:4]:
        tab = (d.get("tabellen", {}).get(str(l)) or {}).get("gruppen") or []
        if tab and tab[0] and len(tab[0]) >= 6 and l not in (2, 3, 848):
            r = tab[0][0]
            fuehrer.append("in der %s %s mit %s Punkten" % (liganame(d, l), name(r["team"]), zahl(r["pkt"])))
    if fuehrer:
        teile.append("Ein Blick auf die Tabellen: An der Spitze steht " + "; ".join(fuehrer) + ".")
    # Heutige Spiele
    heute_sp = spiele_am(d, heute, nur_fertig=False)
    liste = sorted((s for l in reihe for s in heute_sp.get(l, [])), key=lambda s: (s["t"], reihe.index(int(s["l"]))))
    if liste:
        sätze = []
        for s in liste[:5]:
            z = zh(s["t"])
            uhr = "um %s Uhr" % zahl(z.hour) + (" %s" % zahl(z.minute) if z.minute else "")
            sätze.append("%s gegen %s %s" % (name(s["h"]), name(s["a"]), uhr))
        teile.append("Heute spielen: " + ", ".join(sätze[:-1]) + (" und " if len(sätze) > 1 else "") + sätze[-1] + "."
                     if len(sätze) > 1 else "Heute spielt " + sätze[0] + ".")
        if len(liste) > 5:
            teile.append("Dazu kommen %s weitere Spiele." % zahl(len(liste) - 5) if len(liste) > 6 else "Dazu kommt ein weiteres Spiel.")
    else:
        teile.append("Heute ist in den grossen Ligen spielfrei.")
    teile.append("Das Quiz des Tages wartet schon in der Arena. Viel Spass, und bis morgen!")
    return " ".join(teile)


# ---------------------------------------------------------------- Stadionsprecher
def tor_ansagen(d, heute):
    """Liste (datei, text, fixture_id, index) fuer Tore fertiger Top-Spiele von gestern und heute."""
    reihe = reihenfolge(d)
    rang = {l: i for i, l in enumerate(reihe)}
    aus = []
    for tag in (heute - dt.timedelta(days=1), heute):
        for l, sp in spiele_am(d, tag).items():
            if l not in rang:
                continue
            for s in sp:
                gh = ga = 0
                for i, t in enumerate(d.get("tore", {}).get(str(s["id"]), [])):
                    if t.get("seite") == "h":
                        gh += 1
                    else:
                        ga += 1
                    if not t.get("wer") or t.get("art") == "Eigentor":
                        continue
                    team = name(s["h"] if t["seite"] == "h" else s["a"])
                    text = "Toooor! Tor für %s! Torschütze: %s!" % (team, t["wer"])
                    if t.get("art") == "Penalty":
                        text += " Verwandelt per Penalty!"
                    text += " Neuer Spielstand: %s %s, %s %s!" % (name(s["h"]), zahl(gh), name(s["a"]), zahl(ga))
                    aus.append((rang[l], s["t"], "tor-%s-%d.mp3" % (s["id"], i), text, str(s["id"]), i))
    aus.sort()
    return [(datei, text, fid, i) for _, _, datei, text, fid, i in aus]


# ---------------------------------------------------------------- Ablauf
def index_lesen():
    try:
        with open(os.path.join(AUDIO, "index.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"radio": None, "tore": {}}


def index_schreiben(ix):
    tmp = os.path.join(AUDIO, "index.json.neu")
    with open(tmp, "w") as f:
        json.dump(ix, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(AUDIO, "index.json"))


def zeitung_lesen():
    try:
        with open(os.path.join(os.path.dirname(HIER), "zeitung.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def aufraeumen(ix):
    grenze = time.time() - BEHALTEN_TAGE * 86400
    behalten = {ix[k]["datei"] for k in ("radio", "woche") if ix.get(k)}
    behalten |= {v["datei"] for tore in ix.get("tore", {}).values() for v in tore.values() if v.get("zeit", 0) >= grenze}
    ix["tore"] = {fid: {i: v for i, v in tore.items() if v["datei"] in behalten} for fid, tore in ix.get("tore", {}).items()}
    ix["tore"] = {k: v for k, v in ix["tore"].items() if v}
    for f in os.listdir(AUDIO):
        if f.endswith(".mp3") and f not in behalten and os.path.getmtime(os.path.join(AUDIO, f)) < grenze:
            os.remove(os.path.join(AUDIO, f))


def main():
    heute = dt.datetime.now(ZH).date()
    d = laden()
    text = radio_text(d, heute)
    ansagen = tor_ansagen(d, heute)
    if "--nur-text" in sys.argv:
        print(text, "\n\n%d Zeichen" % len(text))
        for a in ansagen[:8]:
            print("-", a[0], a[1])
        print("%d Tor-Ansagen" % len(ansagen))
        return
    os.makedirs(AUDIO, exist_ok=True)
    ix = index_lesen()
    neu_radio = not ix.get("radio") or ix["radio"].get("datum") != heute.isoformat()
    zeitung = zeitung_lesen()
    neu_woche = bool(zeitung.get("sprechtext")) and (ix.get("woche") or {}).get("datum") != zeitung.get("datum")
    offen = [a for a in ansagen if a[3] not in {int(i) for i in ix.get("tore", {}).get(a[2], {})}][:MAX_TORE]
    if not neu_radio and not neu_woche and not offen:
        print("Radio: nichts Neues.")
        return
    sys.path.insert(0, HIER)
    from stimme import Sprecher
    t0 = time.time()
    sp = Sprecher()
    if neu_radio:
        datei = "radio-%s.mp3" % heute.isoformat()
        dauer = sp.sprechen("radio", text, os.path.join(AUDIO, datei))
        ix["radio"] = {"datei": datei, "datum": heute.isoformat(), "dauer": round(dauer), "text": text}
        index_schreiben(ix)
        print("Radio: %d s Audio nach %.0f s" % (dauer, time.time() - t0), flush=True)
    if neu_woche:
        datei = "woche-%s.mp3" % zeitung["datum"]
        dauer = sp.sprechen("radio", zeitung["sprechtext"], os.path.join(AUDIO, datei))
        ix["woche"] = {"datei": datei, "datum": zeitung["datum"], "kw": zeitung.get("kw"), "dauer": round(dauer)}
        index_schreiben(ix)
        print("Radio: Wochen-Radio %d s Audio" % dauer, flush=True)
    for datei, satz, fid, i in offen:
        sp.sprechen("stadion", satz, os.path.join(AUDIO, datei), pause=0.2)
        ix.setdefault("tore", {}).setdefault(fid, {})[str(i)] = {"datei": datei, "zeit": int(time.time())}
        index_schreiben(ix)
    aufraeumen(ix)
    index_schreiben(ix)
    print("Radio: %d Tor-Ansagen, fertig nach %.0f s." % (len(offen), time.time() - t0))


if __name__ == "__main__":
    main()
