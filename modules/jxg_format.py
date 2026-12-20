"""
jxg_format.py
-------------
Reader and writer for JointExprGraph resources (`.jntexprgraph.6`, magic `jexg`).

A graph is a list of nodes.  Each node has a type, a set of input slots that hold
either a constant (a "property") or a link to another node's output slot, and a
declared list of output slots.  Slot ids are per node type; inputs and outputs are
separate id spaces.  docs/jntexprgraph.md has the byte layout and the slot catalog.
Quaternion properties use WXYZ in graph dictionaries, matching jxg_eval and Blender.
Their four file words are XYZW. A vec4 is always in its original order.

`write(read(b))` reproduces every vanilla Wilds file byte for byte, so the layout
rules in `write` (order of regions, alignment) are the engine's, not a guess.

No `bpy` import, so it stays testable without Blender.
"""

import json
import os
import struct
import uuid

VALUE_TYPES = {1: 'bool', 2: 'int', 3: 'float', 4: 'vec3', 5: 'vec4', 6: 'quat', 7: 'object', 0xFF: 'any'}
_TYPE_ID = {v: k for k, v in VALUE_TYPES.items()}
_VALUE_SIZE = {1: 4, 2: 4, 3: 4, 4: 12, 5: 16, 6: 16}

# Root list entries and link sources address app (C#) nodes as 0x8000 | index into
# the app block, which follows the native nodes.  0x6000 marks debug-only roots.
_APP_BIT = 0x8000
_ROOT_FLAGS = 0x6000
EXEC_FLOW = 1

NODES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'jxg_nodes.json')
_types = None


def _type_table():
    global _types
    if _types is None:
        with open(NODES_PATH, encoding='utf-8') as f:
            by_name = {k: int(v['hash'], 16) for k, v in json.load(f).items()}
        _types = (by_name, {v: k for k, v in by_name.items()})
    return _types


def type_name(h):
    """Node type name for an RSZ type hash; unknown hashes come back as '?xxxxxxxx'."""
    return _type_table()[1].get(h, '?%08x' % h)


def type_hash(name):
    if name.startswith('?'):
        return int(name[1:], 16)
    return _type_table()[0][name]


def _vt(code):
    return VALUE_TYPES.get(code, code)     # unnamed codes stay ints so they round-trip


def _vt_id(t):
    return t if isinstance(t, int) else _TYPE_ID[t]


def _align(x, a):
    return (x + a - 1) // a * a


def _unpack_value(b, o, t):
    if t == 1:
        return bool(struct.unpack_from('<I', b, o)[0])
    if t == 2:
        return struct.unpack_from('<i', b, o)[0]
    if t == 3:
        return struct.unpack_from('<f', b, o)[0]
    if t == 4:
        return struct.unpack_from('<3f', b, o)
    if t == 5:
        return struct.unpack_from('<4f', b, o)
    if t == 6:
        x, y, z, w = struct.unpack_from('<4f', b, o)
        return w, x, y, z
    raise ValueError('property value type %d' % t)


def _pack_value(t, v):
    if t == 1:
        return struct.pack('<I', int(v))
    if t == 2:
        return struct.pack('<i', v)
    if t == 3:
        return struct.pack('<f', v)
    if t == 4:
        return struct.pack('<3f', *v)
    if t == 5:
        return struct.pack('<4f', *v)
    if t == 6:
        w, x, y, z = v
        return struct.pack('<4f', x, y, z, w)
    raise ValueError('property value type %d' % t)


def _guid(b, o):
    return str(uuid.UUID(bytes_le=bytes(b[o:o + 16])))


def pack_property_access(bindings):
    """Encode (slot, component hash, property hash) bindings relative to the start of extra data."""
    groups = {}
    slots = set()
    for slot, component, prop in bindings:
        if not 0 <= slot < 255 or slot in slots:
            raise ValueError('duplicate or reserved property slot %s' % slot)
        slots.add(slot)
        groups.setdefault(component, []).append((slot, prop))
    if not groups:
        raise ValueError('empty PropertyAccess binding table')
    data = bytearray(16 + 16 * len(groups))
    struct.pack_into('<qi', data, 0, 16, len(groups))
    for i, (component, props) in enumerate(groups.items()):
        struct.pack_into('<qII', data, 16 + 16 * i, len(data), component, len(props))
        for slot, prop in props:
            data.extend(struct.pack('<B3xI', slot, prop))
    return bytes(data)


