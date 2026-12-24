"""Find whole-frame cycles and fit vector Hermite curves."""
import numpy as np


# Allow for Blender constraint evaluation noise, including Follow Path.
POSITION_EPS = 1e-5  # metres per component
ROTATION_EPS = 1e-5  # quaternion chord distance (~0.00115 degrees)


def _rotation_distance(a, b):
    q, r = a[..., 3:], b[..., 3:]
    return np.minimum(np.linalg.norm(q - r, axis=-1), np.linalg.norm(q + r, axis=-1))


def closing_errors(poses):
    """Per-bone maximum translation component and sign-independent quaternion distance."""
    a, b = poses[0], poses[-1]
    return np.max(abs(a[:, :3] - b[:, :3]), axis=1), _rotation_distance(a, b)


def classify(poses, step):
    """poses shape (time,bones,7), quaternion signs ignored. Whole-frame periods."""
    count = (len(poses) - 1) // step

    position, rotation = closing_errors(poses)
    if position.max() > POSITION_EPS or rotation.max() > ROTATION_EPS:
        return None

    def same(a, b):
        if np.max(abs(a[..., :3] - b[..., :3])) > POSITION_EPS:
            return False
        return _rotation_distance(a, b).max() <= ROTATION_EPS

    for period in range(1, count + 1):
        if count % period:
            continue
        k = period * step
        if period < count:
            # Compare each repeat to the first so small adjacent errors cannot
            # accumulate. The final closing sample was checked above.
            repeats = poses[k:-1].reshape(count // period - 1, k, *poses.shape[1:])
            if not same(poses[:k], repeats):
                continue
        if period % 2 == 0 and same(poses[:k + 1], poses[k::-1]):
            return ('pingpong', period, period // 2)
        return ('loop', period, period)


def compress(samples, step, span, tolerance, offset=True):
    """Fit adjacent scalar or vector channels. Independent incoming/outgoing
    derivatives allow a sharp join. step is sample count per original frame.
    Returns a list of channels in ComplexMapping key units.
    """
    v = np.asarray(samples, dtype=float)
    n = len(v) - 1
    anchor = v.copy()
    # Half the local chord sag for linear samples. Preserve both seam endpoints.
    if offset:
        delta = np.diff(v[::step], 2, axis=0) / 16
        size = np.linalg.norm(delta, axis=1, keepdims=True)
        anchor[step:-step:step] += delta * np.minimum(1.0, 0.8 * tolerance / np.maximum(size, 1e-20))

    def fit(i, j):
        t = np.linspace(0.0, 1.0, j - i + 1)[:, None]
        a, b = (anchor[i], anchor[j])
        chord = a + (b - a) * t
        design = np.hstack((t * (1 - t) ** 2, -t ** 2 * (1 - t)))
        residual = v[i:j + 1] - chord
        slopes = np.linalg.lstsq(design, residual, rcond=None)[0]
        err = np.linalg.norm(residual - design @ slopes, axis=1).max()
        if err > tolerance and j - i >= 2 * step:
            other = np.linalg.lstsq(design[::step], (anchor[i:j + 1] - chord)[::step], rcond=None)[0]
            oe = np.linalg.norm(residual - design @ other, axis=1).max()
            if oe < err:
                err, slopes = (oe, other)
        return (err, (slopes + (b - a)) * (n / span / (j - i)))

    def segments():
        i = 0
        while i < n:
            low = i
            width = step
            while True:
                high = min(n, i + width)
                err, m = fit(i, high)
                if err > tolerance:
                    break
                low = high
                best = m
                if high == n:
                    break
                width *= 2
            while high - low > step:
                # A one-sample fallback can leave a partial frame at the end.
                # Even with less than two frames left, advance past low.
                mid = low + max(1, (high - low) // (2 * step)) * step
                err, m = fit(i, mid)
                if err <= tolerance:
                    low, best = (mid, m)
                else:
                    high = mid
            if low == i:
                low = i + 1
                _, best = fit(i, low)
            yield (i, low, best)
            i = low
    seg = list(segments())
    ans = []
    for axis in range(v.shape[1]):
        keys = []
        for l, (i, j, m) in enumerate(seg):
            incoming = seg[l - 1][2][1, axis] if l else m[0, axis]
            keys.append((span * i / n, anchor[i, axis], incoming, m[0, axis]))
        keys.append((span, anchor[n, axis], m[1, axis], m[1, axis]))
        ans.append(keys)
    return ans
