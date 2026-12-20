"""Build JXG joint writers with shared clocks, waves and keyframe curves."""
import math

import numpy as np

from hashing.mmh3.pymmh3 import hashUTF16
import jxg_curve
import jxg_format as fmt
import jxg_nodes as nodes
from .patterns import candidates
from .waves import match, plan_groups


HEADER = jxg_curve.HEADER
STRIDE = jxg_curve.ROW.size
MAX_KEYS = jxg_curve.MAX_KEYS
CURVE = 'KeyFrameCurveNode'


class CapacityError(ValueError):
    """A candidate exceeds a binary format limit."""


def encode(keys, wrap=0):
    if len(keys) > MAX_KEYS:
        raise CapacityError(f'Native extra data limit is {MAX_KEYS} keys, got {len(keys)}')
    # Derive tangent lengths from the actual float32 endpoints written to disk.
    rounded = [(float(np.float32(x)), v, a, b) for x, v, a, b in keys]
    return jxg_curve.encode(rounded, wrap, wrap)


def evaluate(payload, grid):
    curve = jxg_curve.unpack(payload)
    return np.fromiter((jxg_curve.evaluate(curve, float(x)) for x in grid), float, len(grid))


def fit_curve(y, step, span, angular, loop, limit):
    """Check the serialized keys, including wrapping, at every original subframe."""
    grid = np.linspace(0., span, len(y), dtype=np.float32)
    best = None
    for keys, mode in candidates(y, step, span, angular, loop, limit):
        if len(keys) > MAX_KEYS or (best and HEADER.size + STRIDE * len(keys) >= len(best[0])):
            continue
        payload = encode(keys, mode)
        fitted = evaluate(payload, grid).astype(np.float32)
        if np.max(abs(fitted - y)) <= limit:
            best = payload, fitted
            if len(keys) == 2:
                break
    if best is not None:
        return best
    if len(y) > MAX_KEYS:
        raise CapacityError(f'Cannot fit motion within {MAX_KEYS} native keys')
    # Last resort for an unusually sharp transition or quantization at a knot.
    slopes = np.diff(y) / np.diff(grid.astype(float))
    payload = encode(list(zip(grid, y, np.r_[slopes[0], slopes], np.r_[slopes, slopes[-1]])))
    fitted = evaluate(payload, grid).astype(np.float32)
    if np.max(abs(fitted - y)) > limit:
        raise CapacityError('Motion exceeds the precision of a native keyframe curve')
    return payload, fitted


