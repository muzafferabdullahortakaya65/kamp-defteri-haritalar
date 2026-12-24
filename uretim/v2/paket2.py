#!/usr/bin/env python3
"""Alaçık harita paketi (2. sürüm).

Çıktı (out/<id>/):
  <id>_harita.pmtiles  OSM vektör (Protomaps şeması), z8-15 (daha küçüğü uygulamanın içinde)
  <id>_egri.pmtiles    Eş yükselti çizgileri (katman "contour", alan "ele", "idx"), z12-13
  <id>_dem.pmtiles     Yükseklik (terrarium, kayıpsız webp, 256 px), z8-12 (z12 ≈ 29 m; engebesiz yerde z12 yazılmaz)
  <id>_info.json

v1'den farkı: bölgenin sınırına göre kesilir (dikdörtgen değil), yükseklik iki kat ayrıntılıdır, hazır dağ
gölgesi yoktur (kabartmayı uygulama yükseklikten çizer), düz arazideki pürüz eğrileri temizlenir.
Bellek: yükseklik blok blok işlenir; en büyük bölge de (300 bin km²) birkaç yüz MB ile biter.

Kaynaklar: Protomaps günlük derlemesi (© OpenStreetMap, ODbL), Mapterhorn (Copernicus GLO-30).
"""
import bisect, io, json, math, mmap, os, random, subprocess, sys, time, urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt, gaussian_filter, maximum_filter, minimum_filter
from contourpy import contour_generator, LineType
from shapely.geometry import LineString, box
from pmtiles.tile import zxy_to_tileid, deserialize_directory, deserialize_header, TileType, Compression
from pmtiles.writer import Writer
from shapely.geometry import MultiPolygon, Polygon
from shapely.prepared import prep

ROOT = os.path.dirname(os.path.abspath(__file__))
PM = os.environ.get('PMTILES', 'pmtiles')
PROTOMAPS = os.environ.get('PROTOMAPS', 'https://build.protomaps.com/20261224.pmtiles')
TERRAIN = 'https://download.mapterhorn.com/planet.pmtiles'
Z = 11          # Mapterhorn z11, 512 px ≈ Copernicus GLO-30 çözünürlüğü
TS = 512
BLOCK = 4       # eğriler 4 x 4 karoluk bloklarda çıkarılır
MARGIN = 24     # blok çevresinde pay (yumuşatma komşu blokta da aynı sonucu versin)
STEP = 20


def run(*cmd):
    t = time.time()
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if r.returncode:
        raise RuntimeError(f'{cmd[0]}: {r.stderr.decode(errors="ignore")[-800:]}')
    return time.time() - t


def retry(cmd, times=6):
    for i in range(times):
        try:
            return run(*cmd)
        except RuntimeError as e:
            if i == times - 1:
                raise
            print(f'  yeniden deneniyor ({str(e)[-120:]})', flush=True)
            time.sleep(10 * (i + 1))


