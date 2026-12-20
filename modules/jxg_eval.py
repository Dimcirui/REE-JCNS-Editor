"""
jxg_eval.py
-----------
Evaluate a JointExprGraph (a jxg_format graph dict) against a skeleton at a time.

Ordinary graphs run their roots in list order and pull each node once per evaluation.
Execution-flow graphs also support ordered FloatValue storage and explicit clock roots.
Control exits and engine components are outside this preview. A Set node writes
its joint's local transform into the skeleton
at once, so a later read of that joint, or of a child in global space, sees it.

Joint values are game space: positions in metres (a node's CoordUnit picks metres
or centimetres for what it reads and writes), rotations as quaternions (w, x, y, z).

How each node computes was read off the game's own code (the node classes' vtables:
setInt/setFloat/... store a slot into a field, getFloat/update compute from the fields;
docs/jntexprgraph.md lists them).  What stays modelled here:
  * the time step: the engine advances its timers by the frame time; the preview by the
    timeline step (see `evaluate`), restarting at t mod period when there is no state;
  * a Joint node's LOD threshold (slot 1) is ignored, the node always runs, and a layer
    BlendRate below 1 (the engine slerps / lerps towards the result) is taken as 1;
  * a link into a bool slot: the engine tests != 0 exactly; the preview allows 1e-4 (see BOOL_EPS).

Nodes outside the list below output zeros and `Result.unsupported` names them: C# nodes;
JointDriverFloat, JointDecomposeRotate, Ziva, material and debug-draw nodes.
"""

import math
import struct

from jcns_source_read import _euler, from_euler_order

ZERO3 = (0.0, 0.0, 0.0)
IDQ = (1.0, 0.0, 0.0, 0.0)
TAU = 2.0 * math.pi
EPS = 1.1920929e-07                     # FLT_EPSILON, the engine's "~0" in these nodes


# ------------------------------------------------------------------ quaternion math

def qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw)


def qconj(q):
    return (q[0], -q[1], -q[2], -q[3])


def qnorm(q):
    n = math.sqrt(sum(c * c for c in q)) or 1.0
    return tuple(c / n for c in q)


def qrot(q, v):
    return qmul(qmul(q, (0.0,) + tuple(v)), qconj(q))[1:]


def qaxis(axis, angle):
    s = math.sin(angle / 2.0)
    v = [0.0, 0.0, 0.0]
    v[axis] = s
    return (math.cos(angle / 2.0), v[0], v[1], v[2])


def _cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def _basis(q, axis):
    """Rotated basis vector and twist coordinates, with the native antipodal fallback."""
    def rotate(q, v):
        s = _cross(q[1:], v)
        return tuple(a+2.*(b*q[0]+c) for a, b, c in zip(v, s, _cross(q[1:], s)))

    axes = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
    a = min(2, max(0, axis))
    b, c = (a+1)%3, (a+2)%3
    d = rotate(q, axes[a])
    if d[a] < -.9999:
        swing = (0., *axes[c])
    else:
        k = math.sqrt(2.*(1.+d[a]))
        swing = (k*.5, *(v/k for v in _cross(axes[a], d)))
    aux = rotate(qconj(swing), rotate(q, axes[b]))
    return {0: d, 1: d[0], 2: d[1], 3: d[2], 4: aux[b], 5: aux[c]}


def qslerp(a, b, t):
    d = sum(x * y for x, y in zip(a, b))
    if d < 0:
        b, d = tuple(-c for c in b), -d
    if d > 0.9995:
        return qnorm(tuple(x + (y - x) * t for x, y in zip(a, b)))
    th = math.acos(d)
    s = math.sin(th)
    wa, wb = math.sin((1 - t) * th) / s, math.sin(t * th) / s
    return tuple(wa * x + wb * y for x, y in zip(a, b))


def compose(order, v):
    """A rotation from Euler angles (x, y, z, radians) in a RotOrder, as the engine's converter does
    (the same one JCNS joint groups use): 0 XYZ R = Rz*Ry*Rx, 1 YZX, 2 ZXY, 3 ZYX, 4 YXZ, 5 XZY."""
    return qnorm(from_euler_order(v, order))


def decompose(order, q):
    """Euler angles (x, y, z, radians) of `q` in a RotOrder."""
    return tuple(_euler(qnorm(q), order))