def affine_match(base, y, limit):
    """Return a reuse plan only if the actual fitted source passes, including float props."""
    if np.max(abs(base - y)) <= limit:
        return 1., 0.
    if np.max(abs(base + y)) <= limit:
        return -1., 0.
    # Reject unrelated channels before doing the full least-squares projection.
    stride = max(1, len(y) // 32)
    probe = base[::stride]
    lo, hi = int(probe.argmin()), int(probe.argmax())
    if probe[hi] - probe[lo] > limit:
        sample = y[::stride]
        ratio = (sample[hi] - sample[lo]) / (probe[hi] - probe[lo])
        if np.max(abs(sample - sample[lo] - (probe - probe[lo]) * ratio)) > 3 * limit:
            return
    x = base.astype(float)
    dx = x - x.mean()
    power = dx @ dx
    if not power:
        return
    gain = float((dx @ (y - y.mean())) / power)
    if not 1 / 32 <= abs(gain) <= 32:
        return
    bias = float(y.mean() - gain * x.mean())
    for g, b in ((1., bias), (gain, 0.), (gain, bias)):
        low, high = np.float32(b), np.float32(b + g)
        predicted = base + low if g == 1. else base * (high - low) + low
        if np.max(abs(predicted - y)) <= limit:
            return g, b


def joint(name):
    return (hashUTF16(name) + 2**31) % 2**32 - 2**31


class Builder:
    def __init__(self, mode, seconds, span):
        self.graph = nodes.new_graph()
        self.cache = {}
        self.mode, self.seconds, self.span = mode, seconds, span
        self.curves = []
        self.angle_clock = None

    def add(self, kind, props=(), links=(), extra=None):
        # The writer sockets are destinations and must never share an identity.
        key = (kind, tuple(props), tuple(links))
        reusable = not kind.startswith('JointSet') and extra is None
        if reusable and key in self.cache:
            return self.cache[key]
        domain = 'motion' if kind.startswith('Joint') or kind == CURVE else 'userdata'
        node = nodes.new_node(f'via.{domain}.exprgraph.{kind}')

        def prop_type(slot):
            if kind == 'FloatMapNode' and slot == 5:
                return 'bool'
            return 'int' if kind.startswith('Joint') and slot < 10 else 'float'

        node['props'] = [(s, prop_type(s), v) for s, v in props]
        if extra is not None:
            node['extra'] = extra
        i = nodes.add_node(self.graph, node)
        for slot, source in links:
            nodes.connect(self.graph, *source, i, slot)
        if reusable:
            self.cache[key] = (i, 0)
        return i, 0

    def phase(self):
        if self.angle_clock is not None:
            return self.angle_clock
        ping = self.mode == 'pingpong'
        saw = self.add('SawToothWaveNode', [(1, self.seconds), (2, -self.span if ping else 0.),
                                            (3, self.span)])
        return self.add('FloatAbsNode', links=[(1, saw)]) if ping else saw

    def scale(self, source, gain):
        if gain == 1:
            return source
        return self.add('FloatMulNode', [(1, gain)], [(0, source)])

    def bias(self, source, value):
        return self.add('FloatAddNode', [(1, value)], [(0, source)]) if value else source

    def wave(self, plan):
        kind, period, *args = plan
        if kind == 'spin':
            sign, start = args
            return self.bias(self.scale(self.add('CyclicalAngleNode', [(1, period)]), sign), start)
        if kind == 'scaled':
            base, gain = args
            return self.scale(self.wave(base), gain)
        if kind == 'phase':
            a, b, c = args
            sin = self.wave(('SinWaveNode', period, c-a, c+a))
            cos = self.wave(('CosWaveNode', period, -b, b))
            return self.add('FloatAddNode', links=[(0, sin), (1, cos)])
        if kind == 'triangle':
            base, gain = args
            saw = self.wave(('SawToothWaveNode', period, -abs(gain), abs(gain)))
            absolute = self.add('FloatAbsNode', links=[(1, saw)])
            return self.bias(self.scale(absolute, -1 if gain < 0 else 1), base)
        return self.add(kind, [(1, period), (2, args[0]), (3, args[1])])

    def curve(self, y, rotation, limit, step, cache):
        for angular, fitted, source in self.curves:
            if angular != rotation:
                continue
            rel = affine_match(fitted, y, limit)
            if rel is None:
                continue
            gain, bias = rel
            if not bias:
                return self.scale(source, gain)
            if gain == 1.:
                return self.bias(source, bias)
            # Unclamped FloatMap evaluates bias + gain * input in one node.
            return self.add('FloatMapNode', [(1, 0.), (2, 1.), (3, bias),
                                             (4, bias + gain), (5, False)], [(0, source)])

        span = math.tau if self.angle_clock else self.span
        key = id(y), span, rotation, limit
        if key not in cache:
            cache[key] = fit_curve(y, step, span, rotation, self.mode == 'loop', limit)
        payload, fitted = cache[key]
        source = self.add(CURVE, links=[(0, self.phase())], extra=payload)
        self.curves.append((rotation, fitted, source))
        return source

    def write(self, name, rotation, relative, radians, inputs):
        props = [(0, joint(name)), (1, 6), (2, 2 if relative else 0)]
        if rotation:
            props.extend([(6, 0 if radians else 1), (3, 0)])
        else:
            props.append((5, 0))
        links = []
        for axis in range(3):
            value = inputs.get(axis)
            if isinstance(value, tuple):
                links.append((20 + axis, value))
            elif value is not None or rotation:
                # A partial rotation would inherit the current joint's other components.
                props.append((20 + axis, value or 0.))
        self.add('JointSetRotationNode' if rotation else 'JointSetPositionNode', props, links)


def compile_graph(channels, mode, seconds, step, span):
    # Each channel is a bone's local XYZ position (cm) or unwrapped rotation (degrees).
    direct, fitted = [], []
    for name, rot, relative, axes in channels:
        plans = {}
        for axis, y in axes.items():
            samples = np.r_[y[::-1], y[1:]] if mode == 'pingpong' else y
            plans[axis] = match(np.radians(samples) if rot else samples, seconds, rot)
        if all(plans.values()) and any(p[0] != 'constant' for p in plans.values()):
            direct.append((name, rot, relative, axes, plans))
        else:
            fitted.append((name, rot, relative, axes))

    cache = {}

    def emit(waves, blocks, spin=False, phase=False):
        builder = Builder(mode, seconds, span)
        parts = [plans.copy() for *_, plans in waves]
        plan_groups(parts, seconds, spin, phase)
        for (name, rot, relative, _, _), plans in zip(waves, parts):
            links = {a: p[1] if p[0] == 'constant' else builder.wave(p) for a, p in plans.items()}
            builder.write(name, rot, relative, True, links)
        if mode == 'loop':
            builder.angle_clock = builder.cache.get(('CyclicalAngleNode', ((1, seconds),), ()))
        # Fit larger excursions first so a follower usually attenuates the error.
        # The translation budget is Euclidean. Euler errors add in the worst case.
        sources = [{} for _ in blocks]
        signals = [(i, axis, y) for i, (_, _, _, axes) in enumerate(blocks)
                   for axis, y in axes.items()]
        for i, axis, y in sorted(signals, key=lambda s: -np.ptp(s[2])):
            _, rot, _, axes = blocks[i]
            limit = .015 / len(axes) if rot else .009 / math.sqrt(len(axes))
            sources[i][axis] = builder.curve(y, rot, limit, step, cache)
        for (name, rot, relative, _), links in zip(blocks, sources):
            builder.write(name, rot, relative, False, links)
        if len(builder.graph['nodes']) > 8192:
            raise CapacityError('JXG supports at most 8192 native nodes')
        return fmt.write(builder.graph)

    # Compare complete binaries: nodes, socket values, links, curves and padding.
    plans = [(direct, fitted)]
    if len(direct) > 1:
        plans.extend((direct, fitted, spin, phase)
                     for spin, phase in ((True, False), (False, True), (True, True)))
    if direct and fitted:
        plans.append(([], channels))
    best = None
    for i, plan in enumerate(plans):
        try:
            blob = emit(*plan)
        except CapacityError:
            if best is None and i == len(plans) - 1:
                raise
            continue
        if best is None or len(blob) < len(best):
            best = blob
    return best
