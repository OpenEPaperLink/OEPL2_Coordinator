# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Dithering to a tag's palette (BW, BWR, BWY, BWRY, or whatever colours the tag reports), in pure Python.

- Gamut mapping first: every source colour is moved to the nearest colour the inks can mix (the convex hull of the
  palette in linear RGB, measured in a luminance-weighted opponent space so brightness is kept before hue). Orange
  on a BWY panel becomes a dark yellow, blue on BWR a dark grey. Without it, out-of-gamut colours feed error that
  can never be paid back and smears into worms and speckles.
- Error diffusion runs in linear light (so the local average of the dots matches the picture's brightness), with
  errors clamped: each pixel plus its incoming error is limited to the displayable range before choosing, so errors
  can't pile up into streaks.
- The nearest colour is chosen by perceptual distance (CIELAB, ΔE76) plus an accent penalty: a chromatic ink (red,
  yellow) costs extra unless the *original* pixel has chroma in that ink's direction. That keeps yellow/red dots out
  of neutral and dark areas (no speckled yellow in the shadows, no red dots in grey skies), while orange, olive,
  pink etc. still mix from the inks they are made of. Black and white are never penalised.
- Methods: "fs" (Floyd-Steinberg, serpentine), "atkinson" (diffuses 6/8: more contrast, less noise), "ordered"
  (8x8 Bayer, chosen in linear RGB so thresholds stay unbiased), "none" (nearest colour).

dither(img, palette, method) -> bytes of palette indices (row-major, img.size).
"""
import math

METHODS = ("fs", "atkinson", "ordered", "none")
ACCENT_CHROMA = 20.0   # palette entries with more chroma than this are "accent" inks
PENALTY = 2.5          # weight of the accent penalty (in ΔE² units)
JITTER = 4.0          # error diffusion: random threshold modulation (ΔL) against FS's regular textures
ERR_CLAMP = 0.5       # how far a pixel plus its incoming error may leave 0..1
CHROMA_WEIGHT = 0.5    # gamut mapping: how much hue/chroma counts against luminance

_LIN = [((c / 255) / 12.92) if c <= 10 else (((c / 255) + 0.055) / 1.055) ** 2.4 for c in range(256)]
_BAYER8 = [
    [0, 32, 8, 40, 2, 34, 10, 42], [48, 16, 56, 24, 50, 18, 58, 26], [12, 44, 4, 36, 14, 46, 6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22], [3, 35, 11, 43, 1, 33, 9, 41], [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47, 7, 39, 13, 45, 5, 37], [63, 31, 55, 23, 61, 29, 53, 21]]
_KERNELS = {
    "fs": ((1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)),
    "atkinson": ((1, 0, 1 / 8), (2, 0, 1 / 8), (-1, 1, 1 / 8), (0, 1, 1 / 8), (1, 1, 1 / 8), (0, 2, 1 / 8)),
}


def _f(t):
    return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116


def lab_lin(r, g, b):
    """Linear sRGB (0..1) -> CIELAB (D65)."""
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    fx, fy, fz = _f(x), _f(y), _f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def lab_srgb(rgb):
    return lab_lin(*(_LIN[int(c)] for c in rgb))


def _to_opp(r, g, b):
    """Linear RGB -> luminance-weighted opponent coordinates (a linear map: convex hulls stay convex hulls)."""
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return (y, (b - y) * CHROMA_WEIGHT, (r - y) * CHROMA_WEIGHT)


def _from_opp(y, u, v):
    b = u / CHROMA_WEIGHT + y
    r = v / CHROMA_WEIGHT + y
    g = (y - 0.2126 * r - 0.0722 * b) / 0.7152
    return r, g, b


def _inverse(m):
    """Inverse of a small square matrix (Gauss-Jordan); None if singular."""
    n = len(m)
    a = [list(m[i]) + [1.0 if j == i else 0.0 for j in range(n)] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        piv = a[c][c]
        a[c] = [v / piv for v in a[c]]
        for r in range(n):
            if r != c and a[r][c]:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [row[n:] for row in a]


class Hull:
    """Nearest point in the convex hull of a few 3-D points: every simplex of up to 4 of them, with the normal
    equations of each precomputed, so a query is a few dot products per simplex."""

    def __init__(self, pts):
        from itertools import combinations
        self.simplices = []
        for k in range(1, min(4, len(pts)) + 1):
            for sub in combinations(pts, k):
                p0 = tuple(sub[0])
                d = [[s[j] - p0[j] for j in range(3)] for s in sub[1:]]
                if k == 1:
                    self.simplices.append((p0, d, None))
                    continue
                m = [[sum(d[i][j] * d[l][j] for j in range(3)) for l in range(k - 1)] for i in range(k - 1)]
                inv = _inverse(m)
                if inv is not None:
                    self.simplices.append((p0, d, inv))

    def project(self, x):
        best, bestd = None, 1e30
        for p0, d, inv in self.simplices:
            if inv is None:
                q = p0
            else:
                y = [x[j] - p0[j] for j in range(3)]
                rhs = [di[0] * y[0] + di[1] * y[1] + di[2] * y[2] for di in d]
                c = [sum(row[l] * rhs[l] for l in range(len(rhs))) for row in inv]
                if min(c) < -1e-9 or sum(c) > 1 + 1e-9:
                    continue
                q = [p0[j] + sum(c[i] * d[i][j] for i in range(len(c))) for j in range(3)]
            dist = (x[0] - q[0]) ** 2 + (x[1] - q[1]) ** 2 + (x[2] - q[2]) ** 2
            if dist < bestd:
                best, bestd = q, dist
                if dist < 1e-14:
                    break
        return best


def hull_project(x, pts):
    return Hull(pts).project(x)


class _Palette:
    def __init__(self, palette, allowed=None):
        self.n = len(palette)
        self.lin = [tuple(_LIN[int(c)] for c in p) for p in palette]
        self.lab = [lab_lin(*l) for l in self.lin]
        self.allowed = list(allowed) if allowed is not None else list(range(self.n))
        self.chroma = [math.hypot(a, b) for (_, a, b) in self.lab]
        self.accents = [i for i in self.allowed if self.chroma[i] > ACCENT_CHROMA]
        self._labc = {}
        self._penc = {}
        self._gam = {}
        self._hull = Hull([_to_opp(*self.lin[i]) for i in self.allowed])

    def gamut(self, r, g, b):
        """Source colour -> the nearest colour the allowed inks can mix. The correction is cached on a 64-step grid
        and added to the exact colour, so in-gamut colours (greys on any palette) pass through unchanged."""
        k = (int(math.sqrt(r) * 63 + 0.5) << 12) | (int(math.sqrt(g) * 63 + 0.5) << 6) | int(math.sqrt(b) * 63 + 0.5)
        v = self._gam.get(k)
        if v is None:
            r2, g2, b2 = _from_opp(*self._hull.project(_to_opp(r, g, b)))
            v = self._gam[k] = (r2 - r, g2 - g, b2 - b)
            if abs(v[0]) + abs(v[1]) + abs(v[2]) < 1e-6:
                v = self._gam[k] = (0.0, 0.0, 0.0)
        dr, dg, db = v
        if dr or dg or db:
            r, g, b = r + dr, g + dg, b + db
            r = 0.0 if r < 0 else 1.0 if r > 1 else r
            g = 0.0 if g < 0 else 1.0 if g > 1 else g
            b = 0.0 if b < 0 else 1.0 if b > 1 else b
        return r, g, b

    def lab_key(self, r, g, b):
        """Lab of a linear colour, cached on a fine gamma-like grid (255 steps of sqrt(linear) per channel)."""
        k = (int(math.sqrt(r) * 255 + 0.5) << 16) | (int(math.sqrt(g) * 255 + 0.5) << 8) | int(math.sqrt(b) * 255 + 0.5)
        v = self._labc.get(k)
        if v is None:
            v = self._labc[k] = lab_lin(r, g, b)
        return v

    def penalties(self, r, g, b):
        """Per palette entry: the extra cost of using it for an original pixel of this colour."""
        if not self.accents:
            return None
        k = (int(math.sqrt(r) * 31 + 0.5) << 10) | (int(math.sqrt(g) * 31 + 0.5) << 5) | int(math.sqrt(b) * 31 + 0.5)
        v = self._penc.get(k)
        if v is None:
            _, ao, bo = self.lab_key(r, g, b)
            pen = [0.0] * self.n
            for i in self.accents:
                _, ai, bi = self.lab[i]
                c2 = ai * ai + bi * bi
                proj = max(0.0, min(1.0, (ao * ai + bo * bi) / c2))
                pen[i] = PENALTY * (self.chroma[i] * (1 - proj)) ** 2
            v = self._penc[k] = pen
        return v

    def nearest_lab(self, L, a, b, pen):
        best, bi = 1e30, self.allowed[0]
        lab = self.lab
        for i in self.allowed:
            pl, pa, pb = lab[i]
            d = (L - pl) ** 2 + (a - pa) ** 2 + (b - pb) ** 2
            if pen:
                d += pen[i]
            if d < best:
                best, bi = d, i
        return bi

    def nearest_lin(self, r, g, b, pen):
        best, bi = 1e30, self.allowed[0]
        for i in self.allowed:
            pr, pg, pb = self.lin[i]
            d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
            if pen:
                d += pen[i] / 10000.0  # ΔE² -> roughly linear-RGB² units
            if d < best:
                best, bi = d, i
        return bi


def dither(img, palette, method="fs", accents=True):
    """img: PIL RGB image. palette: [(r, g, b), ...] in the tag's index order. Returns bytes of indices.
    accents=False uses only the neutral entries (black and white)."""
    if method not in METHODS:
        raise ValueError("dither method must be one of %s" % ", ".join(METHODS))
    w, h = img.size
    pal = _Palette(palette)
    if not accents:
        pal = _Palette(palette, [i for i in range(pal.n) if pal.chroma[i] <= ACCENT_CHROMA] or None)
    lin = _LIN
    data = img.convert("RGB").tobytes()
    R = [lin[v] for v in data[0::3]]
    G = [lin[v] for v in data[1::3]]
    B = [lin[v] for v in data[2::3]]
    gam = pal.gamut
    for i in range(w * h):
        R[i], G[i], B[i] = gam(R[i], G[i], B[i])
    out = bytearray(w * h)
    if method in ("none", "ordered"):
        for y in range(h):
            row = _BAYER8[y & 7]
            for x in range(w):
                i = y * w + x
                r, g, b = R[i], G[i], B[i]
                pen = pal.penalties(r, g, b)
                if method == "ordered":
                    t = (row[x & 7] + 0.5) / 64 - 0.5
                    out[i] = pal.nearest_lin(min(1.0, max(0.0, r + t)), min(1.0, max(0.0, g + t)),
                                             min(1.0, max(0.0, b + t)), pen)
                else:
                    out[i] = pal.nearest_lab(*pal.lab_key(r, g, b), pen)
        return bytes(out)
    kernel = _KERNELS[method]
    depth = max(dy for _, dy, _ in kernel) + 1
    pad = 2
    er = [[0.0] * (w + 2 * pad) for _ in range(depth)]
    eg = [[0.0] * (w + 2 * pad) for _ in range(depth)]
    eb = [[0.0] * (w + 2 * pad) for _ in range(depth)]
    serpentine = method == "fs"
    plin = pal.lin
    lo, hi = -ERR_CLAMP, 1.0 + ERR_CLAMP
    import random
    rnd = random.Random(0x0E9)  # deterministic: the same picture always gives the same dots
    jit = [(rnd.random() - 0.5) * 2 * JITTER for _ in range(4093)]
    nj = len(jit)
    for y in range(h):
        rev = serpentine and (y & 1)
        xs = range(w - 1, -1, -1) if rev else range(w)
        r0, g0, b0 = er[0], eg[0], eb[0]
        ks = [((-dx if rev else dx), dy, f) for dx, dy, f in kernel]
        base = y * w
        for x in xs:
            i = base + x
            xp = x + pad
            r = R[i] + r0[xp]
            g = G[i] + g0[xp]
            b = B[i] + b0[xp]
            # errors are clamped: the value carried on may overshoot the displayable range by at most
            # ERR_CLAMP (enough to keep the average right, not enough to smear), and the colour is chosen
            # for the displayable part of it
            r = lo if r < lo else hi if r > hi else r
            g = lo if g < lo else hi if g > hi else g
            b = lo if b < lo else hi if b > hi else b
            pen = pal.penalties(R[i], G[i], B[i])
            L, A, Bb = pal.lab_key(0.0 if r < 0 else 1.0 if r > 1 else r, 0.0 if g < 0 else 1.0 if g > 1 else g,
                                   0.0 if b < 0 else 1.0 if b > 1 else b)
            k = pal.nearest_lab(L + jit[i % nj], A, Bb, pen)
            out[i] = k
            pr, pg, pb = plin[k]
            dr, dg, db = r - pr, g - pg, b - pb
            for dx, dy, f in ks:
                xx = xp + dx
                er[dy][xx] += dr * f
                eg[dy][xx] += dg * f
                eb[dy][xx] += db * f
        for rows in (er, eg, eb):
            first = rows.pop(0)
            for j in range(len(first)):
                first[j] = 0.0
            rows.append(first)
    return bytes(out)