def _f32(x):
    return struct.unpack('<f', struct.pack('<f', x))[0]


def _joint_offset(angle, mode):
    # Keep the native multiplication order, notably for +/-180 in mode 3.
    x = _f32(_f32(_f32(angle)*_f32(1./180.))*_f32(math.pi))
    if mode == 0:
        return x
    if mode in (1, 2) and _f32(math.cos(x)) < _f32(-.9999):
        return math.pi
    half = x*.5
    s = math.sin(half)
    # This branch also fires at whole turns. Returning an ordinary wrapped
    # angle there would hide the engine's discontinuity.
    if mode == 3 and abs(s) <= 1.e-5:
        s = half
    return math.atan2(math.cos(half)*s, .5-s*s)


def _ma_euler(q, order, mode, operation, groups):
    """MaEulerConstraint returns degrees. Combine each channel before adding the base angles."""
    if order not in range(6) or mode not in range(4) or operation not in range(5):
        raise ValueError('Unsupported MaEulerConstraint mode')
    combined = [0., 0., 0.]
    if groups:
        reduce_axis = (sum, lambda a: sum(a)/len(a), math.prod, min, max)[operation]
        combined = [reduce_axis(a) for a in zip(*groups)]
    base = decompose(order, q) if groups else ZERO3
    xyz = tuple((v+_joint_offset(delta, mode))*57.2957763671875 for v, delta in zip(base, combined))
    return {0: xyz, 1: xyz[0], 2: xyz[1], 3: xyz[2]}


def _matrix(q):
    w, x, y, z = q
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


# ------------------------------------------------------------------ skeleton

class Skeleton:
    """Joints by name hash: parent hash, rest local (pos, quat), current local (pos, quat).

    `origin` is the world transform the root joints hang from.  World transforms follow
    the parent chain and update when a joint is set.
    """

    def __init__(self, joints, origin=(ZERO3, IDQ)):
        self.parent = {h: j[0] for h, j in joints.items()}
        self.rest = {h: (tuple(j[1]), tuple(j[2])) for h, j in joints.items()}
        self.local = {h: (tuple(j[3]), tuple(j[4])) for h, j in joints.items()}
        self.origin = origin
        self._world = {}

    def __contains__(self, h):
        return h in self.local

    def world(self, h):
        if h not in self._world:
            p = self.parent.get(h)
            ppos, pq = self.world(p) if p in self.local else self.origin
            pos, q = self.local[h]
            self._world[h] = (tuple(a + b for a, b in zip(ppos, qrot(pq, pos))), qnorm(qmul(pq, q)))
        return self._world[h]

    def parent_world(self, h):
        p = self.parent.get(h)
        return self.world(p) if p in self.local else self.origin

    def set_local(self, h, pos=None, q=None):
        old_pos, old_q = self.local[h]
        self.local[h] = (tuple(pos) if pos is not None else old_pos, qnorm(q) if q is not None else old_q)
        self._world.clear()


class Result:
    def __init__(self):
        self.writes = {}              # hash -> (pos or None, quat or None), last write per channel wins
        self.unsupported = set()      # node types that evaluated to zeros
        self.missing_joints = set()   # hashes a node names that the skeleton lacks


# ------------------------------------------------------------------ values

_DEFAULT = {'float': 0.0, 'int': 0, 'bool': False, 'vec3': ZERO3, 'quat': IDQ, 'any': 0.0}


# The engine's link to a bool tests != 0 exactly (a vec3: any component; a quat: not identity).
# Reading a bone's pose off Blender's matrices leaves ~1e-7 where the game has an exact 0, so the
# preview allows a small tolerance or a resting switch bone would never read false.
BOOL_EPS = 1e-4


def convert(v, to):
    """A value as another slot type, as the engine's links between types do (modelled)."""
    if to in ('any', None):
        return v
    if isinstance(v, bool) or isinstance(v, (int, float)):
        f = float(v)
        return {'float': f, 'int': int(f), 'bool': abs(f) > BOOL_EPS, 'vec3': (f, f, f), 'quat': IDQ}.get(to, f)
    if len(v) == 3:
        return {'float': v[0], 'int': int(v[0]), 'bool': any(abs(c) > BOOL_EPS for c in v), 'vec3': tuple(v),
                'quat': compose(2, v)}.get(to, v)
    not_identity = any(abs(c) > BOOL_EPS for c in v[1:]) or abs(v[0] - 1.0) > BOOL_EPS
    return {'quat': tuple(v), 'vec3': decompose(2, v), 'float': v[0], 'bool': not_identity}.get(to, v)