class Uzak:
    """İnternetteki dev PMTiles dosyasından seçili karoları okur. Sunucu yoğunlukta 503 döndürüyor:
    her istek ayrı ayrı, bekleyerek yinelenir (hazır araç tek hatada baştan başlıyordu)."""

    def __init__(self, url):
        self.url = url
        self.h = deserialize_header(self.get(0, 127))
        self.root = deserialize_directory(self.get(self.h['root_offset'], self.h['root_length']))
        self.leaf = {}

    def get(self, off, n):
        req = urllib.request.Request(self.url, headers={'Range': f'bytes={off}-{off + n - 1}', 'User-Agent': 'Alacik harita uretimi (github.com/muzafferabdullahortakaya65)'})
        for i in range(12):
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    b = r.read()
                if len(b) == n:
                    return b
            except Exception as e:
                last = e
            time.sleep(min(60, 1.5 * 1.7 ** i) * (.7 + .6 * random.random()))
        raise RuntimeError(f'okunamadı: {self.url} {off}+{n}: {last}')

    @staticmethod
    def _find(d, tid):
        i = bisect.bisect_right(d, tid, key=lambda e: e.tile_id) - 1
        if i < 0:
            return None
        e = d[i]
        return e if e.run_length == 0 or tid - e.tile_id < e.run_length else None

    def where(self, tid):
        d = self.root
        for _ in range(4):
            e = self._find(d, tid)
            if e is None:
                return None
            if e.run_length > 0:
                return self.h['tile_data_offset'] + e.offset, e.length
            if e.offset not in self.leaf:
                self.leaf[e.offset] = deserialize_directory(self.get(self.h['leaf_directory_offset'] + e.offset, e.length))
            d = self.leaf[e.offset]
        return None

    def fetch(self, tiles, path):
        """(z, x, y) listesi → tek dosya; dönen sözlük: karo → (yer, uzunluk)"""
        want = {}
        for t in tiles:
            w = self.where(zxy_to_tileid(*t))
            if w:
                want.setdefault(w, []).append(t)
        spans, cur = [], None
        for off, n in sorted(want):
            if cur and off <= cur[1] + 200_000 and off + n - cur[0] < 12_000_000:
                cur[1] = max(cur[1], off + n)
                cur[2].append((off, n))
            else:
                cur = [off, off + n, [(off, n)]]
                spans.append(cur)
        index, pos, total = {}, 0, 0
        with open(path, 'wb') as f, ThreadPoolExecutor(2) as ex:
            for (a, b, parts), data in zip(spans, ex.map(lambda s: self.get(s[0], s[1] - s[0]), spans)):
                total += len(data)
                for off, n in parts:
                    f.write(data[off - a:off - a + n])
                    for t in want[(off, n)]:
                        index[t] = (pos, n)
                    pos += n
        return index, total


def cover(cut, z):
    """Bölgeye değen karolar"""
    g = MultiPolygon([Polygon(p[0], p[1:]).buffer(0) for p in cut]) if len(cut) > 1 else Polygon(cut[0][0], cut[0][1:]).buffer(0)
    pg, n = prep(g), 2 ** z
    x0, y0, x1, y1 = g.bounds
    ty = lambda la: (1 - math.log(math.tan(math.radians(la)) + 1 / math.cos(math.radians(la))) / math.pi) / 2 * n
    la = lambda y: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    out = []
    for y in range(int(ty(y1)), int(ty(y0)) + 1):
        for x in range(int((x0 + 180) / 360 * n), int((x1 + 180) / 360 * n) + 1):
            if pg.intersects(box(x / n * 360 - 180, la(y + 1), (x + 1) / n * 360 - 180, la(y))):
                out.append((z, x, y))
    return out


def decode(b):
    a = np.asarray(Image.open(io.BytesIO(b)).convert('RGB')).astype(np.float32)
    e = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    e[e < -500] = 0
    if e.shape[0] != TS:
        e = np.asarray(Image.fromarray(e).resize((TS, TS), Image.BILINEAR))
    return e


def rounding(e):
    """Yuvarlama adımı: dağda 1 m, düzlükte ince (düz yerde basamak görünmesin). Dosyayı v1'in yarısına indirir."""
    r = maximum_filter(e, 9) - minimum_filter(e, 9)
    q = np.where(r < 6, .25, np.where(r < 25, .5, 1.0)).astype(np.float32)
    return np.round(e / q) * q


def encode(e):
    v = np.clip(np.round((e + 32768) * 256), 0, 256 ** 3 - 1).astype(np.int64)
    rgb = np.stack([v >> 16, (v >> 8) & 255, v & 255], -1).astype(np.uint8)
    f = io.BytesIO()
    Image.fromarray(rgb).save(f, 'WEBP', lossless=True, quality=80, method=4)
    return f.getvalue()


_raw = None


def _open(path, index, asked=()):
    global _raw
    f = open(path, 'rb')
    _raw = (mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ), index, set(asked))


def raw(z, x, y):
    w = _raw[1].get((z, x, y))
    return None if w is None else _raw[0][w[0]:w[0] + w[1]]


def dem_tiles(job):
    """Küçük ölçekli ham karolardan (z8–10) paketin karoları"""
    z, x, y = job
    b = raw(z, x, y)
    if b is None:
        return []
    e = decode(b)
    if e.max() <= 0 and e.min() >= 0:
        return []  # deniz
    return [(zxy_to_tileid(z, x, y), encode(rounding(e.reshape(256, 2, 256, 2).mean((1, 3)))))]


