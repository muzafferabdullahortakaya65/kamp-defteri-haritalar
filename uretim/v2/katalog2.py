#!/usr/bin/env python3
"""Paket bilgi dosyalarından uygulamanın okuduğu katalog: katalog2.py <klasör> <çıktı>"""
import glob, json, os, sys
order = {c: i for i, c in enumerate(('tr', 'kktc', 'az', 'kz', 'kg', 'uz', 'tm'))}
out = [json.load(open(f)) for f in glob.glob(os.path.join(sys.argv[1], '*_info.json'))]
out.sort(key=lambda x: (order.get(x['country'], 9), x.get('plate') or 0, x['name']))
json.dump(out, open(sys.argv[2], 'w'), ensure_ascii=False, separators=(',', ':'))
print(len(out), 'paket,', round(sum(sum(x['files'].values()) for x in out) / 1e9, 2), 'GB')