def _unit(n):
    return 100.0 if n == 0 else 1.0          # CoordUnit 0 centimetres, 1 metres


def _angle_unit(n):
    return 180.0 / math.pi if n == 1 else 1.0   # RotUnit 0 radians, 1 degrees


def _ease(kind, t):
    """via.curve.EaseType (Robert Penner's set) at t in [0, 1]."""
    if kind == 0:
        return t
    family, mode = divmod(kind - 1, 3)            # mode 0 In, 1 Out, 2 InOut
    f = _EASE_IN[family] if family < len(_EASE_IN) else (lambda x: x)
    if mode == 0:
        return f(t)
    if mode == 1:
        return 1.0 - f(1.0 - t)
    return f(2 * t) / 2 if t < 0.5 else 1.0 - f(2 - 2 * t) / 2


def _back(x):
    c = 1.70158
    return (c + 1) * x ** 3 - c * x * x


def _elastic(x):
    if x <= 0.0 or x >= 1.0:
        return x
    return -(2 ** (10 * x - 10)) * math.sin((10 * x - 10.75) * TAU / 3)


def _bounce_out(x):
    n, d = 7.5625, 2.75
    if x < 1 / d:
        return n * x * x
    if x < 2 / d:
        x -= 1.5 / d
        return n * x * x + 0.75
    if x < 2.5 / d:
        x -= 2.25 / d
        return n * x * x + 0.9375
    x -= 2.625 / d
    return n * x * x + 0.984375


# In-curves of Sine, Quad, Cubic, Quart, Quint, Expo, Circ, Back, Elastic, Bounce (EaseType 1..30)
_EASE_IN = (lambda x: 1 - math.cos(x * math.pi / 2), lambda x: x * x, lambda x: x ** 3, lambda x: x ** 4,
            lambda x: x ** 5, lambda x: 0.0 if x <= 0 else 2 ** (10 * x - 10),
            lambda x: 1 - math.sqrt(max(0.0, 1 - x * x)), _back, _elastic, lambda x: 1 - _bounce_out(1 - x))


def _float_map(x, a, b, c, d, clamp):
    """FloatMap: c when the input range is empty; the input clamped to [a, b] when asked."""
    if a == b:
        return c
    if clamp:
        x = a if x < a else min(x, b)
    return (x - a) / (b - a) * (d - c) + c


# MaFloatRemap interpolation (slot 3)
_SEGMENT = {1: lambda t: t ** 3, 2: lambda t: 1 - (1 - t) ** 3, 3: lambda t: 3 * t * t - 2 * t ** 3}


def _segment(x, a, b, c, d, kind):
    if b - a <= EPS:
        return 0.0
    t = min(1.0, max(0.0, (x - a) / (b - a)))
    return c + (d - c) * _SEGMENT.get(kind, lambda t: t)(t)


def _remap3(x, i, o, kind, use_mid):
    """MaFloatRemap: below the low point the low output, above the high point the high one,
    between them one segment, or two split at the mid point when `use_mid`.  A descending
    input range is turned round, outputs with it."""
    lo, mid, hi = i
    olo, omid, ohi = o
    if (mid if use_mid else hi) <= lo and not (use_mid and mid > hi):
        lo, hi, olo, ohi = hi, lo, ohi, olo
    if x <= lo:
        return olo
    if x >= hi:
        return ohi
    if use_mid:
        return _segment(x, lo, mid, olo, omid, kind) if x <= mid else _segment(x, mid, hi, omid, ohi, kind)
    return _segment(x, lo, hi, olo, ohi, kind)


# ------------------------------------------------------------------ evaluation

_CLOCKS = ('.CyclicalAngleNode', '.SawToothWaveNode', '.TriangleWaveNode', '.SquareWaveNode',
           '.SinWaveNode', '.CosWaveNode')

