"""Bitki kataloğu fotoğrafları: GBIF anahtarı -> Wikidata (P846) -> görsel (P18) -> Commons (lisanslı, 320 px WebP).

Girdi : katalog.json.gz (uygulamadaki assets/flora/katalog.json.gz)
Çıktı : out/img/<gbif_anahtarı>.webp, out/credits.json  {anahtar: {a: yazar, l: lisans, f: dosya}}
"""
import concurrent.futures as cf, gzip, io, json, os, re, sys, time, urllib.parse, urllib.request
from PIL import Image

UA = 'KampDefteriFlora/1.0 (https://github.com/MuzafferAbdullahOrtakaya/kamp-defteri-haritalar; offline camping guide for Turkey)'
KAT = sys.argv[1]
OUT = 'out'
os.makedirs(f'{OUT}/img', exist_ok=True)
OK = re.compile(r'^(cc0|public domain|pd|cc by(-sa)?[ -]?[0-9.]*.*|cc-by(-sa)?-[0-9.]+.*)', re.I)

def get(url, data=None, raw=False, tries=6):
    for t in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={'User-Agent': UA, 'Accept': '*/*' if raw else 'application/json'})
            with urllib.request.urlopen(req, timeout=60) as r:
                b = r.read()
                return b if raw else json.loads(b)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return None
            time.sleep(min(90, 5 * 2 ** t))
        except Exception:
            time.sleep(min(60, 3 * 2 ** t))
    return None

d = json.loads(gzip.open(KAT).read().decode('utf-8'))
keys = [str(r[0]) for r in d['turler']]
names = {str(r[0]): r[1] for r in d['turler']}
print('tür', len(keys), flush=True)

# 1) GBIF -> Wikidata
g2q = {}
def sparql(chunk):
    vals = ' '.join(f'"{x}"' for x in chunk)
    q = f'SELECT ?gbif ?item WHERE {{ VALUES ?gbif {{ {vals} }} ?item wdt:P846 ?gbif . }}'
    dd = get('https://query.wikidata.org/sparql', data=urllib.parse.urlencode({'query': q, 'format': 'json'}).encode())
    return [(b['gbif']['value'], b['item']['value'].rsplit('/', 1)[1]) for b in (dd or {}).get('results', {}).get('bindings', [])]
chunks = [keys[i:i + 200] for i in range(0, len(keys), 200)]
with cf.ThreadPoolExecutor(3) as ex:
    for res in ex.map(sparql, chunks):
        for gv, q in res:
            g2q.setdefault(q, []).append(gv)
print('wikidata ögesi', len(g2q), flush=True)

# 2) Wikidata -> P18 dosya adı
q2f = {}
def ents(qs):
    dd = get('https://www.wikidata.org/w/api.php?' + urllib.parse.urlencode({'action': 'wbgetentities', 'ids': '|'.join(qs), 'props': 'claims', 'format': 'json', 'maxlag': 5}))
    res = {}
    for q, e in ((dd or {}).get('entities') or {}).items():
        c = e.get('claims', {}).get('P18', [])
        if c:
            v = c[0].get('mainsnak', {}).get('datavalue', {}).get('value')
            if isinstance(v, str): res[q] = v
    return res
qlist = list(g2q)
with cf.ThreadPoolExecutor(3) as ex:
    for res in ex.map(ents, [qlist[i:i + 50] for i in range(0, len(qlist), 50)]):
        q2f.update(res)
print('P18 olan öge', len(q2f), flush=True)

# 3) Commons metaverisi
def strip(s): return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', s or '')).strip()
def info(files):
    dd = get('https://commons.wikimedia.org/w/api.php?' + urllib.parse.urlencode({'action': 'query', 'prop': 'imageinfo', 'iiprop': 'url|extmetadata',
             'iiurlwidth': 480, 'titles': '|'.join('File:' + f for f in files), 'format': 'json', 'formatversion': 2, 'maxlag': 5}))
    res = {}
    for p in ((dd or {}).get('query', {}).get('pages') or []):
        ii = (p.get('imageinfo') or [None])[0]
        if not ii: continue
        md = ii.get('extmetadata', {})
        lic = strip(md.get('LicenseShortName', {}).get('value'))
        if not OK.match(lic): continue
        res[p['title'][5:]] = {'u': ii.get('thumburl') or ii.get('url'), 'a': strip(md.get('Artist', {}).get('value'))[:80] or 'bilinmiyor', 'l': lic}
    return res
files = sorted(set(q2f.values()))
meta = {}
with cf.ThreadPoolExecutor(3) as ex:
    for res in ex.map(info, [files[i:i + 40] for i in range(0, len(files), 40)]):
        meta.update(res)
print('lisanslı dosya', len(meta), flush=True)

# 4) İndir, küçült, kaydet
credits = {}
def fetch(f):
    m = meta.get(f)
    if not m: return f, None
    if all(os.path.exists(f'{OUT}/img/{gv}.webp') for q, fn in q2f.items() if fn == f for gv in g2q[q]):
        return f, b'SKIP'
    time.sleep(0.2)
    return f, get(m['u'], raw=True, tries=4)
done = 0
with cf.ThreadPoolExecutor(4) as ex:
    for f, b in ex.map(fetch, [f for f in files if f in meta]):
        if not b: continue
        if b == b'SKIP':
            for q, fn in q2f.items():
                if fn != f: continue
                for gv in g2q[q]:
                    credits[gv] = {'a': meta[f]['a'], 'l': meta[f]['l'], 'f': f, 's': 'c', 'n': names.get(gv, '')}
                    done += 1
            continue
        try:
            im = Image.open(io.BytesIO(b)).convert('RGB')
        except Exception:
            continue
        im.thumbnail((320, 320), Image.LANCZOS)
        for q, fn in q2f.items():
            if fn != f: continue
            for gv in g2q[q]:
                im.save(f'{OUT}/img/{gv}.webp', 'WEBP', quality=55, method=6)
                credits[gv] = {'a': meta[f]['a'], 'l': meta[f]['l'], 'f': f, 's': 'c', 'n': names.get(gv, '')}
                done += 1
        if done and done % 200 < 5: print('indirilen', done, flush=True)
with open(f'{OUT}/credits.json', 'w', encoding='utf-8') as fh:
    json.dump(credits, fh, ensure_ascii=False, separators=(',', ':'))
print('BITTI indirilen foto', done, 'tür kapsamı %', round(100 * done / len(keys), 2), flush=True)
