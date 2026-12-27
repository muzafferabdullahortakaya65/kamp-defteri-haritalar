"""Paketin yükseklik dosyasından nokta yükseklikleri (terrarium; z12, engebesiz yerde z11)"""
import io
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image
from numba import njit
from pmtiles.reader import MmapSource, Reader


@njit(cache=True, nogil=True)
def _ara(D, no, tx0, ty0, x, y, b, out):
    n = 256
    for i in range(len(x)):
        fx, fy = x[i] / b - .5, y[i] / b - .5
        ix, iy = int(np.floor(fx)), int(np.floor(fy))
        ux, uy = fx - ix, fy - iy
        t = w = 0.0
        for dy in (0, 1):
            for dx in (0, 1):
                px, py = ix + dx, iy + dy
                k = no[py // n - ty0, px // n - tx0]
                if k < 0:
                    continue
                c = (ux if dx else 1 - ux) * (uy if dy else 1 - uy)
                t += D[k, py % n, px % n] * c
                w += c
        out[i] = t / w if w > .3 else np.nan


class Yukseklik:
    def __init__(self, yol):
        self.r = Reader(MmapSource(open(yol, 'rb')))
        self.k = {}

    def karo(self, x, y):
        """z12 karosu; yoksa z11'in çeyreği büyütülür"""
        b = self.r.get(12, x, y)
        if b:
            return self.coz(b)
        b = self.r.get(11, x >> 1, y >> 1)
        if not b:
            return None
        a = self.coz(b)
        q = a[(y & 1) * 128:(y & 1) * 128 + 128, (x & 1) * 128:(x & 1) * 128 + 128]
        return np.asarray(Image.fromarray(q).resize((256, 256), Image.BILINEAR))

    @staticmethod
    def coz(b):
        a = np.asarray(Image.open(io.BytesIO(b)).convert('RGB')).astype(np.float32)
        return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768

    def oku(self, x, y, isci=2):
        """Noktaların (dünya birimi) yüksekliği, metre; bilinmiyorsa nan. 8 x 8 karoluk bloklar hâlinde okunur."""
        b = (1 << 27) / (4096 * 256)          # z12'de piksel başına birim
        bx, by = (x / b / 2048).astype(np.int64), (y / b / 2048).astype(np.int64)
        s = np.argsort(by * (1 << 20) + bx, kind='stable')
        k = (by * (1 << 20) + bx)[s]
        sin = np.concatenate([[0], np.nonzero(np.diff(k))[0] + 1, [len(k)]])
        out = np.full(len(x), np.nan)

        def blok(i):
            q = s[sin[i]:sin[i + 1]]
            X, Y = x[q], y[q]
            fx, fy = X / b / 256, Y / b / 256
            gx0, gy0 = int(fx.min()) - 1, int(fy.min()) - 1
            no = np.full((int(fy.max()) - gy0 + 2, int(fx.max()) - gx0 + 2), -1, np.int64)
            ist = np.zeros(no.shape, bool)
            for dx in (-.51 / 256, .51 / 256):
                for dy in (-.51 / 256, .51 / 256):
                    ist[(fy + dy).astype(int) - gy0, (fx + dx).astype(int) - gx0] = True
            D = []
            for j, i_ in zip(*np.nonzero(ist)):
                a = self.karo(int(i_ + gx0), int(j + gy0))
                if a is not None:
                    no[j, i_] = len(D)
                    D.append(a)
            if D:
                o = np.empty(len(q))
                _ara(np.stack(D), no, gx0, gy0, X, Y, b, o)
                out[q] = o
        with ThreadPoolExecutor(isci) as ex:
            list(ex.map(blok, range(len(sin) - 1)))
        return out


@njit(cache=True, nogil=True)
def ornekle(P, B, adim):
    """Çizgi boyunca eşit aralıklı noktalar: x, y, başlar"""
    n = 0
    say = np.empty(len(B) - 1, np.int64)
    for k in range(len(B) - 1):
        L = 0.0
        for j in range(B[k], B[k + 1] - 1):
            L += np.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1])
        say[k] = max(1, int(round(L / adim)))
        n += say[k] + 1
    X = np.empty((n, 2))
    YB = np.empty(len(B), np.int64)
    o = 0
    for k in range(len(B) - 1):
        YB[k] = o
        L = 0.0
        for j in range(B[k], B[k + 1] - 1):
            L += np.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1])
        h = L / say[k]
        j, bas = B[k], 0.0
        for i in range(say[k] + 1):
            s = i * h
            while j < B[k + 1] - 2 and s > bas + np.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1]):
                bas += np.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1])
                j += 1
            d = np.hypot(P[j + 1, 0] - P[j, 0], P[j + 1, 1] - P[j, 1])
            t = 0.0 if d == 0 else min(1.0, (s - bas) / d)
            X[o, 0], X[o, 1] = P[j, 0] + (P[j + 1, 0] - P[j, 0]) * t, P[j, 1] + (P[j + 1, 1] - P[j, 1]) * t
            o += 1
    YB[len(B) - 1] = o
    return X, YB


