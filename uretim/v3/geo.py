"""Haritada (OSM'de) olmayan yolları bulan geometri işleri. Birim: dünya tam sayı ızgarası (z15 karosu x 4096)."""
import math, os
import numpy as np
from numba import njit

W = 1 << 27                       # dünyanın genişliği (birim)
METRE = 40075016.686 / W          # ekvatorda bir birim, metre
HUCRE = 64.0                      # yakınlık ızgarasının gözü (m)


def birime(lng, lat):
    lat = np.radians(lat)
    return (lng + 180) / 360 * W, (1 - np.arcsinh(np.tan(lat)) / math.pi) / 2 * W


def dereceye(x, y):
    return x / W * 360 - 180, np.degrees(np.arctan(np.sinh(math.pi * (1 - 2 * y / W))))


# ------------------------------------------------------------ kaynak dosyaları (u16 nokta sayısı, f32 değer, i32 x 2 mikro derece)

@njit(cache=True)
def _say(d):
    i = n = p = 0
    while i < len(d):
        k = int(d[i]) | int(d[i + 1]) << 8
        n += 1
        p += k
        i += 6 + 8 * k
    return n


@njit(cache=True)
def _i32(d, i):
    v = int(d[i]) | int(d[i + 1]) << 8 | int(d[i + 2]) << 16 | int(d[i + 3]) << 24
    return v - (1 << 32) if v >= 1 << 31 else v


@njit(cache=True)
def _sec(d, n, x0, y0, x1, y1):
    """Kutuya değen çizgilerin yeri ve nokta sayısı"""
    yer = np.empty(n, np.int64)
    say = np.empty(n, np.int32)
    m = i = 0
    while i < len(d):
        k = int(d[i]) | int(d[i + 1]) << 8
        a0 = b0 = 1 << 31
        a1 = b1 = -(1 << 31)
        for j in range(k):
            x, y = _i32(d, i + 6 + 8 * j), _i32(d, i + 10 + 8 * j)
            a0, a1, b0, b1 = min(a0, x), max(a1, x), min(b0, y), max(b1, y)
        if k > 1 and a1 >= x0 and a0 <= x1 and b1 >= y0 and b0 <= y1:
            yer[m] = i
            say[m] = k
            m += 1
        i += 6 + 8 * k
    return yer[:m], say[:m]


def kaynak(yol, kutu):
    """Dosyadan kutuya (batı, güney, doğu, kuzey) değen çizgiler: noktalar (birim), çizgi başları, değer"""
    if os.path.getsize(yol) == 0:
        return np.empty((0, 2)), np.zeros(1, np.int64), np.empty(0, np.float32)
    d = np.memmap(yol, np.uint8, 'r')
    yer, say = _sec(d, _say(d), *[int(v * 1e6) for v in kutu])
    B = np.concatenate([[0], np.cumsum(say, dtype=np.int64)])
    P = np.empty((B[-1], 2), np.int32)
    D = np.empty(len(yer), np.float32)
    _kopya(d, yer, B, P, D)
    x, y = birime(P[:, 0] / 1e6, P[:, 1] / 1e6)
    return np.column_stack([x, y]), B, D


@njit(cache=True)
def _kopya(d, yer, B, P, D):
    t = np.empty(4, np.uint8)
    for k in range(len(yer)):
        i = yer[k]
        t[:] = d[i + 2:i + 6]
        D[k] = t.view(np.float32)[0]
        for j in range(B[k + 1] - B[k]):
            P[B[k] + j, 0] = _i32(d, i + 6 + 8 * j)
            P[B[k] + j, 1] = _i32(d, i + 10 + 8 * j)


# ------------------------------------------------------------ yakınlık ızgarası

@njit(cache=True)
def parcalar(P, B):
    """Çizgileri parçalara ayırır: uçlar ve hangi çizgiden olduğu"""
    n = len(P) - (len(B) - 1)
    S = np.empty((n, 4))
    C = np.empty(n, np.int32)
    m = 0
    for k in range(len(B) - 1):
        for j in range(B[k], B[k + 1] - 1):
            if P[j, 0] == P[j + 1, 0] and P[j, 1] == P[j + 1, 1]:
                continue
            S[m, 0], S[m, 1], S[m, 2], S[m, 3] = P[j, 0], P[j, 1], P[j + 1, 0], P[j + 1, 1]
            C[m] = k
            m += 1
    return S[:m].copy(), C[:m].copy()