def block(job):
    """Bir blok (4 x 4 ham karo ve çevresi): (yükseklik karoları, eğri satırları)"""
    bx, by, want = job
    n = BLOCK * TS
    a = np.zeros((n + 2 * MARGIN, n + 2 * MARGIN), np.float32)
    out = np.zeros(a.shape, bool)  # istenmemiş karo: bölgenin dışı, yüksekliği bilinmiyor
    have = []
    for ty in range(by * BLOCK - 1, (by + 1) * BLOCK + 1):
        for tx in range(bx * BLOCK - 1, (bx + 1) * BLOCK + 1):
            ox, oy = (tx - bx * BLOCK) * TS + MARGIN, (ty - by * BLOCK) * TS + MARGIN
            x0, y0 = max(0, ox), max(0, oy)
            x1, y1 = min(a.shape[1], ox + TS), min(a.shape[0], oy + TS)
            if x1 <= x0 or y1 <= y0:
                continue
            b = raw(Z, tx, ty)
            if b is None:
                out[y0:y1, x0:x1] = (Z, tx, ty) not in _raw[2]
                continue
            e = decode(b)
            a[y0:y1, x0:x1] = e[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
            if 0 <= ox < n and 0 <= oy < n:
                have.append((tx, ty))
    if not have:
        return [], ''
    if out.any():
        # Bölgenin bittiği yerde yapay uçurum (ve sıkışık eğri) oluşmasın: en yakın yükseklikle doldurulur
        i = distance_transform_edt(out, return_distances=False, return_indices=True)
        a = a[i[0], i[1]]
    return heights(a, have, bx, by), contours(a, bx, by, out)


def heights(a, have, bx, by):
    """Bloktaki z11 ve z12 karoları. Düzlükte uydu verisinin pürüzü süzülür (dosyayı boşuna büyütüyor, haritada
    karıncalanma yapıyordu); süzgeç bloğun payını kullandığı için komşu karoda da aynı sonucu verir.
    Engebesiz yerin z12 karosu yazılmaz: uygulama z11'den büyütür (bozkır paketi yarıdan çok küçülür)."""
    r = maximum_filter(a, 9) - minimum_filter(a, 9)
    w = np.clip((r - 3) / 9, 0, 1).astype(np.float32)
    f = gaussian_filter(a, 3.5) * (1 - w) + a * w
    f[a == 0] = 0  # deniz düzeyi olduğu gibi
    q = np.where(r < 6, .25, np.where(r < 25, .5, 1.0)).astype(np.float32)
    f = np.round(f / q) * q
    out = []
    for tx, ty in have:
        ox, oy = (tx - bx * BLOCK) * TS + MARGIN, (ty - by * BLOCK) * TS + MARGIN
        t = f[oy:oy + TS, ox:ox + TS]
        if t.max() <= 0 and t.min() >= 0:
            continue  # deniz
        out.append((zxy_to_tileid(Z, tx, ty), encode(rounding(t.reshape(256, 2, 256, 2).mean((1, 3))))))
        for j in (0, 1):
            for i in (0, 1):
                c = t[j * 256:j * 256 + 256, i * 256:i * 256 + 256]
                if c.max() - c.min() >= 120 or r[oy + j * 256:oy + j * 256 + 256, ox + i * 256:ox + i * 256 + 256].mean() >= 5:
                    out.append((zxy_to_tileid(Z + 1, tx * 2 + i, ty * 2 + j), encode(c)))
    return out


def contours(a, bx, by, missing):
    """Bloğun eğrileri: GeoJSON satırları (boylam, enlem)"""
    n = BLOCK * TS
    if a.max() - a.min() < 1:
        return ''
    # Dağda hafif, düzlükte güçlü yumuşatma: uydu verisinin pürüzü ovada karalama gibi çizgi üretmesin
    s, t = gaussian_filter(a, 1.2), gaussian_filter(a, 4)
    lat = math.atan(math.sinh(math.pi * (1 - 2 * (by + .5) * BLOCK / 2 ** Z)))
    px = 40075016.686 * math.cos(lat) / 2 ** Z / TS
    gy, gx = np.gradient(t, px)
    w = np.clip((np.hypot(gx, gy) - .02) / .06, 0, 1).astype(np.float32)
    f = t * (1 - w) + s * w
    # Tam düzeyde kalan geniş düzlük (göl yüzeyi) çizgi üretmesin
    f += .013
    gen = contour_generator(z=np.ma.array(f, mask=missing) if missing.any() else f, line_type=LineType.Separate)
    rect = box(MARGIN - .5, MARGIN - .5, MARGIN + n - .5, MARGIN + n - .5)
    lo, hi = math.ceil(f.min() / STEP) * STEP, math.floor(f.max() / STEP) * STEP
    out = []
    world = 2 ** Z * TS
    for lev in range(int(lo), int(hi) + 1, STEP):
        if lev == 0:
            continue  # kıyı çizgisi haritada zaten var
        for ln in gen.lines(lev):
            if len(ln) < 4:
                continue
            closed = abs(ln[0] - ln[-1]).max() < 1e-6
            if closed:
                xs, ys = ln[:, 0], ln[:, 1]
                area = abs(np.dot(xs[:-1], ys[1:]) - np.dot(xs[1:], ys[:-1])) / 2 * px * px
                if area < 12000:
                    continue  # 1,2 hektardan küçük halka: pürüz
            x, y = ln[:, 0], ln[:, 1]
            inside = x.min() >= MARGIN - .5 and y.min() >= MARGIN - .5 and x.max() <= MARGIN + n - .5 and y.max() <= MARGIN + n - .5
            if inside:
                parts = [ln]
            else:
                g = LineString(ln).intersection(rect)
                if g.is_empty:
                    continue
                parts = [np.asarray(p.coords) for p in (g.geoms if hasattr(g, 'geoms') else [g]) if p.geom_type == 'LineString']
            for p in parts:
                if len(p) < 2:
                    continue
                wx = (bx * BLOCK * TS + p[:, 0] - MARGIN + .5) / world
                wy = (by * BLOCK * TS + p[:, 1] - MARGIN + .5) / world
                lon = wx * 360 - 180
                la = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * wy))))
                c = ','.join(f'[{a_:.5f},{b_:.5f}]' for a_, b_ in zip(lon, la))
                out.append(f'{{"type":"Feature","properties":{{"ele":{lev},"idx":{1 if lev % 100 == 0 else 0}}},"geometry":{{"type":"LineString","coordinates":[{c}]}}}}')
    return '\n'.join(out) + ('\n' if out else '')