@njit(cache=True, nogil=True)
def egim(h, B, adim):
    """Her çizginin boyuna eğimi: ortalama ve %30'dan dik kısmın payı. Yükseklik önce ~150 m'de yumuşatılır."""
    O = np.zeros((len(B) - 1, 2))
    for k in range(len(B) - 1):
        a, z = B[k], B[k + 1]
        n = z - a
        s = np.empty(n)
        for i in range(n):
            t = w = 0.0
            for q in range(max(0, i - 2), min(n, i + 3)):
                if not np.isnan(h[a + q]):
                    t += h[a + q]
                    w += 1
            s[i] = t / w if w else np.nan
        g = d = 0.0
        m = 0
        ad = min(3, n - 1)
        for i in range(n - ad):
            if np.isnan(s[i]) or np.isnan(s[i + ad]):
                continue
            v = abs(s[i + ad] - s[i]) / (ad * adim)
            g += v
            d += v > .3
            m += 1
        if m:
            O[k, 0], O[k, 1] = g / m, d / m
    return O


@njit(cache=True, nogil=True)
def bicim(X, XB, H, Ls, Rs, adim):
    """Çizginin araziye oturuşu. H: çizgideki yükseklik; Ls, Rs: 60 m solundaki ve sağındaki.
    Dönen: dere tabanında giden pay (iki yan da yüksek), sırtta giden pay (iki yan da alçak), yanlama eğim ortancası"""
    O = np.zeros((len(XB) - 1, 3))
    for k in range(len(XB) - 1):
        v = r = n = 0
        t = 0.0
        for i in range(XB[k], XB[k + 1]):
            if np.isnan(H[i]) or np.isnan(Ls[i]) or np.isnan(Rs[i]):
                continue
            a, b = Ls[i] - H[i], Rs[i] - H[i]
            n += 1
            v += min(a, b) > 5
            r += max(a, b) < -5
            t += abs(a - b) / 120
        if n:
            O[k, 0], O[k, 1], O[k, 2] = v / n, r / n, t / n
    return O


@njit(cache=True, nogil=True)
def yanlar(X, XB, uz):
    """Örnek noktaların çizgiye dik [uz] kadar solu ve sağı"""
    A, B = np.empty_like(X), np.empty_like(X)
    for k in range(len(XB) - 1):
        for i in range(XB[k], XB[k + 1]):
            a, b = max(XB[k], i - 2), min(XB[k + 1] - 1, i + 2)
            dx, dy = X[b, 0] - X[a, 0], X[b, 1] - X[a, 1]
            u = np.hypot(dx, dy) + 1e-9
            A[i, 0], A[i, 1] = X[i, 0] + dy / u * uz, X[i, 1] - dx / u * uz
            B[i, 0], B[i, 1] = X[i, 0] - dy / u * uz, X[i, 1] + dx / u * uz
    return A, B


def nitelik(D, P, B, m):
    """(ortalama eğim, dik pay, dere payı, sırt payı, yanlama eğim) — her çizgi için"""
    X, XB = ornekle(P, B, 30 * m)
    A, C = yanlar(X, XB, 60 * m)
    H, Ls, Rs = np.split(D.oku(*np.concatenate([X, A, C]).T), 3)
    return np.hstack([egim(H, XB, 30.), bicim(X, XB, H, Ls, Rs, 30.)])