class _Eval:
    def __init__(self, G, skel, t, state=None, dt=0.0):
        self.G, self.skel, self.t = G, skel, t
        self.state, self.dt = state, dt
        self.flow = bool(G.get('flags', 0) & 1)
        self.memory = state if state is not None else {}
        self.clock_outputs = {}
        self.cache = {}
        self.res = Result()

    def timer(self, i, period):
        """The node's time within its period, or None while the period is ~0 (then it holds).

        The engine adds the frame time each update and subtracts the period while the sum
        reaches it; without state the preview starts at t mod period."""
        if period <= EPS:
            return None
        if self.state is None:
            return math.fmod(self.t, period)
        key = self.G['nodes'][i]['guid']
        prev = self.state.get(key)
        if self.flow and prev is None:
            prev = 0.
        value = math.fmod(self.t, period) if prev is None else math.fmod(prev + self.dt, period)
        self.state[key] = value
        return value

    def inp(self, i, slot, vtype):
        nd = self.G['nodes'][i]
        for l in nd['inputs']:
            if l['dst_slot'] == slot:
                src = self.G['nodes'][l['src']]
                if self.flow and src['type'].endswith('.FloatValueNode') and src['kind'] == 1:
                    initial = next((v for s, _, v in src['props'] if s == 0), 0.)
                    return convert(self.memory.get(src['guid'], initial), vtype)
                if self.flow and src['type'].endswith(_CLOCKS) and src['kind'] == 1:
                    # No phase advance from a data link into a previously executed root.
                    if l['src'] not in self.clock_outputs:
                        self.res.unsupported.add('ClockReadBeforeRoot')
                    return convert(self.clock_outputs.get(l['src'], 0.), vtype)
                outs = self.node(l['src'])
                return convert(outs.get(l['src_slot'], _DEFAULT.get(l['src_type'], 0.0)), vtype)
        for s, t, v in nd['props']:
            if s == slot:
                return convert(v, vtype) if t != 'int' or vtype != 'int' else v
        return _DEFAULT[vtype]

    def has(self, i, slot):
        nd = self.G['nodes'][i]
        return any(l['dst_slot'] == slot for l in nd['inputs']) or any(p[0] == slot for p in nd['props'])

    def joint(self, i):
        h = self.inp(i, 0, 'int') & 0xFFFFFFFF
        if h not in self.skel:
            self.res.missing_joints.add(h)
            return None
        return h

    def node(self, i):
        if i not in self.cache:
            self.cache[i] = {}                       # a loop reads zeros instead of recursing forever
            self.cache[i] = self.compute(i)
        return self.cache[i]

    def root(self, i):
        if self.flow:
            # Different roots can observe the same scalar on either side of a write.
            self.cache.clear()
        out = self.node(i)
        nd = self.G['nodes'][i]
        if self.flow and nd['type'].endswith('.FloatValueNode') and nd['kind'] == 1:
            self.memory[nd['guid']] = out[0]
        if self.flow and nd['type'].endswith(_CLOCKS):
            self.clock_outputs[i] = out[0]

    # -- joints

    def _read(self, h, space):
        if space == 1:
            return self.skel.world(h)
        pos, q = self.skel.local[h]
        if space == 2:
            rpos, rq = self.skel.rest[h]
            return tuple(a - b for a, b in zip(pos, rpos)), qmul(qconj(rq), q)
        return pos, q

    def get_position(self, i):
        h = self.joint(i)
        if h is None:
            return {10: ZERO3, 20: 0.0, 21: 0.0, 22: 0.0}
        k = _unit(self.inp(i, 5, 'int'))
        p = tuple(c * k for c in self._read(h, self.inp(i, 2, 'int'))[0])
        return {10: p, 20: p[0], 21: p[1], 22: p[2]}

    def get_rotation(self, i):
        h = self.joint(i)
        if h is None:
            return {11: IDQ, 13: ZERO3, 20: 0.0, 21: 0.0, 22: 0.0}
        q = self._read(h, self.inp(i, 2, 'int'))[1]
        k = _angle_unit(self.inp(i, 6, 'int'))
        e = tuple(c * k for c in decompose(self.inp(i, 3, 'int'), q))
        return {11: q, 13: e, 20: e[0], 21: e[1], 22: e[2]}

    def set_position(self, i):
        h = self.joint(i)
        if h is None:
            return {}
        space, k = self.inp(i, 2, 'int'), _unit(self.inp(i, 5, 'int'))
        cur = list(self._read(h, space)[0])
        cur = [c * k for c in cur]
        if self.has(i, 10):
            cur = list(self.inp(i, 10, 'vec3'))
        for axis in range(3):
            if self.has(i, 20 + axis):
                cur[axis] = self.inp(i, 20 + axis, 'float')
        p = tuple(c / k for c in cur)
        if space == 1:
            ppos, pq = self.skel.parent_world(h)
            p = qrot(qconj(pq), tuple(a - b for a, b in zip(p, ppos)))
        elif space == 2:
            p = tuple(a + b for a, b in zip(self.skel.rest[h][0], p))
        self.skel.set_local(h, pos=p)
        self._record(h, pos=p)
        return {}

    def set_rotation(self, i):
        h = self.joint(i)
        if h is None:
            return {}
        space, order = self.inp(i, 2, 'int'), self.inp(i, 3, 'int')
        if self.has(i, 11):
            q = self.inp(i, 11, 'quat')
        else:
            # unfed components keep the joint's current angles in this space and order; for
            # LocalDiffBase the engine decomposes the inverse rest rotation, not the pose
            k = _angle_unit(self.inp(i, 6, 'int'))
            if self.has(i, 13):
                v = list(self.inp(i, 13, 'vec3'))
            else:
                cur = qconj(self.skel.rest[h][1]) if space == 2 else self._read(h, space)[1]
                v = [c * k for c in decompose(order, cur)]
                for axis in range(3):
                    if self.has(i, 20 + axis):
                        v[axis] = self.inp(i, 20 + axis, 'float')
            q = compose(order, [c / k for c in v])
        if space == 1:
            q = qmul(qconj(self.skel.parent_world(h)[1]), q)
        elif space == 2:
            q = qmul(self.skel.rest[h][1], q)
        self.skel.set_local(h, q=q)
        self._record(h, q=q)
        return {}

    def _record(self, h, pos=None, q=None):
        old = self.res.writes.get(h, (None, None))
        self.res.writes[h] = (pos if pos is not None else old[0], q if q is not None else old[1])

    def local_coord(self, i):
        h = self.joint(i)
        if h is None:
            return {10: ZERO3, 11: IDQ, 12: (1.0, 1.0, 1.0)}
        # slot 4 set: the base (rest) pose; clear: the current local transform; metres
        pos, q = self.skel.rest[h] if self.inp(i, 4, 'bool') else self.skel.local[h]
        return {10: tuple(pos), 11: q, 12: (1.0, 1.0, 1.0)}

    def cyclic(self, i, wave):
        """Time is in seconds. Angles are radians. The square wave includes the midpoint."""
        period = self.inp(i, 1, 'float') if self.has(i, 1) else 1.
        tm = self.timer(i, period)
        if tm is None:
            return 0.0
        frac = min(1.0, max(0.0, tm / period))
        if wave is None:
            return TAU * frac
        a = self.inp(i, 2, 'float')
        b = self.inp(i, 3, 'float') if self.has(i, 3) else 1.
        if abs(b - a) <= EPS:
            return b
        if wave == 'saw':
            return a + (b - a) * frac
        if wave == 'triangle':
            return a + (b - a) * (1. - abs(2.*frac - 1.))
        if wave == 'square':
            return b if frac <= .5 else a
        return a + (b - a) * 0.5 * (1.0 + wave(TAU * frac))

    # -- everything else

    def compute(self, i):
        nd = self.G['nodes'][i]
        short = nd['type'].rsplit('.', 1)[-1]
        f = lambda s: self.inp(i, s, 'float')
        v3 = lambda s: self.inp(i, s, 'vec3')
        qq = lambda s: self.inp(i, s, 'quat')
        t = self.t
        if short == 'MaRadialBasisFunctionNode':
            import jxg_rbf
            try:
                table = jxg_rbf.unpack(nd.get('extra', b''))
                _, inputs, outputs = table.shape
                if (self.inp(i, 0, 'int'), self.inp(i, 1, 'int')) != (inputs, outputs):
                    raise ValueError('RBF dimensions disagree')
                result = jxg_rbf.evaluate(table, [f(100+j) for j in range(inputs)])
                if all(map(math.isfinite, result)):
                    return {200+j: v for j, v in enumerate(result)}
            except (ValueError, ArithmeticError):
                pass
            self.res.unsupported.add(short)
            return {}
        if short == 'JointGetPositionNode':
            return self.get_position(i)
        if short == 'JointGetRotationNode':
            return self.get_rotation(i)
        if short == 'JointSetPositionNode':
            return self.set_position(i)
        if short == 'JointSetRotationNode':
            return self.set_rotation(i)
        if short == 'JointGetLocalCoordNode':
            return self.local_coord(i)
        if short == 'MaAxisOrthogonalCoordinateNode':
            return _basis(qq(0), self.inp(i, 1, 'int'))
        if short == 'EulerFloat3ToQuatNode':
            order = self.inp(i, 4, 'int') if self.has(i, 4) else 2
            if order in range(6):
                return {0: compose(order, (f(1), f(2), f(3)))}
        if short in ('QuatNormalizeNode', 'QuatLerpNode'):
            q = qq(0)
            if short == 'QuatLerpNode':
                other = qq(1)
                k = max(0., min(1., f(2)))
                sign = -1. if sum(x*y for x, y in zip(q, other)) < 0. else 1.
                q = tuple(a + k*(sign*b-a) for a, b in zip(q, other))
            if math.hypot(*q) == 0.:
                # Avoid sending the engine's NaNs to the Blender armature.
                self.res.unsupported.add(short)
                return {0: IDQ}
            return {0: qnorm(q)}
        if short == 'MaFloatChoiceNode':
            index = self.inp(i, 0, 'int')
            return {0: f(1+index) if 0 <= index < 8 else 0.}
        if short in ('SelectGroupIdNode', 'SelectIdNode'):
            count = 2 if short == 'SelectGroupIdNode' else 1
            data = nd.get('extra', b'')
            if len(data) == count*4:
                return dict(enumerate(struct.unpack('<'+'i'*count, data)))
        simple = {
            'IntValueNode': lambda: self.inp(i, 0, 'int'),
            # Evaluate both inputs. BoolAnd/Or do not short-circuit their pull links.
            'BoolAndNode': lambda: self.inp(i, 0, 'bool') & self.inp(i, 1, 'bool'),
            'BoolOrNode': lambda: self.inp(i, 0, 'bool') | self.inp(i, 1, 'bool'),
            'BoolNotNode': lambda: not self.inp(i, 0, 'bool'),
            'Vec3CrossNode': lambda: _cross(v3(0), v3(1)),
            'Vec3DotNode': lambda: sum(x*y for x, y in zip(v3(0), v3(1))),
            'QuatDotNode': lambda: sum(x*y for x, y in zip(qq(0), qq(1))),
            'FloatValueNode': lambda: f(0),
            'FloatAddNode': lambda: f(0) + f(1),
            'FloatGreaterNode': lambda: f(0) > f(1),
            'FloatSubNode': lambda: f(0) - f(1),
            'FloatMulNode': lambda: f(0) * f(1),
            'FloatDivNode': lambda: f(0) / f(1) if f(1) else 0.0,
            'FloatMinNode': lambda: min(f(0), f(1)),
            'FloatAbsNode': lambda: abs(f(1)),
            'FloatClampNode': lambda: min(max(f(0), f(1)), f(2)),
            'CosNode': lambda: math.cos(math.radians(f(1)) if self.inp(i, 2, 'int') else f(1)),
            'Rad2DegNode': lambda: math.degrees(f(1)),
            'FloatSwitchNode': lambda: f(2) if self.inp(i, 0, 'bool') else f(1),
            'FloatMapNode': lambda: _float_map(f(0), f(1), f(2), f(3), f(4), self.inp(i, 5, 'bool')),
            'CyclicalAngleNode': lambda: self.cyclic(i, None),
            'SinWaveNode': lambda: self.cyclic(i, math.sin),
            'CosWaveNode': lambda: self.cyclic(i, math.cos),
            'SawToothWaveNode': lambda: self.cyclic(i, 'saw'),
            'TriangleWaveNode': lambda: self.cyclic(i, 'triangle'),
            'SquareWaveNode': lambda: self.cyclic(i, 'square'),
            'Vec3ValueNode': lambda: v3(0),
            'Vec3AddNode': lambda: tuple(a + b for a, b in zip(v3(0), v3(1))),
            'Vec3SubNode': lambda: tuple(a - b for a, b in zip(v3(0), v3(1))),
            'Vec3MulNode': lambda: tuple(a * b for a, b in zip(v3(0), v3(1))),
            'Vec3NormalizeNode': lambda: _normalize(v3(0)),
            'JointExprGraphLayerBlendRateNode': lambda: 1.0,
            'KeyFrameCurveNode': lambda: _key_frame_curve(nd.get('extra', b''), f(0)),
            'Vec3TransformNode': lambda: qrot(qq(1), v3(0)),
            'Float3ToVec3Node': lambda: (f(1), f(2), f(3)),
            'QuatValueNode': lambda: qq(0),
            'QuatMulNode': lambda: qmul(qq(1), qq(0)),                 # the engine's mul(a, b) is b * a
            'QuatInverseNode': lambda: _qinverse(qq(0)),
            'QuatSlerpNode': lambda: qslerp(qq(0), qq(1), min(1.0, max(0.0, f(2)))),
        }
        if short in simple:
            return {0: simple[short]()}
        if short == 'MaFloatMathNode':
            a, b = f(2), f(3)
            ops = {0: a + b, 1: a - b, 2: a * b, 3: a / b if b != 0.0 else 0.0, 4: min(a, b), 5: max(a, b)}
            kind = self.inp(i, 0, 'int')
            result = ops.get(kind, a) if kind != 6 else _safe(math.pow)(a, b)
            return {1: result, 2: a, 3: b}
        if short == 'MaGetConstraintScaleNode':
            # the preview's skeleton carries no scale: unit, or 0 relative to the base (space 2)
            v = 0.0 if self.inp(i, 2, 'int') == 2 else 1.0
            return {12: (v, v, v), 20: v, 21: v, 22: v}
        if short == 'FloatSumNode':
            return {0: sum(f(11 + k) for k in range(min(8, self.inp(i, 1, 'int'))))}       # at most 8
        if short == 'Vec3ToFloat3Node':
            v = v3(0)
            return {1: v[0], 2: v[1], 3: v[2]}
        if short == 'QuatToEulerFloat3Node':
            e = decompose(self.inp(i, 4, 'int'), qq(3))
            return {0: e[0], 1: e[1], 2: e[2]}
        if short == 'FloatEaseCurveNode':
            kind = struct.unpack('<I', nd['extra'][:4])[0] if len(nd.get('extra', b'')) >= 4 else 0
            x = min(1.0, max(0.0, f(2)))
            return {0: f(0) + (f(1) - f(0)) * _ease(kind, x)}
        if short == 'MaFloatRemapNode':
            return {0: _remap3(f(0), v3(1), v3(2), self.inp(i, 3, 'int'), self.inp(i, 4, 'bool'))}
        if short == 'MaEulerConstraintNode':
            count = self.inp(i, 7, 'int')
            order = self.inp(i, 5, 'int') if self.has(i, 5) else 2
            if 0 <= count <= 32:
                # Input masks reset each update. Persistent offsets must be linked.
                slots = {link['dst_slot'] for link in nd['inputs']}
                if any(s >= 10 for s, _, _ in nd['props']):
                    self.res.unsupported.add('MaEulerConstraintConstantOffset')
                groups = [(v3(b) if b in slots else tuple(f(s) if s in slots else 0.
                                                         for s in (b+1, b+2, b+3)))
                          for b in range(10, (count+1)*10, 10)]
                try:
                    return _ma_euler(qq(4), order, self.inp(i, 6, 'int'), self.inp(i, 8, 'int'), groups)
                except (ValueError, ArithmeticError):
                    pass
        if short == 'FloatMathCodeNode':
            return {0: _math_code(nd.get('extra', b''), lambda k: f(10 + k))}
        self.res.unsupported.add(short)
        return {s: _DEFAULT.get(t, 0.0) for s, t in nd['outputs']}