def unpack_property_access(data):
    """Read numeric bindings without needing a name dictionary. Keep the original extra bytes on export."""
    if len(data) < 12:
        raise ValueError('truncated PropertyAccess header')
    table, count = struct.unpack_from('<qi', data)
    if not 0 < count <= 255 or table < 12 or table + count * 16 > len(data):
        raise ValueError('invalid PropertyAccess component table')
    bindings = []
    for i in range(count):
        offset, component, n = struct.unpack_from('<qII', data, table + i * 16)
        if not 0 < n <= 255 - len(bindings) or offset < 12 or offset + n * 8 > len(data):
            raise ValueError('invalid PropertyAccess property table')
        for j in range(n):
            slot, prop = struct.unpack_from('<B3xI', data, offset + 8 * j)
            bindings.append((slot, component, prop))
    return bindings


def read(data):
    """Parse a jexg file into a graph dict.

    graph:  version, guid, flags (bit 0 = execution flow), roots [(node index, flags)],
            optional entries [(key, first root, count)] for nonstandard entry tables, nodes, and the raw header
            words (hash20, unk24, type_hash, unk5c, hash64, root_head, tail_hash).
    node:   type, app (bool), props [(slot, type, value)],
            inputs [{dst_slot, src, src_slot, dst_type, src_type}], outputs [(slot, type)],
            exits [{dst, dst_slot, src_slot}] in execution order, extra (bytes, optional),
            guid, and raw words kind, k0, f14, f18, f34.
    """
    b = memoryview(data)
    u8 = lambda o: b[o]
    u16 = lambda o: struct.unpack_from('<H', b, o)[0]
    u32 = lambda o: struct.unpack_from('<I', b, o)[0]
    u64 = lambda o: struct.unpack_from('<Q', b, o)[0]
    if bytes(b[4:8]) != b'jexg':
        raise ValueError('not a jntexprgraph file')
    if len(b) < 0x30:
        raise ValueError('truncated JXG header')
    if b[0x26] > 1:
        raise ValueError('multi-graph JXG requires jxg_multi.split before single-graph editing')
    g, tail = u64(0x10), u64(0x18)
    if g < 0x30 or g + 0x38 > tail or tail + 0x20 > len(b):
        raise ValueError('invalid JXG header or tail')
    G = dict(version=u32(0), hash20=u32(0x20), unk24=(u16(0x24), u16(0x26)), guid=_guid(b, g))
    off_roots, off_head, off_nodes = u64(g + 0x10), u64(g + 0x18), u64(g + 0x20)
    G['type_hash'], G['unk5c'] = u32(g + 0x28), u16(g + 0x2C)
    n_native, n_app, G['flags'] = struct.unpack_from('<HHH', b, g + 0x2E)
    G['hash64'] = u32(g + 0x34)
    if max(n_native, n_app) > 0x2000 or off_nodes + 0x38 * (n_native + n_app) > tail:
        raise ValueError('invalid JXG node table')

    def node_ref(v):
        if (v & 0x1FFF) >= (n_app if v & _APP_BIT else n_native):
            raise ValueError('invalid JXG node reference 0x%04x' % v)
        return (v & 0x1FFF) + (n_native if v & _APP_BIT else 0)

    if off_roots < g + 0x38 or off_head + 8 * G['unk5c'] > off_nodes:
        raise ValueError('invalid JXG entry table')
    entries = [struct.unpack_from('<IHH', b, off_head + 8 * i) for i in range(G['unk5c'])]
    n_roots = max((start + count for _, start, count in entries), default=0)
    if off_roots + 2 * n_roots > off_head:
        raise ValueError('invalid JXG root list')
    G['root_head'] = bytes(b[off_head:off_head + 6]) if entries else b''
    if entries != ([(0, 0, n_roots)] if n_native + n_app else []):
        G['entries'] = entries
    G['roots'] = [(node_ref(u16(off_roots + 2 * i)), u16(off_roots + 2 * i) & _ROOT_FLAGS) for i in range(n_roots)]

    nodes = []
    for i in range(n_native + n_app):
        o = off_nodes + 0x38 * i
        link0, ptype, pdata, f14, f18, extra = struct.unpack_from('<IIIIII', b, o + 8)
        k0, n_in, n_prop, n_exit = b[o + 0x28:o + 0x2C]
        nd = dict(type=type_name(u32(o + 0x30)), app=i >= n_native, kind=u16(o + 0x2C),
                  k0=k0, f14=f14, f18=f18, f34=u32(o + 0x34))
        if u32(o + 0x24) != i:
            raise ValueError('node %d stores index %d' % (i, u32(o + 0x24)))
        props, po = [], pdata
        for j in range(n_prop):
            slot, t = u8(ptype + 3 * j), u8(ptype + 3 * j + 1)
            props.append((slot, _vt(t), _unpack_value(b, po, t)))
            po += _VALUE_SIZE[t]
        nd['props'] = props
        nd['inputs'] = []
        for j in range(n_in):
            src, dst_slot, src_slot, dst_t, src_t = struct.unpack_from('<HBBBB', b, link0 + 6 * j)
            nd['inputs'].append(dict(dst_slot=dst_slot, src=node_ref(src), src_slot=src_slot,
                                     dst_type=_vt(dst_t), src_type=_vt(src_t)))
        exit0 = u32(o + 0x20)
        if n_exit and (exit0 < off_nodes + 0x38 * (n_native + n_app) or exit0 + 4 * n_exit > tail):
            raise ValueError('invalid execution exits on node %d' % i)
        nd['exits'] = []
        for j in range(n_exit):
            ref, dst_slot, src_slot = struct.unpack_from('<HBB', b, exit0 + 4 * j)
            edge = dict(dst=node_ref(ref), dst_slot=dst_slot, src_slot=src_slot)
            if ref & _ROOT_FLAGS:
                edge['flags'] = ref & _ROOT_FLAGS
            nd['exits'].append(edge)
        if extra:
            if extra + u16(o + 0x2E) > tail:
                raise ValueError('invalid extra data on node %d' % i)
            nd['extra'] = bytes(b[extra:extra + u16(o + 0x2E)])
        nodes.append(nd)

    # Tail: graph guid, then per node its editor guid and declared output slots.
    G['tail_hash'] = u32(tail + 0x18)
    ent = u64(tail + 0x10)
    for i, nd in enumerate(nodes):
        e = ent + 0x20 * i
        nd['guid'] = _guid(b, e)
        p, n = u64(e + 0x10), u64(e + 0x18)
        nd['outputs'] = [(u8(p + 2 * j), _vt(u8(p + 2 * j + 1))) for j in range(n)]
    G['nodes'] = nodes
    return G


