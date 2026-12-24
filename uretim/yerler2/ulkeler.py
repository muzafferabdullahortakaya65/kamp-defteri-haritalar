"""KKTC, Azerbaycan, Kazakistan, Kırgızistan, Özbekistan ve Türkmenistan için yerler ve yürüyüş yolları.

Kullanım: python ulkeler.py <ülke> <dosya.osm.pbf> <çıktı klasörü>
Çıktı:
  yerler_<ülke>.json.gz  : su kaynakları, zirveler, geçitler, yerleşimler, göller, koruma alanları
  rotalar_<ülke>.json.gz : işaretli yürüyüş yolları (route=hiking/foot ilişkileri)
  ozet_<ülke>.json       : adetler ve boyutlar (surum2.json bunlardan toplanır)
Veri © OpenStreetMap katkıcıları, ODbL 1.0.
"""
import collections, datetime, gzip, json, math, os, re, sys

import osmium
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.ops import linemerge, unary_union
from shapely.prepared import prep

HERE = os.path.dirname(os.path.abspath(__file__))
KINDS = ["spring", "water", "peak", "saddle", "city", "town", "village", "hamlet", "locality", "lake", "park", "beach"]
KI = {k: i for i, k in enumerate(KINDS)}
# Resmî dil: yer adı önce bu etiketten alınır
LANGS = {"kktc": ["name:tr"], "az": ["name:az"], "kz": ["name:kk"], "kg": ["name:ky"], "uz": ["name:uz-Latn", "name:uz"], "tm": ["name:tk"]}
OTHERS = ["tr", "en", "ru", "az", "kk", "ky", "uz", "tk"]
# Su ve koruma alanı için anlamlı ek bilgiler
EXTRA = {
    "water": {"drinking_water", "potable", "drinking_water:legal", "seasonal", "intermittent", "access", "fee", "description", "operator", "check_date"},
    "park": {"website", "contact:website", "phone", "contact:phone", "opening_hours", "operator", "access", "fee", "wikipedia"},
    "lake": {"intermittent", "seasonal", "access"},
}
EXTRA["spring"] = EXTRA["water"]
MAX_GZ = 1_500_000


def kind_of(t):
    g = t.get
    if g("natural") in ("spring", "hot_spring"):
        return "spring"
    if g("amenity") in ("drinking_water", "water_point") or g("man_made") in ("water_tap", "water_well") or \
       (g("amenity") == "fountain" and g("drinking_water") == "yes"):
        # Kullanılmayan ya da özel kuyular yanıltır
        if g("man_made") == "water_well" and (g("disused") == "yes" or g("abandoned") == "yes" or g("drinking_water") == "no"):
            return None
        return "water"
    if not (g("name") or any(k.startswith("name:") for k in t)):
        return None
    if g("natural") in ("peak", "volcano"):
        return "peak"
    if g("mountain_pass") == "yes" or g("natural") == "saddle":
        return "saddle"
    p = g("place")
    if p in ("city", "town", "village", "hamlet", "locality"):
        return p
    if p in ("isolated_dwelling", "farm"):
        return "hamlet"
    if g("natural") == "water" and g("water") not in ("river", "canal", "stream", "wastewater", "ditch", "basin"):
        return "lake"
    if g("leisure") == "nature_reserve" or g("boundary") in ("national_park", "protected_area"):
        return "park"
    if g("natural") == "beach":
        return "beach"
    return None


def clean(s):
    s = re.sub(r"\s+", " ", (s or "").replace("\u00a0", " ").replace("\u200c", "")).strip(" ;,")
    return s.split(";")[0].strip()


# Kiril sözcüğün içine karışmış Latin harfler (Yгүт → Үгүт)
MIX = str.maketrans({"A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "Ү",
                     "a": "а", "c": "с", "e": "е", "h": "һ", "i": "і", "k": "к", "m": "м", "o": "о", "p": "р", "t": "т", "x": "х", "y": "у", "I": "І"})
CYR = re.compile(r"[\u0400-\u052f]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u024f\u0259\u018f]")