def _normalize(v):
    """Unit vector; one shorter than FLT_EPSILON comes back unchanged, as in the engine."""
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n >= EPS else tuple(v)


def _qinverse(q):
    """The inverse (conjugate / |q|^2); a zero quaternion gives zero."""
    n = sum(c * c for c in q)
    return tuple(c / n for c in qconj(q)) if n > 0.0 else (0.0, 0.0, 0.0, 0.0)


def _safe(f):
    def g(*a):
        try:
            return float(f(*a))
        except (ValueError, OverflowError, ZeroDivisionError):
            return float('nan')
    return g


# FloatMathCode functions by argument count and id (the engine's tables)
_MC_FUNCS = {
    1: [lambda x: math.radians(x), lambda x: math.degrees(x), math.sin, math.cos, math.tan, math.acos,
        math.asin, math.atan, math.floor, math.ceil, lambda x: math.floor(x + 0.5), abs,
        lambda x: (x > 0) - (x < 0), math.log, math.log10, math.log2, math.exp, math.sqrt],
    2: [math.atan2, math.pow, min, max],
    3: [lambda x, lo, hi: lo if x < lo else min(x, hi), lambda a, b, t: a + (b - a) * t],
}
_MC_FUNCS = {n: [_safe(f) for f in fs] for n, fs in _MC_FUNCS.items()}


