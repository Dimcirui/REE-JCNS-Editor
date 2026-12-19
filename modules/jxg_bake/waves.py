"""Analytic signal recognition and common wave sources."""
import math
import numpy as np


def match(y, seconds, angular):
    u = np.linspace(0, 1, len(y))
    tol = math.radians(0.004) if angular else 0.003

    def ok(pred):
        return np.max(abs(y - pred)) <= tol
    if ok(y.mean()):
        return ('constant', float(y.mean()))
    if angular:
        turns = round((y[-1] - y[0]) / math.tau)
        if turns and ok(y[0] + turns * math.tau * u):
            start = math.remainder(y[0], math.tau)
            return ('spin', seconds / abs(turns), np.sign(turns).item(), start if abs(start) > tol else 0.0)
    if abs(y[0] - y[-1]) > 2 * tol:
        return None
    amps = abs(np.fft.rfft(y[:-1] - y[:-1].mean()))
    freq = int(np.argmax(amps[1:])) + 1
    if len(y) - 1 < freq * 16:
        return None
    phase = u * freq
    sn, cs = (np.sin(math.tau * phase), np.cos(math.tau * phase))
    triangle = abs(2 * (phase % 1) - 1)
    duration = seconds / freq
    for key, signal in [('SinWaveNode', sn), ('CosWaveNode', cs), ('triangle', triangle)]:
        gain, base = np.linalg.lstsq(np.column_stack((signal, np.ones_like(signal))), y, rcond=None)[0]
        if ok(base + gain * signal):
            if key == 'triangle':
                return (key, duration, float(base), float(gain))
            return (key, duration, float(base - gain), float(base + gain))
    a, b, c = np.linalg.lstsq(np.column_stack((sn, cs, np.ones_like(sn))), y, rcond=None)[0]
    if ok(a * sn + b * cs + c):
        return ('phase', duration, float(a), float(b), float(c))
    return None


def plan_groups(direct, seconds, spin, phase):
    plans = [(p, a, v) for p in direct for a, v in p.items()]
    spins = [(p, a, v) for p, a, v in plans if v[0] == 'spin']
    if spin and len(spins) > 1:
        turns = [round(seconds / v[1]) * int(v[2]) for _, _, v in spins]
        common = math.gcd(*turns)
        ratios = [n // common for n in turns]
        if max(map(abs, ratios)) <= 32 and len(set(map(abs, ratios))) > 1:
            for (p, a, v), r in zip(spins, ratios):
                p[a] = ('spin', seconds / common, r, v[3])
    pending = sorted([x for x in plans if x[2][0] == 'phase'], key=lambda x: -math.hypot(*x[2][2:4]))
    while phase and pending:
        _, _, base = pending.pop(0)
        _, T, A, B, C = base
        for item in pending[:]:
            p, axis, v = item
            _, t, a, b, c = v
            if t != T:
                continue
            gain = (a * A + b * B) / (A * A + B * B)
            if abs(gain - 1) < 1e-06:
                gain = 1.0
            if math.hypot(a - gain * A, b - gain * B) + abs(c - gain * C) > 1e-06:
                continue
            p[axis] = ('scaled', T, base, gain)
            pending.remove(item)
