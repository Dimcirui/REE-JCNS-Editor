"""Wilds KeyFrameCurve v6. Keep both components of each tangent and all flag bits."""
from functools import lru_cache
import math
import struct
from typing import NamedTuple

import jcns_complex

HEADER = struct.Struct('<HBBI')
ROW = struct.Struct('<6fI')
MAX_KEYS = (0xffff-HEADER.size)//ROW.size
EPS = 2.**-23


class Key(NamedTuple):
    x: float
    y: float
    in_x: float
    in_y: float
    out_x: float
    out_y: float
    flags: int = 8


class Curve(NamedTuple):
    keys: tuple
    before: int = 0
    after: int = 0
    reserved: int = 0


def unpack(blob):
    if len(blob) < HEADER.size:
        raise ValueError('Short keyframe header')
    n, pre, post, reserved = HEADER.unpack_from(blob)
    if not 2 <= n <= MAX_KEYS or len(blob) != HEADER.size+n*ROW.size:
        raise ValueError('Key count or payload size differs')
    if pre > 4 or post > 4:
        raise ValueError('Unknown keyframe wrap mode')
    keys = tuple(Key(*k) for k in ROW.iter_unpack(memoryview(blob)[HEADER.size:]))
    if any(not all(map(math.isfinite, k[:6])) for k in keys):
        raise ValueError('Non-finite keyframe data')
    if any(a.x > b.x for a, b in zip(keys, keys[1:])):
        raise ValueError('Key inputs must be nondecreasing')
    return Curve(keys, pre, post, reserved)


def pack(curve):
    try:
        buf = HEADER.pack(len(curve.keys), curve.before, curve.after, curve.reserved)
        data = buf+b''.join(ROW.pack(*k) for k in curve.keys)
    except (OverflowError, TypeError, struct.error) as exc:
        raise ValueError('Invalid keyframe record') from exc
    unpack(data)
    return data


def encode(keys, before=0, after=0, flags=None):
    """Encode (x, y, incoming slope, outgoing slope) tuples. Use pack for weighted handles."""
    if not 2 <= len(keys) <= MAX_KEYS or flags is not None and len(flags) != len(keys):
        raise ValueError('Expected at least two keys with matching flags')
    if flags is None:
        flags = [8]*len(keys)
    source = jcns_complex.records_from_keys(keys, flags)
    rows = tuple(Key(k['FromX'], k['ToX'], k['FromY'], k['ToY'], k['FromZ'], k['ToZ'],
                     k['UnknownUInt32']) for k in source)
    return pack(Curve(rows, before, after))


def identity():
    return encode(((0., 0., 1., 1.), (1., 1., 1., 1.)))


def _hermite(t, a, b, outgoing, incoming):
    return a+t*(outgoing+t*(3*(b-a)-2*outgoing-incoming+t*(2*(a-b)+outgoing+incoming)))


def _parameter(x, a, b):
    # Invert the parametric cubic X before evaluating Y. With ordinary, unweighted
    # handles X is exactly linear. Assumes X is monotone inside this segment.
    span = b.x-a.x
    if span <= 0.:
        return 0.
    initial = (x-a.x)/span
    if a.out_x == b.in_x == span:
        return initial
    lo, hi = 0., 1.
    for _ in range(40):
        mid = (lo+hi)*.5
        trial = _hermite(mid, a.x, b.x, a.out_x, b.in_x)
        if trial < x:
            lo = mid
        else:
            hi = mid
    return (lo+hi)*.5


def evaluate(curve, x):
    """Evaluate parsed data. Exact key hits precede the left key's segment-mode test."""
    keys = curve.keys
    a, b = keys[0], keys[-1]
    span = b.x-a.x
    if abs(span) < EPS:
        return 0.
    offset = 0.
    if x < a.x or x > b.x:
        pre = x < a.x
        mode = curve.before if pre else curve.after
        end = a if pre else b
        if mode == 0:
            return end.y
        if mode == 1:
            u, v = (a.in_x, a.in_y) if pre else (b.out_x, b.out_y)
            return end.y+(x-end.x)*v/u if u else end.y
        # An exact negative repeat hits the end of the prior interval.
        loops = math.trunc((x-a.x)/span)-int(pre)
        x -= loops*span
        if mode == 2 and loops % 2:
            x = a.x+b.x-x
        if mode == 4:
            offset = loops*(b.y-a.y)
        x = min(b.x, max(a.x, x))

    # Match the engine's midpoint tie break when two or more keys share X.
    lo, hi = 0, len(keys)-1
    while lo < hi:
        mid = (lo+hi)//2
        if keys[mid].x == x:
            return keys[mid].y+offset
        if x < keys[mid].x:
            hi = mid-1
        else:
            lo = mid+1
    i = lo-int(x < keys[lo].x)
    a = keys[i]
    if x == a.x or i+1 == len(keys) or a.flags & 255 == 6:
        return a.y+offset
    b = keys[i+1]
    if a.flags & 255 == 7:
        return b.y+offset
    return _hermite(_parameter(x, a, b), a.y, b.y, a.out_y, b.in_y)+offset


@lru_cache(maxsize=128)
def cached(blob):
    return unpack(blob)