def write(G):
    """Serialise a graph dict from `read` (or one built the same way)."""
    if (G['unk24'][1] & 0xff) > 1:
        raise ValueError('use jxg_multi.pack for more than one graph')
    nodes = G['nodes']
    n = len(nodes)
    n_native = sum(1 for nd in nodes if not nd['app'])
    if any(nd['app'] for nd in nodes[:n_native]):
        raise ValueError('app nodes must come after all native nodes')
    if max(n_native, n - n_native) > 0x2000:
        raise ValueError('JXG node index exceeds 13 bits')

    def node_ref(i):
        if not 0 <= i < n:
            raise ValueError('invalid JXG node index %d' % i)
        return i if i < n_native else _APP_BIT | (i - n_native)

    out = bytearray()

    def put(off, data):
        if len(out) < off + len(data):
            out.extend(bytes(off + len(data) - len(out)))
        out[off:off + len(data)] = data

    g = 0x30
    put(0, struct.pack('<I4sQQ', G['version'], b'jexg', 0, g))
    put(0x20, struct.pack('<IHHQ', G['hash20'], *G['unk24'], 0))
    put(g, uuid.UUID(G['guid']).bytes_le)
    off_roots = g + 0x38
    entries = G.get('entries')
    if entries is None:
        key, start = struct.unpack('<IH', bytes(G['root_head']).ljust(6, b'\0'))
        entries = [(key, start, len(G['roots']) - start)] if n else []
    if (any(min(start, count) < 0 for _, start, count in entries) or
            max((start + count for _, start, count in entries), default=0) != len(G['roots'])):
        raise ValueError('entry table does not match JXG roots')
    off_head = _align(off_roots + 2 * len(G['roots']), 4)
    off_nodes = _align(off_head + 8 * len(entries), 8)
    put(g + 0x10, struct.pack('<QQQIHHHHI', off_roots, off_head, off_nodes, G['type_hash'], len(entries),
                              n_native, n - n_native, G.get('flags', 0), G['hash64']))
    for i, (idx, flags) in enumerate(G['roots']):
        if flags & ~_ROOT_FLAGS:
            raise ValueError('invalid JXG root flags')
        put(off_roots + 2 * i, struct.pack('<H', node_ref(idx) | flags))
    for i, entry in enumerate(entries):
        put(off_head + 8 * i, struct.pack('<IHH', *entry))

    cur = off_nodes + 0x38 * n
    ptype = {}
    for i, nd in enumerate(nodes):
        if nd['props']:
            ptype[i] = cur
            for slot, t, _ in nd['props']:
                put(cur, bytes((slot, _vt_id(t), _vt_id(t))))
                cur += 3
    cur = _align(cur, 4)
    pdata = {}
    for i, nd in enumerate(nodes):
        if nd['props']:
            pdata[i] = cur
            for _, t, v in nd['props']:
                d = _pack_value(_vt_id(t), v)
                put(cur, d)
                cur += len(d)
    cur = _align(cur, 8)
    links = {}
    for i, nd in enumerate(nodes):
        links[i] = cur
        for l in nd['inputs']:
            put(cur, struct.pack('<HBBBB', node_ref(l['src']), l['dst_slot'], l['src_slot'],
                                 _vt_id(l['dst_type']), _vt_id(l['src_type'])))
            cur += 6
        exits = nd.get('exits', ())
        if len(exits) > 255 or (nd.get('k3') and nd['k3'] != len(exits)):
            raise ValueError('invalid execution exit count on node %d' % i)
        for edge in exits:
            flags = edge.get('flags', 0)
            if flags & ~_ROOT_FLAGS or not all(0 <= edge[k] <= 255 for k in ('src_slot', 'dst_slot')):
                raise ValueError('invalid execution exit on node %d' % i)
            put(cur, struct.pack('<HBB', node_ref(edge['dst']) | flags, edge['dst_slot'], edge['src_slot']))
            cur += 4
        if nd['inputs'] or exits:
            cur = _align(cur, 8)
    cur = _align(cur, 16)
    extra = {}
    for i, nd in enumerate(nodes):
        if nd.get('extra'):
            extra[i] = cur
            put(cur, nd['extra'])
            cur = _align(cur + len(nd['extra']), 16)
    tail = _align(cur, 16)

    for i, nd in enumerate(nodes):
        o = off_nodes + 0x38 * i
        put(o, struct.pack('<QIIIIII', 0, links[i], ptype.get(i, 0), pdata.get(i, 0),
                           nd.get('f14', 0), nd.get('f18', 0), extra.get(i, 0)))
        put(o + 0x20, struct.pack('<II4BHHII', links[i] + 6 * len(nd['inputs']), i,
                                  nd.get('k0', 0), len(nd['inputs']), len(nd['props']), len(nd.get('exits', ())),
                                  nd['kind'], len(nd.get('extra', b'')), type_hash(nd['type']), nd.get('f34', 0)))

    put(0x18, struct.pack('<Q', tail))
    ent = tail + 0x20
    put(tail, uuid.UUID(G['guid']).bytes_le + struct.pack('<QII', ent, G['tail_hash'], 0))
    cur = ent + 0x20 * n
    for i, nd in enumerate(nodes):
        cur = _align(cur, 4)
        put(ent + 0x20 * i, uuid.UUID(nd['guid']).bytes_le + struct.pack('<QQ', cur, len(nd['outputs'])))
        for slot, t in nd['outputs']:
            put(cur, bytes((slot, _vt_id(t))))
            cur += 2
    put(cur, b'')
    return bytes(out)