@njit(cache=True)
def _gozler(S, h, ox, oy, nx, ny, bas, liste, yaz):
    """Her parçanın geçtiği gözler; yaz=False iken yalnızca sayar"""
    for s in range(len(S)):
        x0, y0, x1, y1 = S[s, 0], S[s, 1], S[s, 2], S[s, 3]
        n = int(max(abs(x1 - x0), abs(y1 - y0)) / (h / 3)) + 1
        son = -1
        for i in range(n + 1):
            t = i / n
            gx, gy = int((x0 + (x1 - x0) * t - ox) / h), int((y0 + (y1 - y0) * t - oy) / h)
            if gx < 0 or gy < 0 or gx >= nx or gy >= ny:
                continue
            c = gy * nx + gx
            if c == son:
                continue
            son = c
            if yaz:
                bas[c] -= 1
                liste[bas[c]] = s
            else:
                bas[c] += 1


class Izgara:
    """Parçaların en yakınını hızlı bulur. S: (n, 4) uçlar; m: bir metrenin birim karşılığı"""

    def __init__(self, S, m, kutu):
        self.h = HUCRE * m
        self.ox, self.oy = kutu[0] - 2 * self.h, kutu[1] - 2 * self.h
        self.nx, self.ny = int((kutu[2] - self.ox) / self.h) + 3, int((kutu[3] - self.oy) / self.h) + 3
        bas = np.zeros(self.nx * self.ny + 1, np.int32)
        bos = np.empty(0, np.int32)
        _gozler(S, self.h, self.ox, self.oy, self.nx, self.ny, bas, bos, False)
        np.cumsum(bas, out=bas)
        self.liste = np.empty(bas[-1], np.int32)
        _gozler(S, self.h, self.ox, self.oy, self.nx, self.ny, bas, self.liste, True)
        self.bas, self.S = bas, S

    @property
    def d(self):
        return self.S, self.bas, self.liste, self.h, self.ox, self.oy, self.nx, self.ny


@njit(cache=True, nogil=True)
def enyakin(px, py, R, haric, C, S, bas, liste, h, ox, oy, nx, ny):
    """(parça, uzaklık, parça üstündeki yer x, y); R içinde yoksa parça -1. haric: sayılmayacak çizgi"""
    gx, gy = int((px - ox) / h), int((py - oy) / h)
    en, es, ex, ey = R * R, -1, 0.0, 0.0
    for cy in range(max(0, gy - 1), min(ny, gy + 2)):
        for cx in range(max(0, gx - 1), min(nx, gx + 2)):
            c = cy * nx + cx
            for q in range(bas[c], bas[c + 1]):
                s = liste[q]
                if haric >= 0 and C[s] == haric:
                    continue
                x0, y0 = S[s, 0], S[s, 1]
                dx, dy = S[s, 2] - x0, S[s, 3] - y0
                t = ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy)
                t = min(1.0, max(0.0, t))
                qx, qy = x0 + dx * t, y0 + dy * t
                u = (px - qx) ** 2 + (py - qy) ** 2
                if u < en:
                    en, es, ex, ey = u, s, qx, qy
    return es, math.sqrt(en), ex, ey


@njit(cache=True, nogil=True)
def yakinmi(X, R, S, bas, liste, h, ox, oy, nx, ny):
    """Noktaların R yakınında parça var mı"""
    O = np.zeros(len(X), np.bool_)
    for i in range(len(X)):
        O[i] = enyakin(X[i, 0], X[i, 1], R, -1, bas, S, bas, liste, h, ox, oy, nx, ny)[0] >= 0
    return O


# ------------------------------------------------------------ haritada olmayan kısımlar