def build(r, out_dir, workers):
    pid, name = r['id'], r['name']
    od = os.path.join(out_dir, pid)
    tmp = os.path.join(od, 'tmp')
    os.makedirs(tmp, exist_ok=True)
    region = os.path.join(tmp, 'bolge.geojson')
    with open(region, 'w') as f:
        json.dump({'type': 'Feature', 'properties': {}, 'geometry': {'type': 'MultiPolygon', 'coordinates': r['cut']}}, f)
    files = {k: os.path.join(od, f'{pid}_{k}.pmtiles') for k in ('harita', 'egri', 'dem')}

    dt = retry([PM, 'extract', PROTOMAPS, files['harita'], f'--region={region}', '--minzoom=8', '--maxzoom=15', '--download-threads=4'])
    print(f'  harita {os.path.getsize(files["harita"]) / 1e6:.1f} MB ({dt:.0f} sn)', flush=True)
    t = time.time()
    ham = os.path.join(tmp, 'ham.bin')
    asked = [k for z in range(8, Z + 1) for k in cover(r['cut'], z)]
    index, total = Uzak(TERRAIN).fetch(asked, ham)
    have = set(index)
    print(f'  ham yükseklik {total / 1e6:.1f} MB, {len(have)} karo ({time.time() - t:.0f} sn)', flush=True)
    t = time.time()
    with ProcessPoolExecutor(workers, initializer=_open, initargs=(ham, index, asked)) as ex:
        tiles = {}
        for part in ex.map(dem_tiles, sorted(k for k in have if k[0] < Z), chunksize=8):
            tiles.update(part)
        gj = os.path.join(tmp, 'egri.geojsonl')
        lines = 0
        blocks = sorted({(x // BLOCK, y // BLOCK) for z, x, y in have if z == Z})
        with open(gj, 'w') as f:
            for part, text in ex.map(block, [(x, y, None) for x, y in blocks]):
                tiles.update(part)
                f.write(text)
                lines += text.count('\n')
        bb = r['bbox']
        with open(files['dem'], 'wb') as f:
            w = Writer(f)
            for i in sorted(tiles):
                w.write_tile(i, tiles[i])
            w.finalize({'tile_type': TileType.WEBP, 'tile_compression': Compression.NONE, 'min_zoom': 8, 'max_zoom': Z + 1,
                        'min_lon_e7': int(bb[0] * 1e7), 'min_lat_e7': int(bb[1] * 1e7), 'max_lon_e7': int(bb[2] * 1e7), 'max_lat_e7': int(bb[3] * 1e7),
                        'center_zoom': 9, 'center_lon_e7': int((bb[0] + bb[2]) / 2 * 1e7), 'center_lat_e7': int((bb[1] + bb[3]) / 2 * 1e7)},
                       {'name': f'{name} yükseklik', 'attribution': 'Mapterhorn, Copernicus GLO-30'})
        n = len(tiles)
        tiles = None
        print(f'  yükseklik {os.path.getsize(files["dem"]) / 1e6:.1f} MB, {n} karo ({time.time() - t:.0f} sn)', flush=True)
    if lines == 0:
        with open(gj, 'w') as f:  # dümdüz bölge: boş dosya olmasın
            c = r['bbox']
            f.write(json.dumps({'type': 'Feature', 'properties': {'ele': 0, 'idx': 0}, 'geometry': {'type': 'LineString', 'coordinates': [[c[0], c[1]], [c[0] + 1e-4, c[1]]]}}) + '\n')
    print(f'  {lines} eğri, {os.path.getsize(gj) / 1e6:.0f} MB ({time.time() - t:.0f} sn)', flush=True)
    # Uygulama z12'de yalnızca 100 m'lik çizgileri, z13'ten sonra hepsini çizer: öteki yakınlıklar yazılmaz.
    # Sadeleştirme 5 birim ≈ 5 m, ızgara 2048 ≈ 2 m (kaynak veri 30 m ayrıntıda)
    dt = run('tippecanoe', '-o', files['egri'], '-l', 'contour', '-Z12', '-z13', '--force', '-P', '-t', tmp,
             '-j', '{"contour":["any",["==","idx",1],[">=","$zoom",13]]}',
             *os.environ.get('EGRI', '--simplification=3 --full-detail=11 --low-detail=11').split(),
             '--no-tile-size-limit', '--no-feature-limit', '-n', f'{name} eş yükselti', '-A', 'Mapterhorn, Copernicus GLO-30', gj)
    print(f'  eş yükselti {os.path.getsize(files["egri"]) / 1e6:.1f} MB ({dt:.0f} sn)', flush=True)
    info = {k: r[k] for k in ('id', 'name', 'country', 'plate', 'bbox')}
    info['v'] = 2
    info['files'] = {k: os.path.getsize(p) for k, p in files.items()}
    json.dump(info, open(os.path.join(od, f'{pid}_info.json'), 'w'), ensure_ascii=False)
    for f in os.listdir(tmp):
        if not os.environ.get('SAKLA'):
            os.remove(os.path.join(tmp, f))
    print(f'  TOPLAM {sum(info["files"].values()) / 1e6:.1f} MB', flush=True)
    return info


if __name__ == '__main__':
    regions = {r['id']: r for r in json.load(open(os.path.join(ROOT, 'bolgeler.json')))}
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, 'out')
    t = time.time()
    r = regions[sys.argv[1]]
    print(f'== {r["name"]} ({r["km2"]} km²)', flush=True)
    build(r, out, int(os.environ.get('ISCI', os.cpu_count() or 2)))
    print(f'  süre {time.time() - t:.0f} sn')