def readable(v, land):
    """Uygulamanın yazı tipinde bulunan yazılar: Latin ve Kiril. Ermeni, Arap, Çin yazısı atılır ("桑的克他斯山 Сандық тас" → "Сандық тас")"""
    if not v:
        return ""
    bad = [ch for ch in v if ch.isalpha() and not CYR.match(ch) and not LATIN.match(ch) and ch not in "ʻʼəƏẞẠ-ỹ"]
    if bad:
        v = " ".join(w for w in v.split() if not any(ch in bad for ch in w)).strip(" -–/,;")
        if not re.search(r"[\w]", v):
            return ""
    v = " ".join(w.translate(MIX) if CYR.search(w) and LATIN.search(w) else w for w in v.split(" "))
    if land == "uz" and not CYR.search(v):
        v = re.sub(r"([OoGg])[`'´ʻʼ’‘]", r"\1‘", v)
        v = re.sub(r"[`'´ʻʼ]", "’", v)
    return v.strip()


def name_of(t, land):
    for k in LANGS[land] + ["name"]:
        v = readable(clean(t.get(k)), land)
        if v:
            return v
    for k in OTHERS:
        v = readable(clean(t.get("name:" + k)), land)
        if v:
            return v
    return ""


# "Ош шаары", "Daşoguz şäheri": kentin sınır alanı; aynı kentin noktası zaten var
TAIL = re.compile(r"\s+(шаары|қаласы|şäheri|şehri|shahri|şəhəri|город|айылы|ауылы|obasy|kəndi)$", re.I)
SETTLE = ("city", "town", "village", "hamlet")


def names(t, own, land):
    """Öbür dillerdeki adlar: yalnızca varsa ve asıl addan farklıysa"""
    out = {}
    for k in OTHERS:
        v = readable(clean(t.get("name:" + k)), k)
        if v and v != own:
            out[k] = v
    plain = readable(clean(t.get("name")), land)
    if plain and plain != own and plain not in out.values():
        out["ad"] = plain
    alt = readable(clean(t.get("alt_name")), land) or readable(clean(t.get("old_name")), land)
    if alt and alt != own and alt not in out.values() and len(alt) <= 40:
        out["alt"] = alt
    return out


def ele_of(t):
    """"3 954 m", "3954,5", "3.954" → 3954"""
    s = str(t.get("ele", "")).lower().replace("\u00a0", " ").replace("м", "m").split(";")[0].strip()
    ft = s.endswith("ft") or s.endswith("feet") or s.endswith("'")
    s = re.sub(r"[^0-9.,\-]", "", s)
    if not s:
        return 0
    if re.fullmatch(r"-?\d{1,2}[.,]\d{3}", s):
        s = re.sub(r"[.,]", "", s)
    s = s.replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return 0
    if ft:
        v *= 0.3048
    return int(round(v)) if -500 < v < 8900 else 0