@njit(cache=True, nogil=True)
def eksik(P, B, a, z, m, D1, D2, GECIS, ENAZ, YOK, S, bas, liste, h, ox, oy, nx, ny):
    """Aday çizgilerin [a, z) haritadaki yollardan uzak kalan kısımları.
    m: metre başına birim; D1: bu kadar yakınsa aynı yol; D2: buraya kadar paralel gidiyorsa yine aynı yol;
    GECIS: bundan kısa yakınlık yolu kesip geçmektir; ENAZ: en kısa kısım (m).
    Dönen: noktalar, başlar, uç durumu (0 açık uç, 1 var olan yola bağlı) ikilisi, adayın sırası"""
    adim = 8.0 * m
    pay = 0
    for k in range(a, z):
        for j in range(B[k], B[k + 1] - 1):
            pay += 6
    OP = np.empty((pay + 64 * (z - a) + 16, 2))
    OB = np.empty(8 * (z - a) + pay // 6 + 8, np.int64)
    OU = np.empty((len(OB), 2), np.int8)
    OK = np.empty(len(OB), np.int32)
    no = nl = 0
    OB[0] = 0
    kap = 1024
    sx, sy, sl, sd, sc = np.empty(kap), np.empty(kap), np.empty(kap), np.empty(kap), np.empty(kap)
    qx, qy = np.empty(kap), np.empty(kap)
    sv = np.empty(kap, np.int8)
    for k in range(a, z):
        if YOK[k]:
            continue
        # örnekler
        n = 0
        L = 0.0
        for j in range(B[k], B[k + 1]):
            if j > B[k]:
                x0, y0, x1, y1 = P[j - 1, 0], P[j - 1, 1], P[j, 0], P[j, 1]
                u = math.hypot(x1 - x0, y1 - y0)
                if u < .5:
                    continue
                p = int(u / adim) + 1
            else:
                p = 1
                x0 = x1 = P[j, 0]
                y0 = y1 = P[j, 1]
                u = 0.0
            if n + p >= kap:
                kap = max(kap * 2, n + p + 1024)
                sx, sy, sl, sd, sc = _buyut(sx, kap), _buyut(sy, kap), _buyut(sl, kap), _buyut(sd, kap), _buyut(sc, kap)
                qx, qy = _buyut(qx, kap), _buyut(qy, kap)
                yeni = np.empty(kap, np.int8)
                yeni[:n] = sv[:n]
                sv = yeni
            for i in range(1, p + 1):
                t = i / p
                sx[n], sy[n], sl[n], sv[n] = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, (L + u * t) / m, i == p
                n += 1
            L += u
        if n < 2:
            continue
        uzak = False
        for i in range(n):
            s, d, ex, ey = enyakin(sx[i], sy[i], D2 * m, -1, bas, S, bas, liste, h, ox, oy, nx, ny)
            if s < 0:
                sd[i], sc[i] = 1e9, 0.0
            else:
                sd[i], qx[i], qy[i] = d / m, ex, ey
                i0, i1 = max(0, i - 1), min(n - 1, i + 1)
                vx, vy, tx, ty = sx[i1] - sx[i0], sy[i1] - sy[i0], S[s, 2] - S[s, 0], S[s, 3] - S[s, 1]
                sc[i] = abs(vx * tx + vy * ty) / (math.hypot(vx, vy) * math.hypot(tx, ty) + 1e-9)
            if sd[i] > D1:
                uzak = True
        if not uzak:
            continue
        i = 0
        while i < n:
            if sd[i] <= D1:
                i += 1
                continue
            # uzak koşu [i, j]; kısa yakınlıklar (yolu kesip geçme) içinde sayılır
            j = i
            while True:
                while j + 1 < n and sd[j + 1] > D1:
                    j += 1
                q = j + 1
                while q < n and sd[q] <= D1:
                    q += 1
                if q < n and sl[q] - sl[j] < GECIS:
                    j = q
                else:
                    break
            pr = say = 0
            for q in range(i, j + 1):
                if sd[q] > D1:
                    say += 1
                    if sd[q] <= D2 and sc[q] > .88:
                        pr += 1
            if sl[j] - sl[i] >= ENAZ and pr < .8 * say:
                # baş taraf
                bi, bagb = i, 0
                if i > 0:
                    k0 = i - 1
                    while k0 > 0 and sd[k0 - 1] <= D1:
                        k0 -= 1
                    if k0 == 0 and sl[i] <= 55:
                        bi = 0
                    else:
                        bi = i - 1
                        q = i - 1
                        while q >= k0 and sl[i] - sl[q] <= 35:
                            if sd[q] < sd[bi]:
                                bi = q
                            q -= 1
                    bagb = 1
                si, bags = j, 0
                if j < n - 1:
                    k1 = j + 1
                    while k1 < n - 1 and sd[k1 + 1] <= D1:
                        k1 += 1
                    if k1 == n - 1 and sl[n - 1] - sl[j] <= 55:
                        si = n - 1
                    else:
                        si = j + 1
                        q = j + 1
                        while q <= k1 and sl[q] - sl[j] <= 35:
                            if sd[q] < sd[si]:
                                si = q
                            q += 1
                    bags = 1
                if no + si - bi + 8 > len(OP):
                    OP = _buyut2(OP, max(2 * len(OP), no + si - bi + 1024))
                if nl + 2 > len(OB):
                    OB = _uz(OB)
                    OU = _uz2(OU)
                    OK = _uz(OK)
                if bagb and sd[bi] > .3:
                    OP[no, 0], OP[no, 1] = qx[bi], qy[bi]
                    no += 1
                for q in range(bi, si + 1):
                    if sv[q] or q == bi or q == si:
                        OP[no, 0], OP[no, 1] = sx[q], sy[q]
                        no += 1
                if bags and sd[si] > .3:
                    OP[no, 0], OP[no, 1] = qx[si], qy[si]
                    no += 1
                OU[nl, 0], OU[nl, 1], OK[nl] = bagb, bags, k
                nl += 1
                OB[nl] = no
            i = j + 1
    return OP[:no].copy(), OB[:nl + 1].copy(), OU[:nl].copy(), OK[:nl].copy()


@njit(cache=True, nogil=True)
def _buyut(a, n):
    b = np.empty(n)
    b[:len(a)] = a
    return b


@njit(cache=True, nogil=True)
def _buyut2(a, n):
    b = np.empty((n, 2))
    b[:len(a)] = a
    return b


@njit(cache=True, nogil=True)
def _uz(a):
    b = np.empty(2 * len(a), a.dtype)
    b[:len(a)] = a
    return b


@njit(cache=True, nogil=True)
def _uz2(a):
    b = np.empty((2 * len(a), 2), a.dtype)
    b[:len(a)] = a
    return b


# ------------------------------------------------------------ uçlar, kesişmeler, sadeleştirme

@njit(cache=True)
def uclar(P, B, C, R, S, bas, liste, h, ox, oy, nx, ny):
    """Her çizginin iki ucu için (kendisi dışında) en yakın parça: (çizgi, uç) → parça, uzaklık, x, y, yönün kosinüsü"""
    n = len(B) - 1
    O = np.empty((n, 2, 5))
    for k in range(n):
        for u in range(2):
            i = B[k] if u == 0 else B[k + 1] - 1
            px, py = P[i, 0], P[i, 1]
            s, d, ex, ey = enyakin(px, py, R, k, C, S, bas, liste, h, ox, oy, nx, ny)
            # çizginin ucundan ileri doğru yön (son ~20 m)
            j, g = i, 1 if u == 0 else -1
            while B[k] <= j + g < B[k + 1] and math.hypot(P[j, 0] - px, P[j, 1] - py) < 60:
                j += g
            vx, vy, tx, ty = px - P[j, 0], py - P[j, 1], ex - px, ey - py
            O[k, u, 0], O[k, u, 1], O[k, u, 2], O[k, u, 3] = s, d, ex, ey
            O[k, u, 4] = (vx * tx + vy * ty) / (math.hypot(vx, vy) * math.hypot(tx, ty) + 1e-9)
    return O


@njit(cache=True)
def kesisme(P, B, C, S, bas, liste, h, ox, oy, nx, ny):
    """Çizgilerin öteki çizgileri kesip geçtiği yerler: (çizgi, parçanın ilk noktası, parçadaki oran, kesilen parça)"""
    O = np.empty((1024, 4))
    n = 0
    for k in range(len(B) - 1):
        for j in range(B[k], B[k + 1] - 1):
            x0, y0, x1, y1 = P[j, 0], P[j, 1], P[j + 1, 0], P[j + 1, 1]
            dx, dy = x1 - x0, y1 - y0
            if dx == 0 and dy == 0:
                continue
            a0, a1 = int((min(x0, x1) - ox) / h), int((max(x0, x1) - ox) / h)
            b0, b1 = int((min(y0, y1) - oy) / h), int((max(y0, y1) - oy) / h)
            ilk = n
            for cy in range(max(0, b0), min(ny, b1 + 1)):
                for cx in range(max(0, a0), min(nx, a1 + 1)):
                    c = cy * nx + cx
                    for q in range(bas[c], bas[c + 1]):
                        s = liste[q]
                        if C[s] == k:
                            continue
                        ex, ey = S[s, 2] - S[s, 0], S[s, 3] - S[s, 1]
                        w = dx * ey - dy * ex
                        if w == 0:
                            continue
                        t = ((S[s, 0] - x0) * ey - (S[s, 1] - y0) * ex) / w
                        v = ((S[s, 0] - x0) * dy - (S[s, 1] - y0) * dx) / w
                        if not (0 <= t <= 1 and 0 <= v <= 1):
                            continue
                        tekrar = False
                        for r in range(ilk, n):
                            if abs(O[r, 2] - t) * math.hypot(dx, dy) < 2:
                                tekrar = True
                                break
                        if tekrar:
                            continue
                        if n == len(O):
                            Y = np.empty((2 * n, 4))
                            Y[:n] = O
                            O = Y
                        O[n, 0], O[n, 1], O[n, 2], O[n, 3] = k, j, t, s
                        n += 1
    return O[:n].copy()


@njit(cache=True, nogil=True)
def sade(P, B, tol):
    """Douglas-Peucker: tutulan noktalar ve yeni başlar"""
    tut = np.zeros(len(P), np.bool_)
    yigin = np.empty((256, 2), np.int64)
    t2 = tol * tol
    for k in range(len(B) - 1):
        a, z = B[k], B[k + 1] - 1
        if z < a:
            continue
        tut[a] = tut[z] = True
        yigin[0, 0], yigin[0, 1] = a, z
        n = 1
        while n:
            n -= 1
            a, z = yigin[n, 0], yigin[n, 1]
            if z - a < 2:
                continue
            x0, y0 = P[a, 0], P[a, 1]
            dx, dy = P[z, 0] - x0, P[z, 1] - y0
            uu = dx * dx + dy * dy
            en, ei = t2, -1
            for i in range(a + 1, z):
                px, py = P[i, 0] - x0, P[i, 1] - y0
                t = 0.0 if uu == 0 else min(1.0, max(0.0, (px * dx + py * dy) / uu))
                d = (px - dx * t) ** 2 + (py - dy * t) ** 2
                if d > en:
                    en, ei = d, i
            if ei < 0:
                continue
            tut[ei] = True
            if n + 2 > len(yigin):
                Y = np.empty((2 * len(yigin), 2), np.int64)
                Y[:n] = yigin[:n]
                yigin = Y
            yigin[n, 0], yigin[n, 1] = a, ei
            yigin[n + 1, 0], yigin[n + 1, 1] = ei, z
            n += 2
    YB = np.empty(len(B), np.int64)
    m = 0
    for k in range(len(B) - 1):
        YB[k] = m
        for i in range(B[k], B[k + 1]):
            if tut[i]:
                m += 1
    YB[len(B) - 1] = m
    return P[tut], YB


@njit(cache=True)
def boylar(P, B, m):
    """Çizgi boyları (metre)"""
    L = np.zeros(len(B) - 1)
    for k in range(len(B) - 1):
        for j in range(B[k], B[k + 1] - 1):
            L[k] += math.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1])
    return L / m


