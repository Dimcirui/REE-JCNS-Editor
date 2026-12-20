"""Identify periodic motion and generate bounded, subframe curve candidates."""
import numpy as np

from .motion import compress


def fold(y, angular, tol):
    """Find a repeat, a repeat with winding, or a reflection about a fractional sample."""
    n = len(y) - 1
    if n < 2:
        return
    rise = 360. * round((y[-1] - y[0]) / 360.) if angular else 0.
    if abs(y[-1] - y[0] - rise) > tol:
        return
    width = n
    for k in range(2, n // 2 + 1):
        if n % k == 0 and np.max(abs(y[k:] - y[:-k] - rise * (k / n))) <= tol:
            width = k
            break
    repeats = n // width
    rise /= repeats
    a = (y[:-1].reshape(repeats, width) - rise * np.arange(repeats)[:, None]).mean(axis=0)
    if not rise and width >= 4:
        # The circular convolution peaks at twice the reflection axis. Interpolate
        # the peak because a turn need not happen at a frame or a sample boundary.
        score = np.fft.irfft(np.fft.rfft(a - a.mean()) ** 2, n=width)
        k = int(score.argmax())
        left, right = score[k-1], score[(k+1) % width]
        denom = 2 * score[k] - left - right
        shift = (right - left) / (2 * denom) if denom > 0 else 0.
        origin = (k + shift) / 2
        half = np.linspace(0., width / 2, width // 2 + 1)
        x = np.arange(width)
        fwd = np.interp(origin + half, x, a, period=width)
        back = np.interp(origin - half, x, a, period=width)
        if np.max(abs(fwd - back)) <= 2 * tol:
            yield origin, width / 2, 2, (fwd + back) / 2
    # Put the wrap at a corner, preserving the accumulated angle across it.
    change = np.diff(np.r_[a[-1]-rise, a, a[0]+rise], 2)
    origin = int(np.argmax(abs(change)))
    rotated = np.r_[a[origin:], a[:origin+1] + rise]
    yield origin, width, 4 if rise else 3, rotated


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


def corners(y, tol, limit):
    """Split straight runs at the largest deviation from their chord."""
    todo = [(0, len(y)-1)]
    idx = [0, len(y)-1]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        delta = abs(y[a:b+1] - np.linspace(y[a], y[b], b - a+1))
        if delta.max() > tol:
            i = a + int(delta.argmax())
            idx.append(i)
            if len(idx) > limit:
                return
            todo.extend(((a, i), (i, b)))
    return np.array(sorted(idx))


def bend_knots(y, step, tol):
    """Bound long straight spans at subframe resolution, subdivide intervening bends."""
    n = len(y) - 1
    d = max(1, min(step // 2, n // 16))
    flat = abs(y[2*d:] - 2*y[d:-d] + y[:-2*d]) < tol * .5
    bounds = np.flatnonzero(np.diff(np.r_[False, flat, False].astype(int))).reshape(-1, 2)
    straight = [(int(a), int(b + 2*d - 1)) for a, b in bounds if b - a >= 3*d]
    arcs = [(a, b) for a, b in zip([0] + [b for _, b in straight],
                                   [a for a, _ in straight] + [n]) if b > a]
    if not arcs or len(arcs) > 8:
        return
    shortest = min(b - a for a, b in arcs)
    for div in range(1, 9):
        knots = {0., float(n)}
        for a, b in arcs:
            count = min(b - a, round(div*(b - a)/shortest))
            if count > 16:
                return
            knots.update(np.linspace(a, b, count+1))
        if len(knots) > 18:
            return
        yield np.asarray(sorted(knots)) / n


def short_fits(y, step, tol, pin_ends):
    """Try polygonal corners first, then fit smooth runs with independent tangents."""
    n = len(y) - 1
    ids = corners(y, tol * .6, 24)
    if ids is not None:
        x = ids / n
        slopes = np.diff(y[ids]) / np.diff(x)
        yield list(zip(x, y[ids], np.r_[slopes[0], slopes], np.r_[slopes, slopes[-1]]))
        # A sharp bend can occupy a single sample. A cubic there is underdetermined.
        if len(ids) <= 3 or np.any(np.diff(ids) < 3):
            return
    if n < 8 or n > 8192:
        return
    for knots in bend_knots(y, step, tol):
        if len(knots) * 3 > len(y) or (ids is not None and len(knots) >= len(ids)):
            break
        if np.min(np.diff(knots)) * n < 3:
            continue
        keys, err = refine(knots, y, pin_ends)
        if err <= tol * .85:
            yield keys
            break


def candidates(y, step, span, angular, loop, tol):
    """Map each fit back to the input clock. The caller verifies the encoded result."""
    n = len(y) - 1
    if loop:
        for origin, width, mode, segment in fold(y, angular, tol):
            start = origin * span / n
            unit = width * span / n
            for keys in short_fits(segment, step, tol, mode != 2):
                yield [(start + x * unit, v, a / unit, b / unit)
                       for x, v, a, b in keys], mode
            if width < n:
                keys, = compress(segment[:, None], step, unit, tol * .8, offset=False)
                yield [(start + x, v, a, b) for x, v, a, b in keys], mode
    for keys in short_fits(y, step, tol, True):
        yield [(x * span, v, a / span, b / span) for x, v, a, b in keys], 0
    # Independent, non-periodic fits handle asymmetric paths and missed seams.
    keys, = compress(y[:, None], step, span, tol * .85, offset=False)
    yield keys, 0