def describe(G, joint_name=None):
    """Readable listing; `joint_name(hash) -> str | None` names int props that look like hashes."""
    lines = ['execution flow'] if G.get('flags', 0) & EXEC_FLOW else []
    for i, nd in enumerate(G['nodes']):
        outs = ', '.join('%d:%s' % o for o in nd['outputs'])
        root = ' root' if any(r == i for r, _ in G['roots']) else ''
        lines.append('[%d] %s%s  -> (%s)' % (i, nd['type'].rsplit('.', 1)[-1], root, outs))
        for slot, t, v in nd['props']:
            if isinstance(v, float):
                v = round(v, 4)
            elif isinstance(v, tuple):
                v = tuple(round(x, 4) for x in v)
            elif t == 'int' and joint_name and abs(v) > 0xFFFF:
                v = joint_name(v & 0xFFFFFFFF) or '%08x' % (v & 0xFFFFFFFF)
            lines.append('    %3d = %s   (%s)' % (slot, v, t))
        for l in nd['inputs']:
            lines.append('    %3d <- [%d].%d   (%s)' % (l['dst_slot'], l['src'], l['src_slot'], l['dst_type']))
        for edge in nd.get('exits', ()):
            lines.append('    exec %d -> [%d].%d' % (edge['src_slot'], edge['dst'], edge['dst_slot']))
        if nd.get('extra'):
            lines.append('    extra ' + nd['extra'].hex(' '))
    return '\n'.join(lines)
