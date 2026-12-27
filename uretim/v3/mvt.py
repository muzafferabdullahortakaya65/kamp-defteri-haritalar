"""Vektör karo (MVT) araçları: yolları hızlı okur, karoya yol ekler. Öteki katmanlara dokunmaz."""
import numpy as np
from numba import njit


@njit(cache=True)
def _varint(b, i):
    r = 0
    s = 0
    while True:
        c = int(b[i])
        i += 1
        r |= (c & 127) << s
        if c < 128:
            return r, i
        s += 7


@njit(cache=True)
def _atla(b, i, t):
    """Alanı geç (t: alan etiketi)"""
    w = t & 7
    if w == 0:
        _, i = _varint(b, i)
    elif w == 1:
        i += 8
    elif w == 2:
        n, i = _varint(b, i)
        i += n
    elif w == 5:
        i += 4
    return i


@njit(cache=True)
def katman(b, ad):
    """Adı [ad] olan katman: (etiketin yeri, gövdenin başı, sonu); yoksa (-1, -1, -1)"""
    i, n = 0, len(b)
    while i < n:
        bas = i
        t, i = _varint(b, i)
        if t != 26:
            i = _atla(b, i, t)
            continue
        l, i = _varint(b, i)
        e, j = i + l, i
        while j < e:
            q, j = _varint(b, j)
            if q == 10:
                m, j = _varint(b, j)
                if m == len(ad):
                    ayni = True
                    for k in range(m):
                        if b[j + k] != ad[k]:
                            ayni = False
                            break
                    if ayni:
                        return bas, i, e
                break
            j = _atla(b, j, q)
        i = e
    return -1, -1, -1


@njit(cache=True)
def _esit(b, i, n, s):
    if n != len(s):
        return False
    for k in range(n):
        if b[i + k] != s[k]:
            return False
    return True


_KIND = np.frombuffer(b'kind', np.uint8)
_DETAY = np.frombuffer(b'kind_detail', np.uint8)
_ADLAR = [np.frombuffer(s, np.uint8) for s in (b'rail', b'ferry', b'aeroway', b'aerialway', b'path', b'track')]


