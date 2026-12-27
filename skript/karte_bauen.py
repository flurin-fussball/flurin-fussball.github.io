#!/usr/bin/env python3
"""Einmalig: baut karte.json (Landumrisse, Staedte) aus Natural Earth (gemeinfrei).
Aufruf: karte_bauen.py <Ordner mit ne_110m/ne_50m_admin_0_countries.geojson, ne_50m_lakes.geojson und orte.geojson>
Format: grob/fein/seen = Liste von Ringen, je [x0, y0, dx, dy, ...] in Hundertstelgrad; orte = [Name, Laenge, Breite, Rang]
"""
import json
import os
import sys

O = sys.argv[1]
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def vereinfachen(p, tol):
    """Douglas-Peucker; p ist geschlossen"""
    if len(p) < 5:
        return p
    halten = {0, len(p) - 1}
    weit = max(range(len(p)), key=lambda i: (p[i][0] - p[0][0]) ** 2 + (p[i][1] - p[0][1]) ** 2)
    halten.add(weit)
    stapel = [(0, weit), (weit, len(p) - 1)]
    while stapel:
        a, b = stapel.pop()
        (x1, y1), (x2, y2) = p[a], p[b]
        dx, dy = x2 - x1, y2 - y1
        n = (dx * dx + dy * dy) ** .5
        best, wo = 0, None
        for i in range(a + 1, b):
            d = abs(dy * (p[i][0] - x1) - dx * (p[i][1] - y1)) / n if n else ((p[i][0] - x1) ** 2 + (p[i][1] - y1) ** 2) ** .5
            if d > best:
                best, wo = d, i
        if wo is not None and best > tol:
            halten.add(wo)
            stapel += [(a, wo), (wo, b)]
    return [p[i] for i in sorted(halten)]


def ringe(datei, tol):
    aus = []
    for f in json.load(open(os.path.join(O, datei), encoding="utf-8"))["features"]:
        g = f["geometry"]
        for poly in [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]:
            for r in poly:
                p = vereinfachen([(round(x * 100), round(y * 100)) for x, y, *_ in r], tol)
                if len(p) < 4:
                    continue
                z, (ax, ay) = [p[0][0], p[0][1]], p[0]
                for x, y in p[1:]:
                    if (x, y) != (ax, ay):
                        z += [x - ax, y - ay]
                        ax, ay = x, y
                aus.append(z)
    return aus


orte = []
for f in json.load(open(os.path.join(O, "orte.geojson"), encoding="utf-8"))["features"]:
    e = f["properties"]
    x, y = f["geometry"]["coordinates"]
    orte.append([e["NAME_DE"] or e["NAME"], round(x, 2), round(y, 2), int(e["SCALERANK"])])
orte.sort(key=lambda x: x[3])
d = {"quelle": "Natural Earth (gemeinfrei)", "grob": ringe("ne_110m_admin_0_countries.geojson", 0), "fein": ringe("ne_50m_admin_0_countries.geojson", 1.2), "seen": ringe("ne_50m_lakes.geojson", 1.2), "orte": orte}
with open(os.path.join(REPO, "karte.json"), "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
print(len(d["grob"]), len(d["fein"]), sum(len(r) for r in d["fein"]) // 2, len(orte))
