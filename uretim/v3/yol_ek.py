#!/usr/bin/env python3
"""Harita paketine OSM'de olmayan yolları ekler: yol_ek.py <bölge> <girdi_harita.pmtiles> <çıktı.pmtiles> <kaynak klasörü> <yükseklik.pmtiles> [bilgi.json]

Kaynaklar (açık veri, uydu görüntüsünden ya da TomTom'dan):
  tt_<ülke>.bin    TomTom, Overture Maps üzerinden (ODbL)
  meta_<ülke>.bin  Meta "Map With AI" (MIT): OSM'de olmayan yollar
  ms_<ülke>.bin    Microsoft RoadDetections (ODbL)
Hangisinin gerçekten yol olduğuna arazi (diklik, dere yatağı), öteki kaynağın onayı ve ağdaki yeri birlikte bakarak
karar verilir (bkz. puan). Eklenen yollar "roads" katmanına kind=path, kind_detail=track ile yazılır; "ek" alanı kaynağını söyler
(1 görüntüden bulundu, 2 TomTom). OSM'nin kendi yollarına ve öteki katmanlara dokunulmaz.
"""
import collections, gzip, json, math, os, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from pmtiles.reader import MmapSource, Reader
from pmtiles.tile import deserialize_directory, tileid_to_zxy, zxy_to_tileid
from pmtiles.writer import Writer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import geo, mvt, yukseklik

ISCI = int(os.environ.get('ISCI', os.cpu_count() or 2))
KOMSU = {'tr': ['tr', 'cy', 'az'], 'kktc': ['cy'], 'az': ['az', 'tr'], 'kz': ['kz', 'kg', 'uz', 'tm'],
         'kg': ['kg', 'kz', 'uz'], 'uz': ['uz', 'kz', 'kg', 'tm'], 'tm': ['tm', 'uz', 'kz']}
D1, D2, GECIS = 22.0, 45.0, 62.0
ESIK = {'kz': .72, 'tm': .65}  # bozkırda görüntüden çıkanların çoğu tarla sınırı ya da silik iz: eşik yüksek
KENT = 13.0       # km/km²: bundan sık yol ağı olan yer kenttir, görüntüden yol eklenmez


def karolar(yol):
    """Paketteki karolar: (kimlik, tekrar, bayt). Aynı içerik bir kez okunur."""
    f = open(yol, 'rb')
    k = MmapSource(f)
    r = Reader(k)
    h = r.header()
    out = []

    def gez(o, n):
        for e in deserialize_directory(k(o, n)):
            if e.run_length == 0:
                gez(h['leaf_directory_offset'] + e.offset, e.length)
            else:
                out.append((e.tile_id, e.run_length, h['tile_data_offset'] + e.offset, e.length))
    gez(h['root_offset'], h['root_length'])
    return h, r.metadata(), out, k


def birlestir(L):
    """[(P, B)] → tek (P, B)"""
    L = [x for x in L if len(x[1]) > 1]
    if not L:
        return np.empty((0, 2)), np.zeros(1, np.int64)
    P = np.concatenate([p for p, _ in L])
    n = np.cumsum([0] + [len(p) for p, _ in L])
    return P, np.concatenate([b[:-1] + o for (_, b), o in zip(L, n)] + [[n[-1]]])


def sec(P, B, k):
    """Yalnızca k ile seçilen çizgiler"""
    n = np.diff(B)[k]
    yb = np.concatenate([[0], np.cumsum(n)])
    i = np.repeat(B[:-1][k] - yb[:-1], n) + np.arange(yb[-1])
    return P[i], yb