@njit(cache=True)
def _yollar(b, s, e, KIND, DETAY, rail, ferry, aeroway, aerialway, path, track):
    """Katmandaki çizgiler: noktalar, çizgi başları, tür (0 yol, 1 ray, 2 öteki, 3 patika, 4 toprak yol), uzantı, anahtar ve değer sayısı"""
    nk = nv = 0
    extent = 4096
    kk = kd = -1
    # değer başına kısa kod: 1 rail, 2 ferry/aeroway/aerialway, 3 path, 4 track
    kod = np.zeros((e - s) // 2 + 2, np.int8)
    i = s
    nf = 0
    while i < e:
        t, i = _varint(b, i)
        if t == 26:
            l, i = _varint(b, i)
            if _esit(b, i, l, KIND):
                kk = nk
            elif _esit(b, i, l, DETAY):
                kd = nk
            nk += 1
            i += l
        elif t == 34:
            l, i = _varint(b, i)
            if l > 2 and b[i] == 10:
                m, j = _varint(b, i + 1)
                if _esit(b, j, m, rail):
                    kod[nv] = 1
                elif _esit(b, j, m, ferry) or _esit(b, j, m, aeroway) or _esit(b, j, m, aerialway):
                    kod[nv] = 2
                elif _esit(b, j, m, path):
                    kod[nv] = 3
                elif _esit(b, j, m, track):
                    kod[nv] = 4
            nv += 1
            i += l
        elif t == 40:
            extent, i = _varint(b, i)
        else:
            if t == 18:
                nf += 1
            i = _atla(b, i, t)
    P = np.empty(((e - s) // 2 + 2, 2), np.int32)
    B = np.empty((e - s) // 3 + 2, np.int32)
    T = np.empty((e - s) // 3 + 2, np.int8)
    np_ = nl = 0
    i = s
    while i < e:
        t, i = _varint(b, i)
        if t != 18:
            i = _atla(b, i, t)
            continue
        l, i = _varint(b, i)
        fe = i + l
        tur = 0
        geo0 = geo1 = 0
        gt = 0
        while i < fe:
            q, i = _varint(b, i)
            if q == 18:
                m, i = _varint(b, i)
                j = i
                while j < i + m:
                    a, j = _varint(b, j)
                    v, j = _varint(b, j)
                    if a == kk and kod[v] and tur != 4:
                        tur = kod[v]
                    if a == kd and kod[v] == 4:
                        tur = 4
                i += m
            elif q == 24:
                gt, i = _varint(b, i)
            elif q == 34:
                m, i = _varint(b, i)
                geo0, geo1 = i, i + m
                i += m
            else:
                i = _atla(b, i, q)
        if gt != 2:
            continue
        x = y = 0
        j = geo0
        while j < geo1:
            c, j = _varint(b, j)
            op, n = c & 7, c >> 3
            if op == 7:
                continue
            for _ in range(n):
                dx, j = _varint(b, j)
                dy, j = _varint(b, j)
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                if op == 1:
                    B[nl] = np_
                    T[nl] = tur
                    nl += 1
                P[np_, 0] = x
                P[np_, 1] = y
                np_ += 1
    B[nl] = np_
    return P[:np_].copy(), B[:nl + 1].copy(), T[:nl].copy(), extent, nk, nv


ROADS = np.frombuffer(b'roads', np.uint8)


def yollar(ham):
    """Açılmış karodaki yol çizgileri; katman yoksa None"""
    b = np.frombuffer(ham, np.uint8)
    t, s, e = katman(b, ROADS)
    if t < 0:
        return None
    return (t, s, e) + _yollar(b, s, e, _KIND, _DETAY, *_ADLAR)


def _v(n):
    o = bytearray()
    while n > 127:
        o.append(n & 127 | 128)
        n >>= 7
    o.append(n)
    return bytes(o)


def _alan(etiket, govde):
    return _v(etiket) + _v(len(govde)) + govde


@njit(cache=True)
def _yaz(b, i, n):
    while n > 127:
        b[i] = n & 127 | 128
        n >>= 7
        i += 1
    b[i] = n
    return i + 1


@njit(cache=True)
def geometri(P, B, a, z):
    """B[a..z] çizgilerinin (tam sayı noktalar) MVT geometrisi, baytlar"""
    n = B[z] - B[a]
    o = np.empty(int(n) * 10 + (z - a) * 12 + 16, np.uint8)
    i = 0
    px = py = 0
    for k in range(a, z):
        s, e = B[k], B[k + 1]
        i = _yaz(o, i, 9)
        for j in range(s, e):
            if j == s + 1:
                i = _yaz(o, i, ((e - s - 1) << 3) | 2)
            dx, dy = int(P[j, 0]) - px, int(P[j, 1]) - py
            px, py = int(P[j, 0]), int(P[j, 1])
            i = _yaz(o, i, (dx << 1) ^ (dx >> 63))
            i = _yaz(o, i, (dy << 1) ^ (dy >> 63))
    return o[:i].copy()


def ekle(ham, gruplar, okunan=None):
    """Karonun roads katmanına çizgi ekler. gruplar: [(ek değeri, geometri baytları)].
    Katman mesajının sonuna alan eklemek yeterlidir: var olan yollar bayt bayt aynı kalır."""
    r = okunan if okunan is not None else yollar(ham)
    if r is None:
        nk = nv = 0
        once, govde, sonra = ham, _alan(10, b'roads') + _v(40) + _v(4096) + _v(120) + _v(2), b''
    else:
        t, s, e, _, _, _, ext, nk, nv = r
        assert ext == 4096
        once, govde, sonra = ham[:t], ham[s:e], ham[e:]
    ek = _alan(26, b'kind') + _alan(26, b'kind_detail') + _alan(26, b'ek')
    ek += _alan(34, _alan(10, b'path')) + _alan(34, _alan(10, b'track'))
    for j, (d, _) in enumerate(gruplar):
        ek += _alan(34, _v(40) + _v(d))  # uint_value
    for j, (_, g) in enumerate(gruplar):
        etiketler = _v(nk) + _v(nv) + _v(nk + 1) + _v(nv + 1) + _v(nk + 2) + _v(nv + 2 + j)
        ek += _alan(18, _alan(18, etiketler) + _v(24) + _v(2) + _alan(34, bytes(g)))
    return once + _alan(26, govde + ek) + sonra


WATER = np.frombuffer(b'water', np.uint8)


@njit(cache=True)
def _alanlar(b, s, e):
    """Katmandaki alanların halkaları: noktalar, başlar"""
    P = np.empty(((e - s) // 2 + 2, 2), np.int32)
    B = np.empty((e - s) // 6 + 2, np.int32)
    np_ = nl = 0
    i = s
    while i < e:
        t, i = _varint(b, i)
        if t != 18:
            i = _atla(b, i, t)
            continue
        l, i = _varint(b, i)
        fe = i + l
        geo0 = geo1 = gt = 0
        while i < fe:
            q, i = _varint(b, i)
            if q == 24:
                gt, i = _varint(b, i)
            elif q == 34:
                m, i = _varint(b, i)
                geo0, geo1 = i, i + m
                i += m
            else:
                i = _atla(b, i, q)
        if gt != 3:
            continue
        x = y = 0
        j = geo0
        while j < geo1:
            c, j = _varint(b, j)
            op, n = c & 7, c >> 3
            if op == 7:
                continue
            for _ in range(n):
                dx, j = _varint(b, j)
                dy, j = _varint(b, j)
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                if op == 1:
                    B[nl] = np_
                    nl += 1
                P[np_, 0] = x
                P[np_, 1] = y
                np_ += 1
    B[nl] = np_
    return P[:np_].copy(), B[:nl + 1].copy()


def alanlar(ham):
    """Su alanlarının halkaları: [(noktalar, 1 dış / 0 delik)]; yoksa None"""
    b = np.frombuffer(ham, np.uint8)
    t, s, e = katman(b, WATER)
    if t < 0:
        return None
    P, B = _alanlar(b, s, e)
    if len(B) < 2:
        return None
    out = []
    for k in range(len(B) - 1):
        q = P[B[k]:B[k + 1]]
        if len(q) < 3:
            continue
        x, y = q[:, 0].astype(np.int64), q[:, 1].astype(np.int64)
        alan = np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))
        out.append((q.tolist(), 1 if alan > 0 else 0))     # y aşağı: dış halka saat yönünde, alanı artı
    return out