class Poi(osmium.SimpleHandler):
    def __init__(self, land, inside):
        super().__init__()
        self.land, self.inside = land, inside
        self.out = []
        self.outside = 0
        self.seen, self.cells = {}, {}

    def add(self, t, lat, lon, osm, area=False):
        k = kind_of(t)
        if not k:
            return
        if not self.inside.contains(Point(lon, lat)):
            self.outside += 1
            return
        nm = name_of(t, self.land)
        # Adı okunabilir yazıyla bulunmayan yer (sınırın hemen ötesi) işe yaramaz; su kaynağı adsız da kalır
        if not nm and k not in ("spring", "water"):
            return
        if k in SETTLE:
            nm = TAIL.sub("", nm)
            if area and self.near_settlement(lat, lon, {"city": 9, "town": 5}.get(k, 1.5)):
                return
        row = [KI[k], round(lat * 1e5), round(lon * 1e5), nm, ele_of(t)]
        ex = names(t, nm, self.land) if nm else {}
        for x in EXTRA.get(k, ()):
            if x in t:
                ex[x] = clean(t[x])[:200]
        if t.get("man_made") == "water_well":
            ex["kuyu"] = "yes"
        if k in ("spring", "water", "peak", "saddle", "lake", "park"):
            ex["osm"] = osm
        if ex:
            row.append(ex)
        # Aynı yer hem nokta hem alan olarak ya da iki kez çizilmiş olabilir
        if nm:
            reach = {"lake": 8, "park": 25, "city": 15, "town": 6}.get(k, 2)
            key = (k, nm.lower())
            for i in self.seen.get(key, ()):
                o = self.out[i]
                if math.hypot((o[1] - row[1]) * 1.11e-3, (o[2] - row[2]) * 1.11e-3 * math.cos(math.radians(lat))) < reach:
                    if len(row) > 5 and (len(o) < 6 or len(row[5]) > len(o[5])) and not area:
                        self.out[i] = row
                    return
            self.seen.setdefault(key, []).append(len(self.out))
        if k in SETTLE:
            self.cells.setdefault((row[1] // 10000, row[2] // 10000), []).append((lat, lon, k))
        self.out.append(row)

    def near_settlement(self, lat, lon, km):
        a, b = round(lat * 1e5) // 10000, round(lon * 1e5) // 10000
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for y, x, k in self.cells.get((a + i, b + j), ()):
                    if math.hypot((y - lat) * 111, (x - lon) * 111 * math.cos(math.radians(lat))) < km and (km < 5 or k in ("city", "town")):
                        return True
        return False

    def node(self, n):
        if not n.tags:
            return
        t = {tag.k: tag.v for tag in n.tags}
        if kind_of(t):
            self.add(t, n.location.lat, n.location.lon, f"n{n.id}")

    def area(self, a):
        t = {tag.k: tag.v for tag in a.tags}
        k = kind_of(t)
        if not k:
            return
        try:
            best = None
            for ring in a.outer_rings():
                pts = [(nd.lon, nd.lat) for nd in ring]
                if len(pts) < 4:
                    continue
                p = Polygon(pts)
                if best is None or p.area > best.area:
                    best = p
            if best is None:
                return
            # Göl hilal biçimindeyse ağırlık merkezi karaya düşer: içeride bir nokta seçilir
            c = best.centroid if best.contains(best.centroid) else best.representative_point()
        except Exception:
            return
        osm = f"w{a.orig_id()}" if a.from_way() else f"r{a.orig_id()}"
        self.add(t, c.y, c.x, osm, area=True)


class RouteRels(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.rels, self.ways = {}, set()

    def relation(self, r):
        t = {tag.k: tag.v for tag in r.tags}
        if t.get("type") != "route" or t.get("route") not in ("hiking", "foot"):
            return
        ws = [m.ref for m in r.members if m.type == "w"]
        if ws:
            self.rels[r.id] = (t, ws)
            self.ways.update(ws)


class WayGeom(osmium.SimpleHandler):
    def __init__(self, need):
        super().__init__()
        self.need, self.geom = need, {}

    def way(self, w):
        if w.id not in self.need:
            return
        try:
            self.geom[w.id] = [(nd.location.lon, nd.location.lat) for nd in w.nodes]
        except osmium.InvalidLocationError:
            pass


def enc(coords):
    """[(lon,lat)] → düz liste, 1e5 ölçekli, farkla kodlanmış [lat0,lon0,dlat,dlon,...]"""
    out, plat, plon = [], 0, 0
    for lon, lat in coords:
        a, b = round(lat * 1e5), round(lon * 1e5)
        out += [a - plat, b - plon]
        plat, plon = a, b
    return out


def length_km(parts):
    tot = 0
    for line in parts:
        for (x1, y1), (x2, y2) in zip(line, line[1:]):
            tot += math.hypot((x2 - x1) * math.cos(math.radians((y1 + y2) / 2)) * 111.32, (y2 - y1) * 110.57)
    return tot


def pack(path, obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    # mtime sabit: içerik değişmediyse dosya da değişmesin
    with open(path, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0) as g:
        g.write(raw)
    return os.path.getsize(path)


def thin(rows, keep):
    """Dosya büyükse: yakınında köy bulunan yer adı ve mezralar seyreltilir ([keep]: 0-1, tutulacak oran)"""
    near = set()
    big = {KI[k] for k in ("city", "town", "village")}
    for r in rows:
        if r[0] in big:
            a, b = r[1] // 5000, r[2] // 5000
            near.update((a + i, b + j) for i in (-1, 0, 1) for j in (-1, 0, 1))
    out, n = [], 0
    small = {KI["locality"], KI["hamlet"]}
    for r in rows:
        if r[0] in small and (r[1] // 5000, r[2] // 5000) in near:
            n += 1
            if (n * 0.6180339887) % 1 > keep:
                continue
        out.append(r)
    return out


def main(land, pbf, outdir):
    os.makedirs(outdir, exist_ok=True)
    today = datetime.date.today().isoformat()
    regions = [r for r in json.load(open(os.path.join(HERE, "..", "v2", "bolgeler.json"))) if r["country"] == land]
    inside = prep(unary_union([MultiPolygon([Polygon(p[0], p[1:]).buffer(0) for p in r["cut"]]).buffer(0) if len(r["cut"]) > 1
                               else Polygon(r["cut"][0][0], r["cut"][0][1:]).buffer(0) for r in regions]))

    h = Poi(land, inside)
    h.apply_file(pbf, locations=True, idx="flex_mem")
    rows = sorted(h.out, key=lambda r: (r[0], -r[1], r[2]))
    if len(rows) < (200 if land == "kktc" else 1000):
        raise SystemExit(f"{land}: yalnızca {len(rows)} yer çıktı, veri bozuk olabilir")
    path = f"{outdir}/yerler_{land}.json.gz"
    keep = 1.0
    while True:
        size = pack(path, {"v": 2, "c": land, "t": today, "k": KINDS, "p": rows if keep == 1 else thin(rows, keep)})
        if size <= MAX_GZ or keep <= 0:
            break
        keep = round(keep - 0.2, 1)
        print(f"{land}: {size} bayt, seyreltiliyor ({keep})", file=sys.stderr)
    kept = rows if keep == 1 else thin(rows, keep)

    rr = RouteRels()
    rr.apply_file(pbf)
    wg = WayGeom(rr.ways)
    wg.apply_file(pbf, locations=True, idx="flex_mem")
    routes = []
    for rid, (t, ws) in rr.rels.items():
        lines = [wg.geom[w] for w in ws if len(wg.geom.get(w, ())) > 1]
        if not lines:
            continue
        merged = linemerge(MultiLineString(lines))
        parts = list(merged.geoms) if merged.geom_type == "MultiLineString" else [merged]
        simp = [s for s in (list(p.simplify(0.00004).coords) for p in parts) if len(s) > 1]
        if not simp or not any(inside.contains(Point(s[len(s) // 2])) for s in simp):
            continue
        km = length_km(simp)
        name = name_of(t, land) or clean(t.get("ref"))
        if not name and km < 1:
            continue
        meta = {"id": rid, "name": name, "km": round(km, 1)}
        for k in ("ref", "network", "osmc:symbol", "colour", "website", "from", "to", "description", "operator", "symbol", "distance", "roundtrip"):
            if k in t:
                meta[k] = t[k]
        meta.update({k: v for k, v in names(t, name, land).items() if k in OTHERS})
        routes.append({"m": meta, "g": [enc(s) for s in simp]})
    routes.sort(key=lambda r: -r["m"]["km"])
    rsize = pack(f"{outdir}/rotalar_{land}.json.gz", {"v": 2, "c": land, "t": today, "r": routes})

    kinds = collections.Counter(KINDS[r[0]] for r in kept)
    ozet = {"ulke": land, "t": today, "yerler": size, "rotalar": rsize, "n": len(kept), "nr": len(routes), "turler": kinds}
    json.dump(ozet, open(f"{outdir}/ozet_{land}.json", "w"), ensure_ascii=False)
    print(json.dumps(ozet, ensure_ascii=False), "| sınır dışı atılan:", h.outside, "| seyreltme:", keep)
    named = [r for r in kept if r[3]]
    for r in named[:: max(1, len(named) // 25)]:
        print("  ", KINDS[r[0]], r[1] / 1e5, r[2] / 1e5, r[3], r[4] or "", {k: v for k, v in (r[5] if len(r) > 5 else {}).items() if k != "osm"})
    print("   en yüksek:", [(r[3], r[4]) for r in sorted((r for r in kept if r[0] == KI["peak"]), key=lambda r: -r[4])[:8]])
    print("   rotalar:", [(r["m"]["name"], r["m"]["km"]) for r in routes[:12]])


if __name__ == "__main__":
    main(*sys.argv[1:4])
