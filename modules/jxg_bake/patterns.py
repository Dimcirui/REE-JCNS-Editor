"""Find scalar signal families and fit a short, translated Hermite template."""
from dataclasses import dataclass

import numpy as np

from .motion import compress


@dataclass(frozen=True)
class Relation:
    lag: int = 0  # samples, positive advances the reference
    gain: float = 1.
    bias: float = 0.


def shifted(y, lag):
    """Advance a closed or unwrapped periodic signal, including its closing sample."""
    n = len(y) - 1
    cycles, index = np.divmod(np.arange(n + 1) + lag, n)
    return y[index] + cycles * (y[-1] - y[0])


def tolerance(angular):
    return .00020 if angular else .00006  # degrees / cm, for pattern identification


def relation(base, target, angular, cyclic):
    """Try equal phase first. FFT ranks phase shifts but never decides equality."""
    eps = tolerance(angular)
    n = len(base) - 1
    if len(target) != n + 1 or min(np.ptp(base), np.ptp(target)) < 10 * eps:
        return None

    def check(lag):
        x = shifted(base, lag) if lag else base
        xc = x - x.mean()
        gain = float(xc @ (target - target.mean()) / (xc @ xc))
        if not 1 / 32 <= abs(gain) <= 32:
            return None
        for g in (1. if gain > 0 else -1., gain):
            d = target - g * x
            b = 0. if np.max(abs(d)) <= eps else float(d.mean())
            if np.max(abs(d - b)) <= eps:
                return Relation(lag, g, b)
        return None

    same = check(0)
    if same or not cyclic:
        return same

    def spectrum(y):
        # A turn may end at -360 degrees. Remove its ramp before correlation.
        residual = y[:-1] - np.linspace(y[0], y[-1], n, endpoint=False)
        return np.fft.rfft(residual - residual.mean())

    score = np.fft.irfft(spectrum(base) * np.conj(spectrum(target)), n=n)
    for lag in dict.fromkeys((int(score.argmax()), int(score.argmin()))):
        if lag:
            candidate = check(lag)
            if candidate:
                return candidate
    return None


def fold(y, step, angular):
    """Return start, interval count and native wrap. Only integer frame folds."""
    eps = tolerance(angular)
    n = len(y) - 1
    width = n
    for k in range(step, n // 2 + 1, step):
        if n % k:
            continue
        rise = (y[-1] - y[0]) * (k / n)
        if np.max(abs(y[k:] - y[:-k] - rise)) <= eps:
            width = k
            break

    if abs(y[-1] - y[0]) <= eps:
        if width % (2 * step) == 0:
            a = y[:width]
            # At a reflection axis i, a[i+j] == a[i-j] for every j.
            score = np.fft.irfft(np.fft.rfft(a - a.mean()) ** 2, n=width)
            i = int(np.argmax(score[::2 * step])) * step
            if np.max(abs(a - np.roll(a[::-1], 2 * i + 1))) <= eps:
                return i, width // 2, 2
        return 0, width, 3

    # Place an additive seam at a corner so it need not be keyed twice.
    changes = np.abs(np.diff(y[::step], 2))
    origin = (int(changes.argmax()) + 1) * step % width if len(changes) else 0
    return origin, width, 4


def refine(knots, y, pin_ends=False):
    """Fit Bezier control ordinates with shared knot values and free one-sided tangents.

    Iterative weighted least squares reduces the largest deviations near corners.
    The bounded dense solve is for short mechanical patterns only.
    """
    x = np.linspace(0., 1., len(y))
    mat = np.zeros((len(y), 3 * len(knots) - 2))
    for j, (a, b) in enumerate(zip(knots, knots[1:])):
        mask = (x >= a) & (x <= b)
        t = (x[mask] - a) / (b - a)
        mat[mask, 3*j:3*j+4] = np.column_stack(
            ((1-t)**3, 3*t*(1-t)**2, 3*t*t*(1-t), t**3))
    # The wrap boundary is a hard equality. Moving the fitted end values
    # afterwards changes the whole adjacent segment.
    if pin_ends:
        target = y - mat[:, 0]*y[0] - mat[:, -1]*y[-1]
        design = mat[:, 1:-1]
    else:
        target, design = y, mat
    weight = np.ones(len(y))
    best = np.inf
    for _ in range(12):
        fit = np.linalg.lstsq(design * weight[:, None], target * weight, rcond=None)[0]
        if pin_ends:
            fit = np.r_[y[0], fit, y[-1]]
        err = abs(mat @ fit - y)
        if err.max() < best:
            best = err.max()
            v = fit
        if best < 1e-7:
            break
        weight *= np.sqrt(np.maximum(.04, err / err.max()))
        weight = np.maximum(weight / weight.max(), .0001)
    keys = []
    for j, a in enumerate(knots):
        i = 3*j
        incoming = 3*(v[i] - v[i-1]) / (a - knots[j-1]) if j else 0.
        outgoing = 3*(v[i+1] - v[i]) / (knots[j+1] - a) if j+1 < len(knots) else 0.
        keys.append((a, v[i], incoming, outgoing))
    return keys, best


def fit_segment(y, step, angular, pin_ends, position_tol):
    """Leave long straight runs intact and split the intervening bends evenly."""
    tol = .00075 if angular else position_tol
    default = compress(y[:, None], step, 1., tol, offset=not angular)[0]
    if angular or len(default) <= 3 or len(y) > 8193:
        return default
    diff = abs(np.diff(y[::step], 2))
    # Consecutive low-curvature samples delimit straight intervals.
    flat = diff < tolerance(angular)
    bounds = np.flatnonzero(np.diff(np.r_[False, flat, False].astype(int))).reshape(-1, 2)
    length = len(diff) + 1
    lines = [(int(a), int(b + 1)) for a, b in bounds if b - a >= 3]
    arcs = [(a, b) for a, b in zip([0] + [j for _, j in lines],
                                   [i for i, _ in lines] + [length]) if b > a]
    if not arcs:
        return default
    shortest = min(b - a for a, b in arcs)
    for divisions in range(1, 9):
        knots = {0., float(length)}
        for a, b in arcs:
            count = min(b - a, round(divisions * (b - a) / shortest))
            if count > 32:
                return default
            knots.update(np.linspace(a, b, count + 1))
        if len(knots) > min(len(default) + 2, 32):
            break
        keys, err = refine(np.array(sorted(knots)) / length, y, pin_ends)
        if err <= tol:
            return keys
    return default


@dataclass
class Template:
    origin: int
    width: int
    mode: int
    count: int
    keys: list

    def translate(self, rel, span):
        unit = span * self.width / self.count
        start = span * (self.origin - rel.lag) / self.count
        return [(start + x * unit, rel.gain * y + rel.bias,
                 rel.gain * a / unit, rel.gain * b / unit) for x, y, a, b in self.keys]


def template(y, step, angular, position_tol=.0077):
    origin, width, mode = fold(y, step, angular)
    segment = shifted(y, origin)[:width + 1].copy()
    if mode == 3:
        segment[-1] = segment[0]
    keys = fit_segment(segment, step, angular, mode in (3, 4), position_tol)
    return Template(origin, width, mode, len(y) - 1, keys)