# ------------------------------------------------------------ karolara bölme

@njit(cache=True)
def _kirp(x0, y0, x1, y1, a, b, c, d):
    """Parçanın kutu içinde kalan kısmı (Liang-Barsky): t0, t1; dışarıdaysa t0 > t1"""
    t0, t1 = 0.0, 1.0
    dx, dy = x1 - x0, y1 - y0
    for p, q in ((-dx, x0 - a), (dx, c - x0), (-dy, y0 - b), (dy, d - y0)):
        if p == 0:
            if q < 0:
                return 1.0, 0.0
        else:
            r = q / p
            if p < 0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
    return t0, t1


@njit(cache=True)
def karola(P, B, D, n, tampon):
    """Çizgileri n birimlik karolara böler (tamponla). Dönen satırlar: karo x, karo y, değer, çizgi, parça, x0, y0, x1, y1"""
    kap = 2 * len(P) + 64
    K = np.empty((kap, 5), np.int32)
    X = np.empty((kap, 4))
    o = 0
    for k in range(len(B) - 1):
        for j in range(B[k], B[k + 1] - 1):
            x0, y0, x1, y1 = P[j, 0], P[j, 1], P[j + 1, 0], P[j + 1, 1]
            for ty in range(int(math.floor((min(y0, y1) - tampon) / n)), int(math.floor((max(y0, y1) + tampon) / n)) + 1):
                for tx in range(int(math.floor((min(x0, x1) - tampon) / n)), int(math.floor((max(x0, x1) + tampon) / n)) + 1):
                    t0, t1 = _kirp(x0, y0, x1, y1, tx * n - tampon, ty * n - tampon, (tx + 1) * n + tampon, (ty + 1) * n + tampon)
                    if t0 > t1:
                        continue
                    if o == kap:
                        kap *= 2
                        K2, X2 = np.empty((kap, 5), np.int32), np.empty((kap, 4))
                        K2[:o], X2[:o] = K[:o], X[:o]
                        K, X = K2, X2
                    K[o, 0], K[o, 1], K[o, 2], K[o, 3], K[o, 4] = tx, ty, D[k], k, j
                    X[o, 0], X[o, 1] = (x0, y0) if t0 == 0 else (x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0)
                    X[o, 2], X[o, 3] = (x1, y1) if t1 == 1 else (x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1)
                    o += 1
    return K[:o].copy(), X[:o].copy()