def _math_code(code, var):
    """FloatMathCodeNode's program, as the engine's interpreter runs it: a stack machine.

      01 <f32>             push a constant
      02 <u16 n>           push input n (0..7)
      03 <u8 op>           unary, on the top: 2 negates
      04 <u8 op>           binary: top OP below-top (the later push on the left): 1 + 2 - 3 * 4 /
                           (0 when dividing by 0) 5 fmod; the result replaces both
      05 <u16 id> <u8 n>   function of the n top values (top first): n=1 deg2rad rad2deg sin cos
                           tan acos asin atan floor ceil round abs sign ln log10 log2 exp sqrt;
                           n=2 atan2 pow min max; n=3 clamp(x, lo, hi) lerp(a, b, t)

    The result is the one value left on the stack, else 0."""
    stack, k = [], 0
    try:
        while k < len(code):
            op = code[k]
            if op == 1:
                stack.append(struct.unpack_from('<f', code, k + 1)[0])
                k += 5
            elif op == 2:
                n = code[k + 1] | code[k + 2] << 8
                stack.append(var(n) if n <= 7 else 0.0)
                k += 3
            elif op == 3:
                if code[k + 1] == 2 and stack:
                    stack[-1] = -stack[-1]
                k += 2
            elif op == 4:
                top, below = stack.pop(), stack.pop()
                kind = code[k + 1]
                if kind == 1:
                    r = top + below
                elif kind == 2:
                    r = top - below
                elif kind == 3:
                    r = top * below
                elif kind == 4:
                    r = top / below if below != 0.0 else 0.0
                elif kind == 5:
                    r = math.fmod(top, below) if below != 0.0 else float('nan')
                else:
                    r = below
                stack.append(r)
                k += 2
            elif op == 5:
                fid, argc = code[k + 1] | code[k + 2] << 8, code[k + 3]
                args = [stack.pop() for _ in range(argc)]
                table = _MC_FUNCS.get(argc, [])
                stack.append(table[fid](*args) if fid < len(table) else 0.0)
                k += 4
            else:
                break
    except (IndexError, struct.error):
        pass
    return stack[0] if len(stack) == 1 else 0.0


