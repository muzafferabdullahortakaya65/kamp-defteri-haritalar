"""Türkçe ve İngilizce tür adlarını Vikiveri'den tazeler (hafif, yalnızca adlar).

Vikiveri'ye her ay yeni Türkçe adlar ekleniyor; bütün kataloğu (fotoğraflar, Vikipedi özetleri)
yeniden üretmeden yalnızca adları günceller.

Girdi: turler.json            [[gbif_anahtarı, bilimsel_ad, grup], ...]  (hayvanlar)
       ../flora/turler.json  varsa (bitkiler)
Çıktı: out/adlar.json         {gbif_anahtarı: [türkçe, ingilizce]}  (boş: ad yok)
       Önceki adlar.json verilirse (--onceki) kaç yeni Türkçe ad geldiğini yazar.
"""
import argparse, json, os, time, urllib.error, urllib.parse, urllib.request

UA = 'KampDefteriKatalog/2.0.1 (https://github.com/muzafferabdullahortakaya65/kamp-defteri-haritalar; offline camping guide for Turkey)'


def sparql(q, tries=8):
    for t in range(tries):
        try:
            req = urllib.request.Request('https://query.wikidata.org/sparql',
                                         data=urllib.parse.urlencode({'query': q, 'format': 'json'}).encode(),
                                         headers={'User-Agent': UA, 'Accept': 'application/sparql-results+json'})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())['results']['bindings']
        except urllib.error.HTTPError as e:
            ra = e.headers.get('Retry-After') if e.headers else None
            time.sleep(int(ra) if ra and ra.isdigit() else min(120, 5 * 2 ** t))
        except Exception:
            time.sleep(min(60, 5 * 2 ** t))
    raise SystemExit('Vikiveri yanıt vermedi')


def names(keys):
    """GBIF anahtarı → (tr, en). Etiket yoksa P1843 (yaygın ad) kullanılır."""
    out = {}
    for i in range(0, len(keys), 300):
        vals = ' '.join(f'"{k}"' for k in keys[i:i + 300])
        q = f'''SELECT ?gbif ?trL ?enL (SAMPLE(?trV) AS ?trN) (SAMPLE(?enV) AS ?enN) WHERE {{
  VALUES ?gbif {{ {vals} }}
  ?item wdt:P846 ?gbif .
  OPTIONAL {{ ?item rdfs:label ?trL FILTER(LANG(?trL) = "tr") }}
  OPTIONAL {{ ?item rdfs:label ?enL FILTER(LANG(?enL) = "en") }}
  OPTIONAL {{ ?item wdt:P1843 ?trV FILTER(LANG(?trV) = "tr") }}
  OPTIONAL {{ ?item wdt:P1843 ?enV FILTER(LANG(?enV) = "en") }}
}} GROUP BY ?gbif ?trL ?enL'''
        for b in sparql(q):
            g = b['gbif']['value']
            tr = (b.get('trN') or b.get('trL') or {}).get('value', '')
            en = (b.get('enN') or b.get('enL') or {}).get('value', '')
            # Etiket çoğu zaman yalnızca bilimsel addır: o zaman ad sayma
            if g in SCI and tr.lower() == SCI[g].lower(): tr = ''
            if g in SCI and en.lower() == SCI[g].lower(): en = ''
            if (tr or en) and g not in out:
                out[g] = [tr[:1].upper() + tr[1:] if tr else '', en[:1].upper() + en[1:] if en else '']
        print(f'{min(i + 300, len(keys))}/{len(keys)}', flush=True)
        time.sleep(1)
    return out


ap = argparse.ArgumentParser()
ap.add_argument('--onceki', help='önceki adlar.json (karşılaştırma için)')
a = ap.parse_args()

turler = json.load(open('turler.json'))
if os.path.exists('../flora/turler.json'):
    turler += json.load(open('../flora/turler.json'))
SCI = {str(k): s for k, s, _ in turler}
adlar = names(list(SCI))
os.makedirs('out', exist_ok=True)
json.dump(adlar, open('out/adlar.json', 'w'), ensure_ascii=False, separators=(',', ':'))
tr = sum(1 for v in adlar.values() if v[0])
print('Türkçe adı olan', tr, 'İngilizce adı olan', sum(1 for v in adlar.values() if v[1]))
if a.onceki and os.path.exists(a.onceki):
    eski = json.load(open(a.onceki))
    yeni = [k for k, v in adlar.items() if v[0] and not (eski.get(k) or ['', ''])[0]]
    print('Yeni Türkçe ad', len(yeni), ':', ', '.join(f'{SCI[k]} = {adlar[k][0]}' for k in yeni[:40]))