def taban(om, tiles, kes):
    """Paketteki yollar (dünya birimi). z15 karosu bölgenin sınırında bitiyorsa küçük ölçekten tamamlanır."""
    var = collections.defaultdict(set)
    for t, n, o, l in tiles:
        for i in range(t, t + n):
            z, x, y = tileid_to_zxy(i)
            if z >= 12:
                var[z].add((x, y))
    eksik = set()   # altındaki z15 karolarının tamamı pakette olmayan küçük ölçekli karolar
    for z in (12, 13, 14):
        for x, y in var[z]:
            if not all((2 * x + i, 2 * y + j) in var[z + 1] for i in (0, 1) for j in (0, 1)):
                eksik.add((z, x, y))
                a, b, c = x, y, z
                while c > 12:
                    a, b, c = a >> 1, b >> 1, c - 1
                    eksik.add((c, a, b))
    L, T, km = [], [], 0
    for t, n, o, l in tiles:
        z, x, y = tileid_to_zxy(t)
        if z < 12 or (z < 15 and (z, x, y) not in eksik):
            continue
        r = mvt.yollar(gzip.decompress(om(o, l)))
        if r is None or len(r[4]) < 2:
            continue
        k = 1 << (15 - z)
        for i in range(n):
            z, x, y = tileid_to_zxy(t + i)
            L.append(((r[3] * (4096 // r[6]) + (x * 4096, y * 4096)) * float(k), r[4].astype(np.int64)))
            T.append((np.full(len(r[5]), z, np.int8), r[5]))
    P, B = birlestir(L)
    if not T:
        return P, B, np.empty(0, np.int8), np.empty(0, np.int8), var
    return P, B, np.concatenate([a for a, _ in T]), np.concatenate([b for _, b in T]), var


def dikisler(P, B, m):
    """Görüntü mozaiğinin dikişi: aynı enlemde (ya da boylamda) km'lerce giden tam yatay/dikey parçalar yol değildir"""
    d = np.diff(P, axis=0)
    ic = np.ones(len(d), bool)
    ic[B[1:-1] - 1] = False
    L = np.hypot(d[:, 0], d[:, 1])
    kotu = np.zeros(len(d), bool)
    for e in (0, 1):
        k = ic & (np.abs(d[:, 1 - e]) < .8 * m) & (np.abs(d[:, e]) > 25 * m)
        g = np.round(P[:-1][k][:, 1 - e] / (3 * m)).astype(np.int64)
        if not len(g):
            continue
        v, i = np.unique(g, return_inverse=True)
        t = np.bincount(i, L[k]) / m
        t = t + np.concatenate([[0], np.where(np.diff(v) == 1, t[:-1], 0)]) + np.concatenate([np.where(np.diff(v) == 1, t[1:], 0), [0]])
        kotu[np.nonzero(k)[0][t[i] > 2500]] = True
    if not kotu.any():
        return P, B, None
    # kötü parçada çizgi ikiye bölünür
    bas = np.unique(np.concatenate([B, np.nonzero(kotu)[0] + 1]))
    kimin = np.searchsorted(B, bas[:-1], 'right') - 1
    return P, bas, kimin


def ag_yogunlugu(P, B, m, kutu):
    """512 m'lik gözlerde, komşularıyla ortalanmış yol sıklığı (km/km²)"""
    from scipy.ndimage import uniform_filter
    h = 512 * m
    nx, ny = int((kutu[2] - kutu[0]) / h) + 3, int((kutu[3] - kutu[1]) / h) + 3
    d = np.hypot(*np.diff(P, axis=0).T)
    d[B[1:-1] - 1] = 0
    o = (P[:-1] + P[1:]) / 2
    c = np.clip(((o[:, 1] - kutu[1]) / h).astype(int), 0, ny - 1) * nx + np.clip(((o[:, 0] - kutu[0]) / h).astype(int), 0, nx - 1)
    g = np.bincount(c, d / m, nx * ny).reshape(ny, nx) / 1000 / .512 ** 2
    g = uniform_filter(g.astype(np.float32), 3)
    return lambda x, y: g[np.clip(((y - kutu[1]) / h).astype(int), 0, ny - 1), np.clip(((x - kutu[0]) / h).astype(int), 0, nx - 1)]


def bul(r, girdi, klasor, dem=None, gunluk=print):
    """Bölgede eklenecek yollar: noktalar, başlar, kaynak (1 görüntü, 2 TomTom), sıra (0–3), paketin karoları"""
    t0 = time.time()
    h, meta, tiles, om = karolar(girdi)
    b = r['bbox']
    bP, bB, bz, bt, var = taban(om, tiles, r['cut'])
    m = 1 / (geo.METRE * math.cos(math.radians((b[1] + b[3]) / 2)))    # bir metre kaç birim
    kx = [x for x, _ in var[12]]
    ky = [y for _, y in var[12]]
    x0, y0 = min(kx), min(ky)
    alan = np.zeros((max(ky) - y0 + 3, max(kx) - x0 + 3), bool)
    for x, y in var[12]:
        alan[y - y0 + 1, x - x0 + 1] = True
    N = 8 * 4096
    kutu = (x0 * N - 500 * m, y0 * N - 500 * m, (max(kx) + 1) * N + 500 * m, (max(ky) + 1) * N + 500 * m)
    d0, d1 = geo.dereceye(np.array([kutu[0], kutu[2]]), np.array([kutu[3], kutu[1]]))
    derece = (d0[0], d1[0], d0[1], d1[1])
    # Yol ve rayın yakınındaki aday yeni yol değildir; feribot ve teleferik hattı sayılmaz
    k = bt != 2
    bP, bB, bz, bt = *sec(bP, bB, k), bz[k], bt[k]
    s15 = bz == 15
    L = geo.boylar(bP, bB, m)
    gunluk(f'  pakette {L[s15].sum() / 1000:.0f} km çizgi, toprak yol ve patika {L[s15 & (bt >= 3)].sum() / 1000:.0f} km ({time.time() - t0:.0f} sn)')
    sik = ag_yogunlugu(*sec(bP, bB, s15), m, kutu) if s15.any() else (lambda x, y: np.zeros(len(x)))

    ekP, ekU, ekK, bilgi, hamms = [], [], [], {'osm': round(L[s15 & (bt >= 3)].sum() / 1000)}, None
    for ad, enaz, kod in (('tt', 30, 2), ('meta', 45, 1), ('ms', 90, 1)):
        parca = []
        for u in KOMSU[r['country']]:
            yol = os.path.join(klasor, f'{ad}_{u}.bin')
            if os.path.exists(yol):
                parca.append(geo.kaynak(yol, derece))
        P, B = birlestir([(p, q) for p, q, _ in parca])
        D = np.concatenate([d for _, _, d in parca]) if parca else np.empty(0)
        if len(B) < 2:
            continue
        # paketin alanına hiç değmeyenler
        ic = alan[np.clip((P[:, 1] / N).astype(int) - y0 + 1, 0, alan.shape[0] - 1), np.clip((P[:, 0] / N).astype(int) - x0 + 1, 0, alan.shape[1] - 1)]
        k = np.logical_or.reduceat(ic, B[:-1])
        P, B = sec(P, B, k)
        D = D[k]
        if len(B) < 2:
            continue
        if ad == 'ms':
            hamms = geo.parcalar(P, B)[0]
        if ad == 'meta':
            P, B2, kimin = dikisler(P, B, m)
            if kimin is not None:
                D = D[kimin]
            B = B2
        # Kent içi: gönüllülerin haritası zaten tam; görüntüden çıkanlar otopark ve avlu yolu olur
        orta = P[(B[:-1] + B[1:]) // 2]
        yok = (sik(orta[:, 0], orta[:, 1]) > KENT) if ad != 'tt' else np.zeros(len(B) - 1, bool)
        S, C = geo.parcalar(bP, bB)
        G = geo.Izgara(S, m, kutu)
        n = len(B) - 1
        paylar = np.linspace(0, n, max(1, min(n, ISCI * 6)) + 1).astype(int)
        with ThreadPoolExecutor(ISCI) as ex:
            sonuc = list(ex.map(lambda q: geo.eksik(P, B, q[0], q[1], m, D1, D2, GECIS, enaz, yok, *G.d), zip(paylar[:-1], paylar[1:])))
        eP, eB = birlestir([(a, c) for a, c, _, _ in sonuc])
        if len(eB) < 2:
            continue
        eU = np.concatenate([u for _, _, u, _ in sonuc])
        kk = np.concatenate([q for _, _, _, q in sonuc])
        L0, L1 = geo.boylar(P, B, m), geo.boylar(eP, eB, m)
        bilgi[ad] = round(L1.sum() / 1000)
        gunluk(f'  {ad}: {L0.sum() / 1000:.0f} km adaydan {L1.sum() / 1000:.0f} km haritada yok ({len(eB) - 1} parça, {time.time() - t0:.0f} sn)')
        ekP.append((eP, eB)); ekU.append(eU); ekK.append(np.full(len(eB) - 1, kod, np.int8) if ad == 'tt' else np.where(D[kk] >= 0, kod if ad == 'meta' else 3, 3).astype(np.int8))
        bP, bB = birlestir([(bP, bB), (eP, eB)])
        del G, S, C
    if not ekP:
        return None
    nb = len(bB) - 1 - sum(len(x[1]) - 1 for x in ekP)
    eP, eB = birlestir(ekP)
    U, K = np.concatenate(ekU), np.concatenate(ekK)
    P, B, K, sira = ag(bP, bB, nb, eP, eB, U, K, m, kutu, gunluk, t0, dem, hamms, lambda P, B, m: suda(om, tiles, P, B, m), r['country'])
    bilgi['ek'] = round(geo.boylar(P, B, m).sum() / 1000)
    return P, B, K, sira, m, h, meta, tiles, om, bilgi


def ag(tP, tB, nb, P, B, U, K, m, kutu, gunluk, t0, dem, hamms, su=None, ulke='tr'):
    """Bulunan parçalardan bağlı bir yol ağı kurar: açık uçları yakındaki yola bağlar, kopuk kırıntıları atar,
    çizgileri birleştirip önem sırası verir, var olan yolu kestiği yerde kavşak açar"""
    # 1. Açık uçlar: 30 m içinde ileride bir yol varsa ona bağlanır
    S, C = geo.parcalar(tP, tB)               # önce OSM çizgileri (0..nb), sonra eklenenler (nb..)
    G = geo.Izgara(S, m, kutu)
    n = len(B) - 1
    P2, B2 = np.concatenate([np.empty((0, 2)), P]), B
    # uclar() kendi çizgisini C ile eler: eklenen k. çizginin numarası nb + k
    O = geo.uclar(P2, B2, C - nb, 30 * m, *G.d)
    basa, sona = {}, {}
    for k, u in zip(*np.nonzero((O[:, :, 0] >= 0) & (O[:, :, 1] > .3 * m))):
        d, yon = O[k, u, 1] / m, O[k, u, 4]
        if U[k, u] == 0 and (yon > .2 or d < 5) or U[k, u] == 1 and d < 3:
            (basa if u == 0 else sona)[k] = (O[k, u, 2], O[k, u, 3])
    L = []
    for k in range(n):
        q = P[B[k]:B[k + 1]]
        if k in basa:
            q = np.vstack([basa[k], q])
        if k in sona:
            q = np.vstack([q, sona[k]])
        L.append(q)
    B = np.concatenate([[0], np.cumsum([len(q) for q in L])])
    P = np.concatenate(L)
    # 2. Aynı uçta yalnızca iki çizgi buluşuyorsa tek çizgidir
    P, B, K = zincir(P, B, K, m)
    n = len(B) - 1
    # 3. Bağlantılar: OSM yoluna ve birbirine
    S, C = geo.parcalar(*birlestir([(tP[:tB[nb]], tB[:nb + 1]), (P, B)]))
    G = geo.Izgara(S, m, kutu)
    O = geo.uclar(P, B, C - nb, 3 * m, *G.d)
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    So, Co = geo.parcalar(tP[:tB[nb]], tB[:nb + 1])
    Go = geo.Izgara(So, m, kutu)
    Oo = geo.uclar(P, B, Co - (1 << 30), 3 * m, *Go.d)
    X = geo.kesisme(P, B, C - nb, *G.d)
    i, j = [], []
    for u in (0, 1):
        k = O[:, u, 0] >= 0
        s = C[O[k, u, 0].astype(int)] - nb
        ii = np.nonzero(k)[0]
        i.append(ii[s >= 0]); j.append(s[s >= 0])
    ks = C[X[:, 3].astype(int)] - nb
    i.append(X[ks >= 0, 0].astype(int)); j.append(ks[ks >= 0])
    osmde = (Oo[:, :, 0] >= 0).any(1)
    osmde[X[ks < 0, 0].astype(int)] = True
    i, j = np.concatenate(i).astype(int), np.concatenate(j).astype(int)
    _, bile = connected_components(coo_matrix((np.ones(len(i)), (i, j)), (n, n)), directed=False)
    L = geo.boylar(P, B, m)
    top = np.bincount(bile, L)
    bagli = np.bincount(bile, osmde) > 0
    uc = (O[:, :, 0] >= 0).sum(1)
    F = dict(L=L, top=top[bile], bagli=bagli[bile], osmde=osmde, uc=uc, K=K, oz=oz_ag(P, B, O, Oo, C, nb, m), **nitelikler(P, B, m, kutu, dem, hamms, bagli[bile]))
    F['su'] = su(P, B, m) if su else np.zeros(n)
    if os.environ.get('SAKLA'):
        np.savez(os.environ['SAKLA'], P=P, B=B, m=m, **F)
    tut, p = karar(F, ESIK.get(ulke, .6))
    # Elenen parça iki kabul edilmiş yolu birleştiriyorsa ağ kopmasın diye kalır
    kom = O[:, :, 0].astype(int)
    for _ in range(2):
        c = np.where(kom >= 0, C[np.maximum(kom, 0)] - nb, -1)
        iyi = (kom >= 0) & ((c < 0) | tut[np.maximum(c, 0)])
        ek = ~tut & iyi.all(1) & (p > .4) & (F['su'] < .35) & (F['egim'] < .2)
        if not ek.any():
            break
        tut |= ek
    # Kalanların bağlantısı yeniden: komşusu elendiği için boşta kalan kısa ada atılır
    k = tut[i] & tut[j]
    _, bile = connected_components(coo_matrix((np.ones(int(k.sum())), (i[k], j[k])), (n, n)), directed=False)
    top = np.bincount(bile, L * tut)
    tut &= (np.bincount(bile, osmde & tut) > 0)[bile] | (top[bile] > 500) | (K == 2)
    gunluk(f'  {L.sum() / 1000:.0f} km → {L[tut].sum() / 1000:.0f} km kabul; parça sayısı {n} → {tut.sum()} ({time.time() - t0:.0f} sn)')
    # 4. Önem: uzun, iki ucu bağlı ve kesin olan küçük ölçekte de görünür
    onem = L * np.where(uc == 2, 1.7, 1) * np.where((F['ms'] > .5) | (K == 2), 1.4, 1) * np.clip(p / .8, .5, 1.1)
    sira = np.select([onem >= 1800, onem >= 600], [0, 1], 2).astype(np.int8)
    # 5. Var olan yolu kestiği yerde ikiye ayrılır (rota kavşağı görsün)
    P, B, K, sira = kes(P, B, K, sira, X, C - nb, m, tut)
    return P, B, K, sira


def oz_ag(P, B, O, Oo, C, nb, m):
    """Çıkmaz uçlar art arda budanınca kaçıncı turda düştüğü (9: iki ucu da ağa bağlı kalan geçit yolu)"""
    n = len(B) - 1
    uc = np.concatenate([P[B[:-1]], P[B[1:] - 1]])
    kim = np.tile(np.arange(n), 2)
    from scipy.spatial import cKDTree
    cift = cKDTree(uc).query_pairs(1.5 * m, output_type='ndarray')
    cift = cift[kim[cift[:, 0]] != kim[cift[:, 1]]]
    s = np.where(O[:, :, 0] >= 0, C[np.maximum(O[:, :, 0], 0).astype(int)] - nb, -1).T.ravel()   # ucun değdiği çizgi
    osm = (Oo[:, :, 0] >= 0).T.ravel()
    var, tur = np.ones(n, bool), np.full(n, 9, np.int8)
    for t in range(8):
        a = osm | (s >= 0) & var[np.maximum(s, 0)]
        np.logical_or.at(a, cift[:, 0], var[kim[cift[:, 1]]])
        np.logical_or.at(a, cift[:, 1], var[kim[cift[:, 0]]])
        dus = var & ~(a[:n] & a[n:])
        if not dus.any():
            break
        tur[dus] = t
        var &= ~dus
    return tur


def suda(om, tiles, P, B, m):
    """Çizginin göl, deniz ya da ırmak yüzeyinde giden payı (z14 karosu, ~4 m)"""
    from PIL import Image, ImageDraw
    X, XB = yukseklik.ornekle(P, B, 40 * m)
    N = 2 * 4096
    tx, ty = (X[:, 0] / N).astype(np.int64), (X[:, 1] / N).astype(np.int64)
    k = ty * (1 << 20) + tx
    s = np.argsort(k, kind='stable')
    u, bas = np.unique(k[s], return_index=True)
    yer = dict(zip(u.tolist(), range(len(u))))
    bas = np.append(bas, len(s))
    out = np.zeros(len(X))
    for t, n, o, l in tiles:
        z, x, y = tileid_to_zxy(t)
        if z != 14:
            continue
        ic = [i for i in range(n) if (lambda q: q[2] * (1 << 20) + q[1])(tileid_to_zxy(t + i)) in yer] if n > 1 else ([0] if y * (1 << 20) + x in yer else [])
        if not ic:
            continue
        r = mvt.alanlar(gzip.decompress(om(o, l)))
        if r is None:
            continue
        im = Image.new('1', (512, 512))
        d = ImageDraw.Draw(im)
        for halka, dolu in r:
            d.polygon([(a / 8, b / 8) for a, b in halka], fill=dolu)
        M = np.asarray(im)
        for i in ic:
            _, x, y = tileid_to_zxy(t + i)
            j = yer[y * (1 << 20) + x]
            q = s[bas[j]:bas[j + 1]]
            out[q] = M[((X[q, 1] - y * N) / 16).astype(int).clip(0, 511), ((X[q, 0] - x * N) / 16).astype(int).clip(0, 511)]
    return np.add.reduceat(out, XB[:-1]) / np.diff(XB)


def nitelikler(P, B, m, kutu, dem, hamms, bagli):
    """Bir çizginin yol olup olmadığını ele veren ölçüler"""
    n = len(B) - 1
    N = np.zeros((n, 5)) if dem is None else yukseklik.nitelik(yukseklik.Yukseklik(dem), P, B, m)
    F = dict(egim=N[:, 0], dik=N[:, 1], dere=N[:, 2], sirt=N[:, 3], yan=N[:, 4])
    # Microsoft'un ayrı görüntüden ayrı yöntemle bulduğu yolla örtüşen pay
    F['ms'] = np.zeros(n)
    if hamms is not None and len(hamms):
        X, XB = yukseklik.ornekle(P, B, 30 * m)
        F['ms'] = np.add.reduceat(geo.yakinmi(X, 20 * m, *geo.Izgara(hamms, m, kutu).d).astype(float), XB[:-1]) / np.diff(XB)
    # Tam yatay ve tam dikey giden pay: ikisi birden varsa görüntünün kenarıdır
    d = np.abs(np.diff(P, axis=0))
    d[B[1:-1] - 1] = 0                 # çizgiden çizgiye atlayış sayılmaz
    u = np.hypot(d[:, 0], d[:, 1])
    kim = np.repeat(np.arange(n), np.diff(B))[:-1]
    top = np.bincount(kim, u, n) + 1e-9
    F['yatay'] = np.bincount(kim, u * ((d[:, 1] < .6 * m) & (d[:, 0] > 30 * m)), n) / top
    F['dikey'] = np.bincount(kim, u * ((d[:, 0] < .6 * m) & (d[:, 1] > 30 * m)), n) / top
    F['kus'] = np.hypot(*(P[B[1:] - 1] - P[B[:-1]]).T) / top
    # Yöresel ölçüler (~18 km'lik pencere, uzunluk ağırlıklı): görüntünün o yöredeki güvenilirliği
    from scipy.ndimage import uniform_filter
    h = 6000 * m
    o = P[(B[:-1] + B[1:]) // 2]
    gx, gy = ((o[:, 0] - kutu[0]) / h).astype(int), ((o[:, 1] - kutu[1]) / h).astype(int)
    ny, nx = gy.max() + 1, gx.max() + 1
    boy = top / m

    def yore(v):
        return uniform_filter(np.bincount(gy * nx + gx, v * boy, nx * ny).reshape(ny, nx), 3, mode='constant')[gy, gx]
    t = yore(np.ones(n)) + 1e-9
    aykiri = (F['egim'] > .15) | (F['dere'] > .6) & (F['ms'] < .4)
    F['gurultu'], F['yerel_ms'], F['yerel_kus'], F['yerel_bagli'] = yore(aykiri) / t, yore(F['ms']) / t, yore(F['kus']) / t, yore(bagli) / t
    F['yerel_yogunluk'] = t / 36 / 1000
    return F


# On bir yörede hava fotoğrafıyla elle denetlenen 295 yoldan öğrenilen ağırlıklar (lojistik). Bölge dışarıda bırakılarak
# sınandığında 0,6 eşiği %85 kesinlik, %82 yakalama verir; Türkiye'deki yörelerde kesinlik %87-100.
AGIRLIK = dict(boy=1.1335, bagli=.7285, uc2=.8869, ms=2.3587, egim=-8.2404, dere=-3.4243, gurultu=.5007, kus=-2.0225, tomtom=1.9557,
               yerel_ms=1.0523, yerel_yogunluk=.2724, yerel_bagli=-.1884, yerel_kus=-8.9778)
SABIT = 6.3138


def puan(F):
    """Çizginin gerçekten yol olma olasılığı"""
    x = dict(boy=np.log10(np.maximum(F['L'], 1)), bagli=F['bagli'], uc2=F['uc'] == 2, ms=F['ms'], egim=np.minimum(F['egim'], .4),
             dere=(F['dere'] > .6) * (F['ms'] < .4), gurultu=F['gurultu'], kus=F['kus'], tomtom=F['K'] == 2, yerel_ms=F['yerel_ms'],
             yerel_yogunluk=F['yerel_yogunluk'], yerel_bagli=F['yerel_bagli'], yerel_kus=F['yerel_kus'])
    return 1 / (1 + np.exp(-(SABIT + sum(AGIRLIK[k] * v for k, v in x.items()))))


def karar(F, esik=.6):
    """Haritaya girecek çizgiler ve olasılıkları"""
    p = puan(F)
    L, K, uc = F['L'], F['K'], F['uc']
    tut = (p >= esik) | (K == 2)
    # Görüntünün siyah/bulutlu parçasının kenarı: hem tam yatay hem tam dikey köşeli
    tut &= ~((np.minimum(F['yatay'], F['dikey']) > .12) & (F['yatay'] + F['dikey'] > .4))
    tut &= ~((F['yatay'] > .9) | (F['dikey'] > .9)) | (L < 400) | (K == 2)
    # Göl ve ırmak yüzeyi; taşıtın çıkamayacağı diklik (yamaçtaki sırt çizgisi, kaya oluğu)
    tut &= (F['su'] < .35) & ((F['egim'] < .2) & (F['dik'] < .3) | (K == 2))
    # Bulanık dağ görüntüsünde (öteki kaynak neredeyse hiç onaylamıyor, sırt ve dereler yol sanılmış) ağa bağlanmayan ada güvenilmez
    tut &= ~((F['yerel_ms'] < .1) & (F['gurultu'] > .06) & ~F['bagli'] & (F['ms'] < .4) & (F['top'] < 5000)) | (K == 2)
    # Tek ucu bağlı kısa çıkıntı ve hiçbir yere bağlanmayan kısa parça yol değildir
    tut &= ~((uc < 2) & (L < np.where(K == 3, 110, 60))) & ~((uc == 0) & ~F['osmde'] & (L < 250))
    return tut, p


def zincir(P, B, K, m):
    a = np.round(np.column_stack([P[B[:-1]], P[B[1:] - 1]]) / (.3 * m)).astype(np.int64)
    uc = collections.defaultdict(list)
    for k in range(len(a)):
        uc[(a[k, 0], a[k, 1])].append((k, 0))
        uc[(a[k, 2], a[k, 3])].append((k, 1))
    es = {}
    for v in uc.values():
        if len(v) == 2 and v[0][0] != v[1][0] and (K[v[0][0]] == 2) == (K[v[1][0]] == 2):
            es[v[0]], es[v[1]] = v[1], v[0]
    gor = np.zeros(len(a), bool)
    L, YK = [], []
    for k0 in range(len(a)):
        if gor[k0]:
            continue
        # zincirin başına git
        k, u = k0, 0
        while (k, u) in es:
            k, u = es[(k, u)][0], 1 - es[(k, u)][1]
            if k == k0:
                break
        bas, basu = k, u
        dizi, kk = [], []
        while True:
            gor[k] = True
            q = P[B[k]:B[k + 1]]
            q = q if u == 0 else q[::-1]
            dizi.append(q if not dizi else q[1:])
            kk.append(K[k])
            s = es.get((k, 1 - u))
            if s is None or gor[s[0]]:
                break
            k, u = s
        L.append(np.concatenate(dizi))
        YK.append(max(set(kk), key=kk.count))
    return np.concatenate(L), np.concatenate([[0], np.cumsum([len(q) for q in L])]), np.array(YK, np.int8)


def kes(P, B, K, sira, X, C, m, tut):
    yer = collections.defaultdict(list)
    for k, j, t, s in X:
        c = C[int(s)]
        if c < 0 or tut[c]:
            yer[int(k)].append((int(j), t, c < 0))
    L, YK, YS = [], [], []
    for k in range(len(B) - 1):
        if not tut[k]:
            continue
        q = P[B[k]:B[k + 1]]
        bas, once = 0, None
        for j, t, osm in sorted(yer.get(k, ())):
            j -= B[k]
            x = q[j] + (q[j + 1] - q[j]) * t
            if min(np.hypot(*(x - q[0])), np.hypot(*(x - q[-1]))) < 4 * m:
                continue
            L.append(np.vstack([[] if once is None else [once], q[bas:j + 1], [x]]) if once is not None else np.vstack([q[bas:j + 1], [x]]))
            YK.append(K[k]); YS.append(sira[k])
            once, bas = x + ((1, 1) if osm else (0, 0)), j + 1
        L.append(q[bas:] if once is None else np.vstack([[once], q[bas:]]))
        YK.append(K[k]); YS.append(sira[k])
    return np.concatenate(L), np.concatenate([[0], np.cumsum([len(q) for q in L])]), np.array(YK, np.int8), np.array(YS, np.int8)


def yaz(cikti, P, B, K, sira, m, h, meta, tiles, om, gunluk=print):
    """Yeni paket: aynı karolar, z12–15'te ek yollarla"""
    t0 = time.time()
    ek = collections.defaultdict(list)
    kod = np.where(K == 2, 2, 1)
    for z, tol, enson in ((12, 14, 0), (13, 7, 1), (14, 3.5, 2), (15, 2, 2)):
        k = sira <= enson
        if not k.any():
            continue
        q, b = sec(P, B, k)
        d = kod[k]
        bol = 1 << (15 - z)
        q, b = geo.sade(q, b, tol * m)
        q = np.round(q / bol) * bol
        S, X = geo.karola(q, b, d, 4096 * bol, 64 * bol)
        i = np.lexsort((S[:, 4], S[:, 3], S[:, 2], S[:, 0], S[:, 1]))
        S, X = S[i], X[i]
        tP, tB, g = geo.diz(S, X, 4096 * bol, bol)
        # satır gruplarının karosu ve değeri
        yeni = np.concatenate([[True], (S[1:, :3] != S[:-1, :3]).any(1)])
        kar = S[yeni][:, :3]
        bas = np.concatenate([[0], np.nonzero(np.diff(g))[0] + 1, [len(g)]])
        for a, c in zip(bas[:-1], bas[1:]):
            x, y, v = kar[g[a]]
            ek[zxy_to_tileid(z, int(x), int(y))].append((int(v), mvt.geometri(tP, tB, int(a), int(c)).tobytes()))
    n = buyu = 0
    with open(cikti, 'wb') as f:
        w = Writer(f)
        for t, tekrar, o, l in sorted(tiles):
            b = om(o, l)
            ham = None
            for i in range(t, t + tekrar):
                if i in ek:
                    ham = ham if ham is not None else gzip.decompress(b)
                    y = gzip.compress(mvt.ekle(ham, ek[i]), 9, mtime=0)
                    n += 1
                    buyu += len(y) - len(b)
                    w.write_tile(i, y)
                else:
                    w.write_tile(i, b)
        meta = dict(meta)
        meta['attribution'] = meta.get('attribution', '') + ' + Meta, Microsoft, TomTom (Overture Maps)'
        w.finalize({k: h[k] for k in ('tile_type', 'tile_compression', 'min_lon_e7', 'min_lat_e7', 'max_lon_e7', 'max_lat_e7', 'center_zoom', 'center_lon_e7', 'center_lat_e7', 'min_zoom', 'max_zoom')}, meta)
    gunluk(f'  {n} karoya yol eklendi, dosya {sum(x[3] for x in tiles) / 1e6:.1f} → {os.path.getsize(cikti) / 1e6:.1f} MB ({time.time() - t0:.0f} sn)')


def denetle(once, sonra, adet=250):
    """Üretilen paket sağlam mı: karolar aynı, öteki katmanlar ve OSM yolları değişmemiş, eklenenler okunuyor"""
    import random
    import mapbox_vector_tile as M
    a, b = (Reader(MmapSource(open(p, 'rb'))) for p in (once, sonra))
    ha, hb = a.header(), b.header()
    assert ha['addressed_tiles_count'] == hb['addressed_tiles_count'], 'karo sayısı değişti'
    _, _, tiles, _ = karolar(sonra)
    r = random.Random(7)
    ek = 0
    for t in r.sample([x[0] for x in tiles], min(adet, len(tiles))):
        z, x, y = tileid_to_zxy(t)
        p, q = (M.decode(gzip.decompress(k.get(z, x, y)), default_options={'y_coord_down': True}) for k in (a, b))
        assert set(p) <= set(q) and all(p[k] == q[k] for k in p if k != 'roads'), f'{z}/{x}/{y} katman bozuldu'
        f, g = p.get('roads', {}).get('features', []), q.get('roads', {}).get('features', [])
        assert g[:len(f)] == f, f'{z}/{x}/{y} OSM yolları değişti'
        for o in g[len(f):]:
            assert o['properties']['kind'] == 'path' and o['properties']['kind_detail'] == 'track' and o['properties']['ek'] in (1, 2)
            c = o['geometry']['coordinates']
            for l in (c if o['geometry']['type'] == 'MultiLineString' else [c]):
                assert len(l) > 1 and all(-80 <= v <= 4176 for n in l for v in n), f'{z}/{x}/{y} taşan çizgi'
                ek += 1
    print(f'  denetim tamam ({ek} ek çizgi okundu)', flush=True)


if __name__ == '__main__':
    R = {r['id']: r for r in json.load(open(os.environ.get('BOLGELER', os.path.join(ROOT, '..', 'v2', 'bolgeler.json'))))}
    pid, girdi, cikti, klasor, dem = sys.argv[1:6]
    r = R[pid]
    print(f'== {r["name"]} ({r["km2"]} km²)', flush=True)
    s = bul(r, girdi, klasor, dem, lambda x: print(x, flush=True))
    P, B, K, sira, m, h, meta, tiles, om, bilgi = s
    yaz(cikti, P, B, K, sira, m, h, meta, tiles, om)
    denetle(girdi, cikti)
    print('  bilgi', json.dumps(bilgi))
    if len(sys.argv) > 6:
        # Uygulamanın okuduğu katalog satırı: hangi katman hangi sürümün dosyası ("s") ve arazi yolu uzunlukları (km)
        info = {k: r[k] for k in ('id', 'name', 'country', 'plate', 'bbox')}
        info['v'] = 3
        info['files'] = {'harita': os.path.getsize(cikti), 'egri': int(os.environ['EGRI_BAYT']), 'dem': os.path.getsize(dem)}
        info['s'] = {'harita': 'v3', 'egri': 'v2', 'dem': 'v2'}
        info['yol'] = [bilgi['osm'], bilgi['ek']]
        json.dump(info, open(sys.argv[6], 'w'), ensure_ascii=False)
    import resource
    print(f'  bellek {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.1f} GB', flush=True)