@njit(cache=True)
def diz(K, X, n, bol):
    """Sıralı satırlardan karo içi tam sayı çizgiler: noktalar, çizgi başları, çizginin satır grubu (karo+değer)"""
    P = np.empty((2 * len(K), 2), np.int32)
    B = np.empty(len(K) + 1, np.int64)
    G = np.empty(len(K), np.int64)
    p = b = g = 0
    for i in range(len(K)):
        ayni = i > 0 and K[i, 0] == K[i - 1, 0] and K[i, 1] == K[i - 1, 1] and K[i, 2] == K[i - 1, 2]
        if i > 0 and not ayni:
            g += 1
        ox, oy = K[i, 0] * n, K[i, 1] * n
        ax, ay = int(round((X[i, 0] - ox) / bol)), int(round((X[i, 1] - oy) / bol))
        cx, cy = int(round((X[i, 2] - ox) / bol)), int(round((X[i, 3] - oy) / bol))
        surer = ayni and K[i, 3] == K[i - 1, 3] and K[i, 4] == K[i - 1, 4] + 1 and X[i, 0] == X[i - 1, 2] and X[i, 1] == X[i - 1, 3]
        if not surer:
            if b > 0 and p - B[b - 1] < 2:  # tek noktaya düşen çizgi atılır
                p = B[b - 1]
                b -= 1
            B[b] = p
            G[b] = g
            b += 1
            P[p, 0], P[p, 1] = ax, ay
            p += 1
        if cx != P[p - 1, 0] or cy != P[p - 1, 1]:
            P[p, 0], P[p, 1] = cx, cy
            p += 1
    if b > 0 and p - B[b - 1] < 2:
        p = B[b - 1]
        b -= 1
    B[b] = p
    return P[:p].copy(), B[:b + 1].copy(), G[:b].copy()
