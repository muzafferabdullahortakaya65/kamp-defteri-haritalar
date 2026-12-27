#!/usr/bin/env python3
"""İşi paralel gruplara böler (bir grupta tek ülke: yol kaynağı dosyaları bir kez iner).
grup3.py <bölgeler|ülkeler|hepsi> <evet|hayır> <yüklü dosya listesi>  →  gruplar=[{"ulke","kaynak","bolgeler"}] ve ulkeler=[…]"""
import json, os, sys
from yol_ek import KOMSU
R = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'v2', 'bolgeler.json')))
sec = {s.strip() for s in sys.argv[1].split(',') if s.strip()}
if sec and 'hepsi' not in sec:
    R = [r for r in R if r['id'] in sec or r['country'] in sec]
if sys.argv[2].strip().lower() not in ('evet', 'e', 'true'):
    var = {l.strip() for l in open(sys.argv[3])}
    R = [r for r in R if f"{r['id']}_info.json" not in var]
yuk = lambda r: r['km2'] * (2.2 if r['country'] == 'kz' else 1) + 12000
g = []
for u in dict.fromkeys(r['country'] for r in R):
    L = sorted((r for r in R if r['country'] == u), key=yuk, reverse=True)
    n = max(1, round(sum(map(yuk, L)) / 330000))
    k = [[0, []] for _ in range(min(n, len(L)))]
    for r in L:
        b = min(k, key=lambda x: x[0])
        b[0] += yuk(r)
        b[1].append(r['id'])
    g += [{'ulke': u, 'kaynak': 'kaynak-' + (KOMSU[u][0] if len(KOMSU[u]) == 1 else '{' + ','.join(KOMSU[u]) + '}'), 'bolgeler': ' '.join(x[1])} for x in k]
print('gruplar=' + json.dumps(g))
print('ulkeler=' + json.dumps(sorted({k for x in g for k in KOMSU[x['ulke']]})))