def _key_frame_curve(extra, x):
    """Use the raw tangents, flags and independent wrap modes of the v6 record."""
    import jxg_curve
    try:
        return jxg_curve.evaluate(jxg_curve.cached(bytes(extra)), x)
    except ValueError:
        return 0.0


def preview_graph(graph):
    """Bypass control flow in Blender only. Visit all branches once, even for loop exits."""
    if not graph.get('flags', 0) & 1:
        return graph
    roots, seen = [], set()
    stack = list(reversed(graph['roots']))
    while stack:
        index, flags = stack.pop()
        if index in seen:
            continue
        seen.add(index)
        node = graph['nodes'][index]
        if '.ExeFlowCtrl' not in node['type']:
            roots.append((index, flags))
        stack.extend((e['dst'], 0) for e in reversed(node.get('exits', ())))
    return dict(graph, roots=roots)


def evaluate(G, skel, t, state=None, dt=0.0):
    """Run the graph's roots in order at time `t` (seconds); the skeleton is updated in place.

    `state` (a dict, node guid -> time or stored float) keeps per-instance values between
    frames. Give every instance its own dict. Only root order, not flow exits, is modeled.
    """
    ev = _Eval(G, skel, t, state, dt)
    for r, _flags in G['roots']:
        if 0 <= r < len(G['nodes']):
            ev.root(r)
    return ev.res
