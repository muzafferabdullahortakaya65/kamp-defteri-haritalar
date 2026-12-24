#!/usr/bin/env python3
"""İşi paralel gruplara böler: grup2.py <bölgeler|ülkeler|hepsi> <evet|hayır> <yüklü dosya listesi>
Çıktı GitHub Actions biçiminde: gruplar=["a,b","c",…]"""
import json, os, sys
R = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bolgeler.json')))
sec = {s.strip() for s in sys.argv[1].split(',') if s.strip()}
if sec and 'hepsi' not in sec:
    R = [r for r in R if r['id'] in sec or r['country'] in sec]
if sys.argv[2].strip().lower() not in ('evet', 'e', 'true'):
    var = {l.strip() for l in open(sys.argv[3])}
    R = [r for r in R if f"{r['id']}_info.json" not in var]
# Yük kabaca alanla artar; her bölgenin sabit bir payı da var
yuk = lambda r: r['km2'] + 9000
n = max(1, min(24, len(R)))
g = [[0, []] for _ in range(n)]
for r in sorted(R, key=yuk, reverse=True):
    b = min(g, key=lambda x: x[0])
    b[0] += yuk(r)
    b[1].append(r['id'])
print('gruplar=' + json.dumps([','.join(x[1]) for x in g if x[1]]))
