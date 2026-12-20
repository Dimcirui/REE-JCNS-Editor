"""Non-affine MaRadialBasisFunction tables for Wilds JXG v6.

Coordinates and outputs carry the caller's units. Angular distances are radians.
Only the fitting helper needs NumPy. Unknown blobs are still handled by jxg_format.
"""
from dataclasses import dataclass
import math
import struct


EPS = 2.**-23
HEADER = struct.Struct('<If8B')


@dataclass(frozen=True)
class Table:
    samples: tuple
    weights: tuple
    targets: tuple
    sigma: float
    kernel: int
    metric: int
    normalize: bool
    radii: tuple
    inner: tuple
    upper_in: tuple
    lower_in: tuple
    upper_out: tuple
    lower_out: tuple
    limits: tuple
    reserved: int = 0
    flag13: int = 0

    @property
    def shape(self):
        if not self.samples or not self.weights:
            raise ValueError('An RBF requires samples and weights')
        return len(self.samples), len(self.samples[0]), len(self.weights[0])


def byte_size(p, i, o):
    if not (1 <= p <= 255 and 1 <= i <= 156 and 1 <= o <= 56):
        raise ValueError('RBF dimensions exceed the JXG slot or count range')
    length = 16 + 4*(p*i + 2*p*o + 2*p + 2*i + 2*o) + 2*i + 2*o
    if length > 65535:
        raise ValueError('RBF payload exceeds u16 size')
    return length


def _v(values, n):
    if len(values) != n or not all(math.isfinite(x) and abs(x) <= 3.4028234663852886e38 for x in values):
        raise ValueError('Incorrect count or invalid float32 value')
    return tuple(map(float, values))


def _matrix(data, rows, columns):
    if len(data) != rows:
        raise ValueError('RBF row count mismatch')
    return tuple(_v(row, columns) for row in data)


def _bound(lower, upper, width):
    lower = (None,)*width if lower is None else lower
    upper = (None,)*width if upper is None else upper
    if len(lower) != width or len(upper) != width:
        raise ValueError('RBF limit count mismatch')
    for a, b in zip(lower, upper):
        if a is not None and b is not None and a > b:
            raise ValueError('Reversed limits')
    return tuple(_v([0. if x is None else x for x in v], width) for v in (upper, lower)) + (
        tuple(x is not None for x in upper), tuple(x is not None for x in lower))


def pack(t):
    p, i, o = t.shape
    length = byte_size(p, i, o)
    if t.kernel not in range(6) or t.metric not in (0, 1) or t.normalize not in (False, True):
        raise ValueError('Unsupported RBF switches')
    out = bytearray(HEADER.pack(t.reserved, _v((t.sigma,), 1)[0], p, i, o, t.kernel, t.metric, t.flag13,
                                0, int(t.normalize)))
    for matrix, cols in ((t.samples, i), (t.weights, o), (t.targets, o)):
        for row in _matrix(matrix, p, cols):
            out.extend(struct.pack(f'<{cols}f', *row))
    limits = (t.upper_in, t.lower_in, t.upper_out, t.lower_out)
    sizes = (i, i, o, o)
    for block, n in zip((t.radii, t.inner, *limits), (p, p, *sizes)):
        out.extend(struct.pack(f'<{n}f', *_v(block, n)))
    if any(r < 0. for r in t.radii) or any(not 0. <= x <= 1. for x in t.inner):
        raise ValueError('Invalid RBF radius or inner fraction')
    if len(t.limits) != 4:
        raise ValueError('Expected four limit masks')
    for block, n in zip(t.limits, sizes):
        if len(block) != n or any(x not in (0, 1) for x in block):
            raise ValueError('Invalid limit flags')
        out.extend(bytes(block))
    for k in (0, 2):
        for u, l, a, b in zip(limits[k], limits[k+1], t.limits[k], t.limits[k+1]):
            if a and b and l > u:
                raise ValueError('Reversed limits')
    if len(out) != length:
        raise ValueError('RBF size mismatch')
    return bytes(out)


