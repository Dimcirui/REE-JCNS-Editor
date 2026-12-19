"""Build JXG joint writers with shared clocks, waves and keyframe curves."""
import math
import struct

import numpy as np

import jcns_complex as cm
from jcns_schema import COMPLEX_MAPPING
from hashing.mmh3.pymmh3 import hashUTF16
import jxg_format as fmt
import jxg_nodes as nodes
from .motion import compress
from .patterns import Relation, relation, template
from .waves import match, plan_groups


HEADER = struct.Struct('<HBBI')
STRIDE = COMPLEX_MAPPING.size(102)
MAX_KEYS = (0xffff - HEADER.size) // STRIDE
CURVE = 'KeyFrameCurveNode'


class CapacityError(ValueError):
    """A candidate exceeds a binary format limit."""


def encode(keys, wrap=0):
    if len(keys) > MAX_KEYS:
        raise CapacityError(f'Native extra data limit is {MAX_KEYS} keys, got {len(keys)}')
    header = HEADER.pack(len(keys), wrap, wrap, 0)
    records = cm.records_from_keys(keys, [8] * len(keys))
    return header + b''.join(COMPLEX_MAPPING.pack(r, 102) for r in records)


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
        node['props'] = [(s, 'int' if kind.startswith('Joint') and s < 10 else 'float', v)
                         for s, v in props]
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

    def curve(self, values, keys, rotation):
        for angular, original, source in self.curves:
            if angular != rotation:
                continue
            for sign in (1, -1):
                if np.max(abs(values - sign * original)) <= (1e-5 if rotation else 3e-5):
                    return self.scale(source, sign)
        if self.angle_clock is not None:
            # Use the spin's raw 0..2pi phase, before any direction/offset nodes.
            keys = cm.scaled(keys, math.tau / self.span, 1.)
        result = self.add(CURVE, links=[(0, self.phase())], extra=encode(keys))
        self.curves.append((rotation, values, result))
        return result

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


def affine(model, index, reference, gain, bias):
    """One scalar output per node. A FloatMap with clamp off implements a*x+b."""
    if gain == 1.:
        kind, props = 'FloatAddNode', [(1, 'float', bias)]
    elif bias == 0.:
        kind, props = 'FloatMulNode', [(1, 'float', gain)]
    else:
        kind = 'FloatMapNode'
        props = [(1, 'float', 0.), (2, 'float', 1.), (3, 'float', bias),
                 (4, 'float', bias + gain), (5, 'bool', False)]
    node = nodes.new_node('via.userdata.exprgraph.' + kind)
    node['props'] = props
    model['nodes'][index] = node
    nodes.connect(model, reference, 0, index, 0)


def evaluate(payload, grid):
    count, wrap, _, _ = HEADER.unpack_from(payload)
    records = [COMPLEX_MAPPING.read(payload, HEADER.size + i * STRIDE, 102) for i in range(count)]
    keys = cm.keys_from_records(records)
    return np.array([cm.evaluate(keys, float(x), wrap, wrap) for x in grid])


def compact(builder, step, three_axes):
    """Reuse a fitted signal by scaling it, or translate a shorter periodic template."""
    model = builder.graph
    span = math.tau if builder.angle_clock else builder.span
    families, emitted = [], []
    # Larger motions first so a follower rarely amplifies the fitting error.
    for angular, y, (index, _) in sorted(builder.curves, key=lambda c: -round(float(np.ptp(c[1])), 3)):
        limit = .0011 if angular else (.009 / math.sqrt(3) if three_axes else .009)
        for rot, base, reference, fitted in emitted:
            if rot != angular:
                continue
            rel = relation(base, y, angular, False)
            if rel is None:
                continue
            gain, bias = rel.gain, rel.bias
            if gain != 1. and bias != 0.:
                gain = float(np.float32(bias + gain)) - float(np.float32(bias))
            prediction = np.float32(gain) * fitted + np.float32(bias)
            if np.max(abs(y - prediction)) <= limit:
                affine(model, index, reference, rel.gain, bias)
                break
        else:
            node = model['nodes'][index]
            grid = np.linspace(0., span, len(y), dtype=np.float32)
            fitted = None
            if builder.mode == 'loop' and np.ptp(y) > .0001:
                for rot, base, pattern in families:
                    if rot == angular and (rel := relation(base, y, angular, True)):
                        break
                else:
                    rel = Relation()
                    pattern = template(y, step, angular, .0049 if three_axes else .0077)
                    families.append((angular, y, pattern))
                keys = pattern.translate(rel, span)
                if len(keys) < HEADER.unpack_from(node['extra'])[0]:
                    payload = encode(keys, pattern.mode)
                    prediction = evaluate(payload, grid)
                    if np.max(abs(prediction - y)) <= limit:
                        node['extra'] = payload
                        fitted = prediction
            if fitted is None:
                fitted = evaluate(node['extra'], grid)
            emitted.append((angular, y, index, fitted))

    if any(link['src'] > i for i, n in enumerate(model['nodes']) for link in n['inputs']):
        # A larger reference may have appeared later in the original graph.
        # Put producers first and keep the order of joint writes unchanged.
        ordered = {}

        def visit(i):
            if i not in ordered:
                for link in model['nodes'][i]['inputs']:
                    visit(link['src'])
                ordered[i] = len(ordered)

        for i in range(len(model['nodes'])):
            visit(i)
        nodes._remap(model, list(ordered))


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

    def curves(groups):
        for name, rot, relative, axes in groups:
            block = np.column_stack(list(axes.values()))
            keys = compress(block, step, span, .001 if rot else .009, offset=not rot)
            yield name, rot, relative, axes, keys

    def emit(waves, blocks, spin=False, phase=False):
        builder = Builder(mode, seconds, span)
        parts = [plans.copy() for *_, plans in waves]
        plan_groups(parts, seconds, spin, phase)
        for (name, rot, relative, _, _), plans in zip(waves, parts):
            links = {a: p[1] if p[0] == 'constant' else builder.wave(p) for a, p in plans.items()}
            builder.write(name, rot, relative, True, links)
        if mode == 'loop':
            builder.angle_clock = builder.cache.get(('CyclicalAngleNode', ((1, seconds),), ()))
        for name, rot, relative, axes, keys in blocks:
            links = {a: builder.curve(y, ks, rot) for (a, y), ks in zip(axes.items(), keys)}
            builder.write(name, rot, relative, False, links)
        return builder

    def cost(builder):
        entries = builder.graph['nodes']
        clocks = sum(n['type'].endswith(('WaveNode', 'AngleNode')) for n in entries)
        return len(entries), clocks, sum(len(n.get('extra', b'')) for n in entries)

    blocks = list(curves(fitted))
    best = emit(direct, blocks)
    if len(direct) > 1:
        for spin, phase in ((True, False), (False, True), (True, True)):
            best = min(best, emit(direct, blocks, spin, phase), key=cost)
    if direct and fitted:
        # Sharing an existing curve clock can be cheaper than adding a wave.
        try:
            best = min(best, emit([], curves(channels)), key=cost)
        except CapacityError:
            pass
    if len(best.graph['nodes']) > 8192:
        raise CapacityError('JXG supports at most 8192 native nodes')
    if best.curves:
        # For three-axis translation, divide the position error budget among XYZ.
        compact(best, step, any(not r and len(a) == 3 for _, r, _, a in channels))
    return fmt.write(best.graph)
