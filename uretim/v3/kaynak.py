#!/usr/bin/env python3
"""Bir ülkenin OSM dışındaki açık yol verisini indirip sıkı ikili dosyaya çevirir: kaynak.py <tr|cy|az|kz|kg|uz|tm> <çıktı klasörü>

  meta_<ü>.bin  Meta "Map With AI": yapay zekâ ile görüntüden bulunan, OSM'de olmayan yollar (MIT)
  ms_<ü>.bin    Microsoft RoadDetections (ODbL)
  tt_<ü>.bin    TomTom, Overture Maps üzerinden (ODbL)
Kayıt: u16 nokta sayısı, f32 değer (Meta'da yol türü, Microsoft'ta genişlik), i32 x 2 mikro derece (boylam, enlem).
"""
import collections, io, json, math, os, re, sqlite3, struct, subprocess, sys, time, urllib.request, zipfile
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
META = 'https://rapideditor.org/country_exports/{}_mapwithai_road_data.gpkg.tar.gz'
MS = 'https://usaminedroads.z19.web.core.windows.net/drops/2025.04.28/{}.zip'
ALFA3 = {'tr': 'TUR', 'cy': 'CYP', 'az': 'AZE', 'kz': 'KAZ', 'kg': 'KGZ', 'uz': 'UZB', 'tm': 'TKM'}
KOD = {'track': 0, 'residential': 1, 'unclassified': 2, 'service': 3, 'path': 4, 'tertiary': 5, 'secondary': 6, 'primary': 7, 'trunk': 8, 'footway': 9}


def yaz(f, a, w):
    """Çizgi (n, 2) derece"""
    for i in range(0, len(a) - 1, 65000):
        q = a[i:i + 65001]
        f.write(struct.pack('<Hf', len(q), w) + np.round(q * 1e6).astype('<i4').tobytes())


def km(a):
    d = np.diff(a, axis=0) * [111320 * math.cos(math.radians(a[0, 1])), 110574]
    return float(np.hypot(d[:, 0], d[:, 1]).sum()) / 1000


def meta(u, cikti, tmp):
    U = u.upper()
    subprocess.run(['bash', '-o', 'pipefail', '-c', f'curl -sfL --retry 8 --retry-all-errors "{META.format(U)}" | tar xz -C "{tmp}"'], check=True)
    yol = os.path.join(tmp, f'{U}_mapwithai_road_data.gpkg')
    top = collections.Counter()
    c = sqlite3.connect(yol)
    with open(os.path.join(cikti, f'meta_{u}.bin'), 'wb') as f:
        for g, tag in c.execute(f'select geom, highway_tag from "{U}_mapwithai_road_data"'):
            w = g[8 + [0, 32, 48, 48, 64][(g[3] >> 1) & 7]:]
            e = '<' if w[0] == 1 else '>'
            k, n = struct.unpack_from(e + 'II', w, 1)
            if k != 2 or n < 2:
                continue
            a = np.frombuffer(w, e + 'f8', 2 * n, 9).reshape(-1, 2)
            top[tag] += km(a)
            yaz(f, a, KOD.get(tag, 15))
    c.close()
    os.remove(yol)
    print('meta', u, round(sum(top.values())), 'km', {k: round(v) for k, v in top.most_common(6)}, flush=True)


def microsoft(u, cikti, tmp):
    z = os.path.join(tmp, 'ms.zip')
    subprocess.run(['curl', '-sfL', '--retry', '8', '--retry-all-errors', '-o', z, MS.format('Western_Asia' if u in ('tr', 'cy', 'az') else 'Central_Asia')], check=True)
    kod, top = ALFA3[u].encode(), 0
    with zipfile.ZipFile(z) as zf, open(os.path.join(cikti, f'ms_{u}.bin'), 'wb') as f:
        for ad in zf.namelist():
            with zf.open(ad) as s:
                for satir in io.BufferedReader(s, 1 << 22):
                    if satir[:3] != kod:
                        continue
                    o = json.loads(satir[4:])
                    g = o.get('geometry') or o
                    for c in ([g['coordinates']] if g['type'] == 'LineString' else g['coordinates']):
                        a = np.asarray(c, np.float64)[:, :2]
                        if len(a) > 1:
                            top += km(a)
                            yaz(f, a, float((o.get('properties') or {}).get('WidthMeters') or 0))
    os.remove(z)
    print('microsoft', u, round(top), 'km', flush=True)


def tomtom(u, cikti):
    import duckdb
    R = json.load(open(os.path.join(ROOT, '..', 'v2', 'bolgeler.json')))
    b = [r['bbox'] for r in R if r['country'] == {'cy': 'kktc'}.get(u, u)]
    b = [min(x[0] for x in b) - .05, min(x[1] for x in b) - .05, max(x[2] for x in b) + .05, max(x[3] for x in b) + .05]
    liste = urllib.request.urlopen('https://overturemaps-us-west-2.s3.amazonaws.com/?list-type=2&delimiter=/&prefix=release/', timeout=60).read().decode()
    surum = sorted(set(re.findall(r'release/([0-9.\-]+)/', liste)))[-1]
    for deneme in range(5):
        try:
            c = duckdb.connect()
            c.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2'; SET s3_access_key_id=''; SET s3_secret_access_key=''; SET http_retries=10; SET http_timeout=120000; SET geometry_always_xy=true")
            top = n = 0
            with open(os.path.join(cikti, f'tt_{u}.bin'), 'wb') as f:
                cur = c.execute(f"""SELECT ST_AsWKB(geometry) FROM read_parquet('s3://overturemaps-us-west-2/release/{surum}/theme=transportation/type=segment/*', hive_partitioning=1)
                    WHERE bbox.xmin<{b[2]} AND bbox.xmax>{b[0]} AND bbox.ymin<{b[3]} AND bbox.ymax>{b[1]} AND subtype='road'
                    AND len(list_filter(sources, lambda s: s.dataset='TomTom' AND (s.property IS NULL OR s.property='')))>0""")
                while r := cur.fetchmany(20000):
                    for g, in r:
                        g = bytes(g)
                        a = np.frombuffer(g, '<f8', 2 * struct.unpack_from('<I', g, 5)[0], 9).reshape(-1, 2)
                        top += km(a)
                        n += 1
                        yaz(f, a, 0)
            print('tomtom', u, surum, n, 'yol', round(top), 'km', flush=True)
            return
        except Exception as e:
            print('  yeniden:', str(e)[:200], flush=True)
            time.sleep(20 * (deneme + 1))
    raise SystemExit('Overture okunamadı')


if __name__ == '__main__':
    u, cikti = sys.argv[1:3]
    tmp = os.environ.get('GECICI', cikti)
    os.makedirs(cikti, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    tomtom(u, cikti)
    microsoft(u, cikti, tmp)
    meta(u, cikti, tmp)