def unpack(blob):
    if len(blob) < HEADER.size:
        raise ValueError('Missing RBF header')
    spare, sigma, p, i, o, kernel, metric, flag, affine, norm = HEADER.unpack_from(blob)
    if affine:
        raise ValueError('Affine RBF layout is not supported')
    if len(blob) != byte_size(p, i, o):
        raise ValueError('RBF header and payload disagree')
    pos = HEADER.size

    def read(n, code='f'):
        nonlocal pos
        layout = struct.Struct(f'<{n}{code}')
        vec = layout.unpack_from(blob, pos)
        pos += layout.size
        return vec

    x, w, y = [tuple(read(width) for _ in range(p)) for width in (i, o, o)]
    data = [read(n) for n in (p, p, i, i, o, o)]
    masks = tuple(read(n, 'B') for n in (i, i, o, o))
    result = Table(x, w, y, sigma, kernel, metric, norm, *data, masks, spare, flag)
    if pack(result) != blob:
        raise ValueError('RBF failed byte comparison')
    return result


def distance(a, b, metric):
    if metric == 1 and len(a) == len(b) == 3:
        size = math.hypot(*a) * math.hypot(*b)
        if size < EPS:
            return 0.
        return math.acos(max(-1., min(1., math.fsum(u*v for u, v in zip(a, b))/size)))
    return math.dist(a, b)


def phi(kernel, sigma, d):
    s = sigma*d
    if kernel == 0:
        return d
    if kernel == 1:
        return math.exp(s)
    if kernel == 2:
        return math.exp(s*d)
    if kernel == 3:
        return s*s*math.log(s) if s > 0. else s
    if kernel == 4:
        return math.sqrt(1.+s*s)
    if kernel == 5:
        return 1./math.sqrt(1.+s*s)
    raise ValueError('Unsupported kernel')


def _clamp(data, hi, lo, a, b):
    return tuple(max(l if lower else -math.inf, min(h if upper else math.inf, v))
                 for v, h, l, upper, lower in zip(data, hi, lo, a, b))


def evaluate(t, point):
    """Double-precision reference. Input has already been decoded to the table's units."""
    p, i, o = t.shape
    x = _clamp(_v(point, i), t.upper_in, t.lower_in, *t.limits[:2])
    best, target = 0., None
    active = []
    for row, r, e, y in zip(t.samples, t.radii, t.inner, t.targets):
        d = distance(x, row, t.metric)
        if d < r and r >= EPS:
            f = d/r
            if f <= e:
                return _clamp(y, t.upper_out, t.lower_out, *t.limits[2:])
            w = (1.-e)*.5*(1.+math.cos(math.pi*(f-e)/(1.-e)))
            if w > max(EPS, best):
                best, target = w, y
        active.append(phi(t.kernel, t.sigma, d))
    total = math.fsum(active) if t.normalize else 1.
    divisor = total if abs(total) > EPS else 1.
    out = [math.fsum(a*w for a, w in zip(active, column))/divisor for column in zip(*t.weights)]
    if target is not None:
        out = [v + best*(tgt-v) for v, tgt in zip(out, target)]
    return _clamp(out, t.upper_out, t.lower_out, *t.limits[2:])


def table(samples, targets, *, sigma=-1., kernel=2, metric=0, normalize=False, weights=None,
          radii=None, inner=None, upper_in=None, lower_in=None, upper_out=None, lower_out=None):
    """Fit exact sample targets, or accept explicit weights independent from snap targets."""
    if not len(samples) or not len(targets):
        raise ValueError('Missing samples or targets')
    p, i, o = len(samples), len(samples[0]), len(targets[0])
    byte_size(p, i, o)
    x = _matrix(samples, p, i)
    y = _matrix(targets, p, o)
    hi, lo, a, b = _bound(lower_in, upper_in, i)
    top, low, c, d = _bound(lower_out, upper_out, o)
    if weights is None:
        import numpy as np
        k = np.array([[phi(kernel, sigma, distance(row, other, metric)) for other in x] for row in x])
        rhs = np.asarray(y, dtype=np.float64)
        if normalize:
            sums = k.sum(axis=1, keepdims=True)
            rhs = rhs * np.where(np.abs(sums) > EPS, sums, 1.)
        if not np.isfinite(k).all() or np.linalg.matrix_rank(k) != p:
            raise ValueError('RBF kernel matrix is singular. Merge coincident samples or change kernel.')
        try:
            weights = np.linalg.solve(k, rhs)
        except np.linalg.LinAlgError as error:
            raise ValueError('RBF fit failed') from error
    return Table(x, _matrix(weights, p, o), y, sigma, kernel, metric, normalize,
                 _v((0.,)*p if radii is None else radii, p), _v((0.,)*p if inner is None else inner, p),
                 hi, lo, top, low, (a, b, c, d))
