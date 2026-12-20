"""
jxg_nodes.py
------------
What the add-on knows about JointExprGraph node types, and graph edits that keep
a graph dict from jxg_format writable.

The slot catalog (data/jxg_nodes.json, built by tools/build_jxg_nodes.py) lists
the slots shipped files use for each type.  Slot names below are only the ones
with a known meaning; `certain` is True where the node's code in the game was read
(docs/jntexprgraph.md), False where the name is inferred from use.

Managed nodes (`app.*`) are game C# classes.  Their parameters are opaque to the
add-on: edits keep their props, extra data and outputs exactly as read; only
links into and out of them can change.

No `bpy` import, so it stays testable without Blender.
"""

import json
import uuid

import jxg_format
from hashing.mmh3.pymmh3 import hashUTF8

_catalog = None


def catalog():
    """type name -> {'hash', and for corpus types 'kind', 'count', 'inputs', 'outputs'}."""
    global _catalog
    if _catalog is None:
        with open(jxg_format.NODES_PATH, encoding='utf-8') as f:
            _catalog = json.load(f)
    return _catalog


def is_managed(type_name):
    return not type_name.startswith('via.')


def short_name(type_name):
    return type_name.rsplit('.', 1)[-1]


def input_slots(type_name):
    """[(slot, type, source)] from the corpus or a verified script-only template."""
    if type_name in _SCRIPT:
        return list(_SCRIPT[type_name][1])
    return [tuple(s) for s in catalog().get(type_name, {}).get('inputs', [])]


def output_slots(type_name):
    if type_name in _SCRIPT:
        return list(_SCRIPT[type_name][2])
    return [tuple(s) for s in catalog().get(type_name, {}).get('outputs', [])]


def creatable_types():
    """Native types the catalog has full slot information for."""
    return sorted({n for n, e in catalog().items() if 'kind' in e and not is_managed(n)}
                  | (set(_SCRIPT) - {_RBF}) | {_ACCESS, _FIND})


# ------------------------------------------------------------------ slot names

_JOINT_IN = {0: ('joint', True), 1: ('lod', True), 2: ('space', True), 3: ('rot_order', True),
             5: ('unit', True), 6: ('rot_unit', True)}
_JOINT_VALUE = {10: ('position', True), 11: ('rotation', True), 12: ('scale', True), 13: ('euler', True),
                20: ('x', True), 21: ('y', True), 22: ('z', True)}
_BINARY = ('FloatAddNode', 'FloatSubNode', 'FloatMulNode', 'FloatDivNode', 'FloatMinNode',
           'Vec3AddNode', 'Vec3SubNode', 'Vec3MulNode', 'QuatMulNode')
# app.expr_node.SkirtSubJointNode: its C# fields in declaration order are its slots
_SKIRT_SUB = {0: 'sel_parent_jnt', 1: 'L_MOT_jnt', 2: 'R_MOT_jnt', 3: 'L_MOT_jnt_upper_point',
              4: 'R_MOT_jnt_upper_point', 5: 'L_MOT_jnt_lower_point', 6: 'R_MOT_jnt_lower_point',
              7: 'keep_1_range', 8: 'leg_length', 9: 'cone_angle', 11: 'L_leg_vector_offset_angle',
              12: 'R_leg_vector_offset_angle', 13: 'compare_vector_limit_angle'}


# Input slots whose meaning the preview models (modules/jxg_eval.py); (name, certain)
_INPUTS = {
    'FloatValueNode': {0: ('value', True)},
    'Vec3ValueNode': {0: ('value', True)},
    'QuatValueNode': {0: ('value', True)},
    'CyclicalAngleNode': {1: ('period', True)},
    'SinWaveNode': {1: ('period', True), 2: ('low', True), 3: ('high', True)},
    'CosWaveNode': {1: ('period', True), 2: ('low', True), 3: ('high', True)},
    'SawToothWaveNode': {1: ('period', True), 2: ('start', True), 3: ('end', True)},
    'FloatMapNode': {0: ('input', True), 1: ('in_min', True), 2: ('in_max', True), 3: ('out_min', True),
                     4: ('out_max', True), 5: ('clamp', True)},
    'FloatSwitchNode': {0: ('condition', True), 1: ('if_false', True), 2: ('if_true', True)},
    'FloatEaseCurveNode': {0: ('start', True), 1: ('end', True), 2: ('t', True)},
    'FloatClampNode': {0: ('value', True), 1: ('minimum', True), 2: ('maximum', True)},
    'MaFloatRemapNode': {0: ('input', True), 1: ('in_points', True), 2: ('out_points', True),
                         3: ('interpolation', True), 4: ('use_mid', True)},
    'QuatSlerpNode': {0: ('a', True), 1: ('b', True), 2: ('t', True)},
    'FloatSumNode': {1: ('count', True)},
    'FloatMathCodeNode': {1: ('count', True)},
    'FloatAbsNode': {1: ('value', True)},
    'CosNode': {1: ('value', True), 2: ('degrees', True)},
    'Rad2DegNode': {1: ('value', True)},
    'KeyFrameCurveNode': {0: ('input', True)},
    'MaFloatMathNode': {0: ('operation', True), 2: ('a', True), 3: ('b', True)},
    'JointGetLocalCoordNode': {4: ('use_base', True)},
    'Vec3NormalizeNode': {0: ('value', True)},
    'QuatInverseNode': {0: ('value', True)},
    'Vec3TransformNode': {0: ('vector', True), 1: ('rotation', True)},
    'Vec3ToFloat3Node': {0: ('value', True)},
    'Float3ToVec3Node': {1: ('x', True), 2: ('y', True), 3: ('z', True)},
    'QuatToEulerFloat3Node': {3: ('rotation', True), 4: ('rot_order', True)},
}
_OUTPUTS = {
    'MaFloatMathNode': {1: ('result', True), 2: ('a', True), 3: ('b', True)},
    'Vec3ToFloat3Node': {1: ('x', True), 2: ('y', True), 3: ('z', True)},
    'QuatToEulerFloat3Node': {0: ('x', True), 1: ('y', True), 2: ('z', True)},
}


def slot_name(type_name, side, slot):
    """(name, certain) for an input ('in') or output ('out') slot, or (None, False)."""
    short = short_name(type_name)
    if short == 'JointGetVelocityNode' and side == 'out' and slot == 10:
        return ('velocity', True)
    if short == 'MaEulerConstraintNode':
        if side == 'out' and 0 <= slot <= 3:
            return (('euler', 'x', 'y', 'z')[slot], True)
        if side == 'in' and 4 <= slot <= 8:
            return (('rotation', 'rot_order', 'angle_mode', 'count', 'combine_mode')[slot-4], True)
        group, k = divmod(slot, 10)
        if side == 'in' and 1 <= group <= 32 and k <= 3:
            return ('%s_%d' % (('xyz', 'x', 'y', 'z')[k], group-1), True)
    if short == 'ExprMeshSetMaterialNode':
        if side == 'in' and slot in (0, 1):
            return ('count' if slot == 0 else 'use_layer_blend', True)
        group, k = divmod(slot, 10)
        if 1 <= group <= 10 and (0 if side == 'in' else 2) <= k <= 6:
            label = ('material_hash', 'parameter_hash', 'xyzw', 'x', 'y', 'z', 'w')[k]
            return (f'{label}_{group-1}', True)
    if type_name.startswith('via.motion.exprgraph.Joint') or short in (
            'MaGetConstraintScaleNode', 'MaSetConstraintScaleNode'):
        if side == 'in' and slot in _JOINT_IN:
            return _JOINT_IN[slot]
        if slot in _JOINT_VALUE:
            return _JOINT_VALUE[slot]
    if short in _BINARY:
        if side == 'in' and slot in (0, 1):
            return ('ab'[slot], True)
        if side == 'out' and slot == 0:
            return ('result', True)
    if short in ('SkirtSubJointNode', 'SkirtSubJointV2Node'):
        if side == 'in' and slot in _SKIRT_SUB:
            return (_SKIRT_SUB[slot], short == 'SkirtSubJointNode')
        if side == 'out' and slot == 10:
            return ('angle', False)
    table = (_INPUTS if side == 'in' else _OUTPUTS).get(short, {})
    if slot in table:
        return table[slot]
    if side == 'in' and slot >= 10 and short in ('FloatSumNode', 'FloatMathCodeNode'):
        return ('item', False)
    if side == 'out' and slot == 0 and len(output_slots(type_name)) == 1:
        return ('result', True)
    return (None, False)


# ------------------------------------------------------------------ graph edits

def new_graph(*, flow=False):
    return dict(version=6, flags=jxg_format.EXEC_FLOW if flow else 0,
                hash20=0, unk24=(0x595A, 1), guid=str(uuid.uuid4()), type_hash=0x47BEF355,
                unk5c=1, hash64=0, root_head=bytes(6), tail_hash=0, roots=[], nodes=[])


_USERDATA = 'via.userdata.exprgraph.'
_MOTION = 'via.motion.exprgraph.'
_RBF = _MOTION + 'MaRadialBasisFunctionNode'
# Types without full stock templates. Extra templates for authoring and validation.
_SCRIPT = {
    _MOTION + 'JointConeInputNode': (
        1, [(k, 'int', 'prop') for k in (0, 3, 7, 101, 108, 110)] +
        [(4, 'bool', 'prop'), (111, 'bool', 'prop'), (102, 'float', 'both'), (107, 'float', 'both')] +
        [(k, 'vec3', 'both') for k in (13, 105, 106, 109)], [(0, 'float')]),
    _MOTION + 'JointConeDriverNode': (
        1, [(1, 'int', 'prop'), (2, 'int', 'prop'), (3, 'float', 'both'), (4, 'float', 'both')] +
        [(10+k, 'int' if k%4 == 3 else 'float', 'prop' if k%4 == 3 else 'both') for k in range(61*4)],
        [(0, 'float')]),
    _MOTION + 'JointDriverVec3Node': (
        1, [(1, 'int', 'prop'), (2, 'int', 'prop'), (3, 'vec3', 'both'), (4, 'vec3', 'both')] +
        [(10+k, ('vec3', 'float', 'float', 'float', 'vec3', 'vec3', 'vec3', 'vec3', 'int', 'bool',
                 'vec3', 'vec3')[k%12], 'prop' if k%12 in (8, 9) else 'both') for k in range(20*12)],
        [(0, 'vec3'), (5, 'float'), (6, 'float'), (7, 'float')]),
    _USERDATA + 'EulerFloat3ToQuatNode': (
        5, [(k, 'float', 'both') for k in (1, 2, 3)] + [(4, 'int', 'prop')], [(0, 'quat')]),
    _USERDATA + 'QuatNormalizeNode': (5, [(0, 'quat', 'both')], [(0, 'quat')]),
    _USERDATA + 'QuatLerpNode': (5, [(0, 'quat', 'both'), (1, 'quat', 'both'), (2, 'float', 'both')],
                                [(0, 'quat')]),
    _USERDATA + 'MaFloatChoiceNode': (
        5, [(0, 'int', 'both')] + [(s, 'float', 'both') for s in range(1, 9)], [(0, 'float')]),
    _USERDATA + 'IntValueNode': (5, [(0, 'int', 'both')], [(0, 'int')]),
    _MOTION + 'MaAxisOrthogonalCoordinateNode': (
        1, [(0, 'quat', 'both'), (1, 'int', 'prop')], [(0, 'vec3')] + [(i, 'float') for i in range(1, 6)]),
    'via.sound.exprgraph.SelectGroupIdNode': (1, [], [(0, 'int'), (1, 'int')]),
    'via.sound.exprgraph.SelectIdNode': (1, [], [(0, 'int')]),
    _RBF: (1, [(0, 'int', 'prop'), (1, 'int', 'prop')] +
           [(s, 'float', 'both') for s in range(100, 256)], []),
    _MOTION + 'JointSetLocalCoordNode': (
        1, [(0, 'int', 'prop'), (1, 'int', 'prop'), (10, 'vec3', 'both'), (11, 'quat', 'link'),
            (12, 'vec3', 'both')], []),
    _MOTION + 'MaSetConstraintScaleNode': (
        1, [(0, 'int', 'prop'), (1, 'int', 'prop'), (2, 'int', 'prop'), (12, 'vec3', 'both'),
            (20, 'float', 'both'), (21, 'float', 'both'), (22, 'float', 'both')], []),
    _USERDATA + 'Vec4ValueNode': (1, [(0, 'vec4', 'both')], [(0, 'vec4')]),
    _USERDATA + 'Float4ToVec4Node': (5, [(i, 'float', 'both') for i in range(1, 5)], [(0, 'vec4')]),
    _MOTION + 'JointGetVelocityNode': (
        1, [(0, 'int', 'prop'), (2, 'int', 'prop'), (5, 'int', 'prop')],
        [(10, 'vec3'), (20, 'float'), (21, 'float'), (22, 'float')]),
}
for _op, _kind, _arity, _out in (('BoolAnd', 'bool', 2, 'bool'), ('BoolOr', 'bool', 2, 'bool'),
                                 ('BoolNot', 'bool', 1, 'bool'), ('Vec3Dot', 'vec3', 2, 'float'),
                                 ('Vec3Cross', 'vec3', 2, 'vec3'), ('QuatDot', 'quat', 2, 'float')):
    _SCRIPT[_USERDATA + _op + 'Node'] = (
        5, [(i, _kind, 'both') for i in range(_arity)], [(0, _out)])
for _normalize in (False, True):
    _shape = 'ExprMeshSetBlendShape' + ('Normalize' if _normalize else '') + 'Node'
    _SCRIPT[_MOTION + _shape] = (
        1, [(0, 'int', 'prop')] + ([(1, 'int', 'prop')] if _normalize else []) +
        [(10+i, 'float' if i % 2 else 'int', 'both' if i % 2 else 'prop') for i in range(80)],
        [(11+i*2, 'float') for i in range(40)])
for _wave in ('TriangleWaveNode', 'SquareWaveNode'):
    _SCRIPT[_USERDATA + _wave] = (1, [(i, 'float', 'both') for i in (1, 2, 3)], [(0, 'float')])
    _INPUTS[_wave] = _INPUTS['SawToothWaveNode'].copy()
_ACCESS = _USERDATA + 'ExprPropertyAccessNode'
_FIND = _USERDATA + 'FindGameObjectNode'
_FLOW_OUTPUTS = {
    'ExeFlowCtrlIfNode': [], 'ExeFlowCtrlSequentialNode': [], 'ExeFlowCtrlCaseSwitchNode': [],
    'ExeFlowCtrlBitFlagsSequentialNode': [], 'ExeFlowCtrlForLoopNode': [(0, 'int')],
}
_PULL_OUTPUTS = {
    'Vec3LengthNode': [(0, 'float')], 'FloatGreaterNode': [(0, 'bool')],
}


# Explicit control ports live in exits, separate from these typed data slots.
for _name, _inputs in {
        'ExeFlowCtrlIfNode': [(0, 'bool', 'both')],
        'ExeFlowCtrlCaseSwitchNode': [(1, 'int', 'both'), (2, 'int', 'both')],
        'ExeFlowCtrlForLoopNode': [(1, 'int', 'both'), (2, 'int', 'both')],
        'ExeFlowCtrlBitFlagsSequentialNode': [(0, 'int', 'both')],
        'ExeFlowCtrlSequentialNode': [],
        'Vec3LengthNode': [(0, 'vec3', 'both')],
        'FloatGreaterNode': [(0, 'float', 'both'), (1, 'float', 'both')],
}.items():
    _SCRIPT[_USERDATA + _name] = ((1, _inputs, _FLOW_OUTPUTS[_name]) if _name in _FLOW_OUTPUTS
                                 else (5, _inputs, _PULL_OUTPUTS[_name]))
_SCRIPT[_FIND] = (1, [], [(0, 'object')])
_INPUTS['ExeFlowCtrlIfNode'] = {0: ('condition', True)}


def new_property_access(bindings):
    """Bind (slot, component name, property name, type) to the graph owner's native properties.

    Read from the declared output, or connect a matching input to write on execution.
    Slot 255 is reserved for a GameObject link. Both names are narrow, case-sensitive strings.
    """
    bindings = list(bindings)
    node = new_node(_ACCESS)
    if any(t not in ('bool', 'int', 'float', 'vec3', 'vec4', 'quat', 'object') for _, _, _, t in bindings):
        raise ValueError('unsupported PropertyAccess value type')
    node['extra'] = jxg_format.pack_property_access(
        (slot, hashUTF8(component), hashUTF8(prop)) for slot, component, prop, _ in bindings)
    node['outputs'] = [(slot, t) for slot, _, _, t in bindings]
    return node


def new_find_game_object(path):
    """Look up a scene object by its hierarchy path (mode 2)."""
    if not path or '\0' in path:
        raise ValueError('expected a nonempty scene path without embedded NUL')
    node = new_node(_FIND)
    node['extra'] = bytes([2]) + bytes(7) + path.encode('utf-16-le') + bytes(2)
    return node


def new_node(type_name):
    """A node of a catalog type with no props and no links."""
    e = catalog().get(type_name)
    # Verified templates take precedence over partial stock layouts.
    if type_name in _SCRIPT:
        e = dict(kind=_SCRIPT[type_name][0], outputs=_SCRIPT[type_name][2])
    elif type_name == _ACCESS:
        e = dict(kind=1, outputs=[])
    if not e or 'kind' not in e:
        raise KeyError('no slot information for %s' % type_name)
    nd = dict(type=type_name, app=is_managed(type_name), kind=e['kind'], k0=0, exits=[], f14=0, f18=0, f34=0,
              props=[], inputs=[], outputs=[tuple(o) for o in e['outputs']], guid=str(uuid.uuid4()))
    if type_name == _MOTION + 'KeyFrameCurveNode':
        import jxg_curve
        nd['extra'] = jxg_curve.identity()
    return nd


def new_curve(keys, before=0, after=0, flags=None):
    """Build a v6 curve with independent wrap modes and one optional flag per key."""
    import jxg_curve
    nd = new_node(_MOTION + 'KeyFrameCurveNode')
    nd['extra'] = jxg_curve.encode(keys, before, after, flags)
    return nd


def new_rbf(table):
    """Dimensioned, non-affine RBF with weights and optional snap targets."""
    import jxg_rbf
    extra = jxg_rbf.pack(table)
    _, i, o = table.shape
    nd = new_node(_RBF)
    nd.update(extra=extra, props=[(0, 'int', i), (1, 'int', o)],
              outputs=[(200+k, 'float') for k in range(o)])
    return nd


def _validate_rbf(nd):
    import jxg_rbf
    table = jxg_rbf.unpack(nd.get('extra', b''))
    _, inputs, outputs = table.shape
    if nd['props'][:2] != [(0, 'int', inputs), (1, 'int', outputs)]:
        raise ValueError('RBF counts must match the data and precede input values')
    if any(not 100 <= s < 100+inputs or t != 'float' for s, t, _ in nd['props'][2:]):
        raise ValueError('Invalid RBF input value')
    if any(not 100 <= edge['dst_slot'] < 100+inputs or edge['dst_type'] != 'float' for edge in nd['inputs']):
        raise ValueError('Invalid RBF input link')
    if any(not 200 <= s < 200+outputs or t != 'float' for s, t in nd['outputs']):
        raise ValueError('Invalid RBF output')


def default_roots(nodes):
    """Nodes with no outputs, in index order — what 107 of 113 shipped files store.

    The other six store a longer evaluation list that also names math nodes, which
    cannot be rebuilt, so a read graph keeps its own list.
    """
    return [(i, 0x6000 if nd['kind'] == 3 else 0) for i, nd in enumerate(nodes) if not nd['outputs']]


def explicit_roots(G):
    """Preserve the entry list even when comparing an execution graph with bit 0 switched off."""
    return bool(G.get('flags', 0) & jxg_format.EXEC_FLOW or 'entries' in G or
                any(nd.get('exits') for nd in G['nodes']))


def remap_roots(G, roots, new_index):
    """Keep entry ranges in sync when nodes (including roots) disappear."""
    if 'entries' in G:
        offsets = [0]
        for r, _ in roots:
            offsets.append(offsets[-1] + (r in new_index))
        G['entries'] = [(key, offsets[start], offsets[start + count] - offsets[start])
                        for key, start, count in G['entries']]
    G['roots'] = [(new_index[r], f) for r, f in roots if r in new_index]


def _remap(G, order):
    """Reorder G['nodes'] to `order` (old indices), fixing links and roots; dropped nodes vanish."""
    new_index = {old: new for new, old in enumerate(order)}
    nodes = [G['nodes'][i] for i in order]
    for nd in nodes:
        nd['inputs'] = [dict(l, src=new_index[l['src']]) for l in nd['inputs'] if l['src'] in new_index]
        nd['exits'] = [dict(e, dst=new_index[e['dst']]) for e in nd.get('exits', ()) if e['dst'] in new_index]
    remap_roots(G, G['roots'], new_index)
    G['nodes'] = nodes


def remove_node(G, index):
    _remap(G, [i for i in range(len(G['nodes'])) if i != index])


def add_node(G, node, as_root=None):
    """Append `node`, keeping managed nodes after native ones; returns its index."""
    G['nodes'].append(node)
    normalize_order(G)
    i = next(k for k, nd in enumerate(G['nodes']) if nd is node)
    if as_root is None:
        as_root = not node['outputs'] and not (G.get('flags', 0) & jxg_format.EXEC_FLOW or 'entries' in G)
    if as_root:
        G['roots'].append((i, 0x6000 if node['kind'] == 3 else 0))
    return i


def normalize_order(G):
    """Native nodes first, then managed ones, each keeping its relative order (the writer needs this)."""
    n = G['nodes']
    order = [i for i in range(len(n)) if not n[i]['app']] + [i for i in range(len(n)) if n[i]['app']]
    if order != list(range(len(n))):
        _remap(G, order)


def connect_exec(G, src, src_slot, dst, dst_slot=0):
    """Append an ordered execution edge. Only explicit roots run unconditionally in flow mode."""
    if not G.get('flags', 0) & jxg_format.EXEC_FLOW:
        raise ValueError('execution edges require a flow graph')
    if not all(0 <= i < len(G['nodes']) for i in (src, dst)):
        raise ValueError('invalid execution edge node')
    exits = G['nodes'][src].setdefault('exits', [])
    if len(exits) >= 255 or not all(0 <= s <= 255 for s in (src_slot, dst_slot)):
        raise ValueError('invalid execution edge slot or count')
    exits.append(dict(src_slot=src_slot, dst=dst, dst_slot=dst_slot))


def connect(G, src, src_slot, dst, dst_slot, *, dst_type=None):
    """Link output `src_slot` of node `src` to input `dst_slot` of node `dst`, replacing what fed it."""
    out_t = dict(G['nodes'][src]['outputs']).get(src_slot)
    if out_t is None:
        raise ValueError('node %d has no output slot %d' % (src, src_slot))
    nd = G['nodes'][dst]
    if nd['type'] == _ACCESS:
        expected = 'object' if dst_slot == 255 else dict(nd['outputs']).get(dst_slot, out_t)
        if dst_slot == 255 and (out_t != 'object' or dst_type not in (None, 'object')):
            raise ValueError('PropertyAccess slot 255 requires a GameObject')
    elif nd['type'] == _USERDATA + 'ExeFlowCtrlIfNode':
        expected = 'bool'
    else:
        expected = dict((s, t) for s, t, _ in input_slots(nd['type'])).get(dst_slot, out_t)
    in_t = dst_type or expected
    nd['props'] = [p for p in nd['props'] if p[0] != dst_slot]
    nd['inputs'] = [l for l in nd['inputs'] if l['dst_slot'] != dst_slot]
    nd['inputs'].append(dict(dst_slot=dst_slot, src=src, src_slot=src_slot, dst_type=in_t, src_type=out_t))


def set_prop(G, index, slot, value_type, value):
    """Give input `slot` a constant, replacing a link into it.  Refused on managed nodes."""
    nd = G['nodes'][index]
    if nd['app']:
        raise ValueError('managed node parameters are kept as read')
    nd['inputs'] = [l for l in nd['inputs'] if l['dst_slot'] != slot]
    props = [p for p in nd['props'] if p[0] != slot]
    props.append((slot, value_type, value))
    nd['props'] = props


# ------------------------------------------------------------------ checks

def validate(G):
    """Problems that would make a written graph wrong: [(code, node index or None, detail)].

    Codes: 'order' managed node before a native one; 'link_src' link from a missing node
    or itself; 'link_slot' link from a slot the source does not declare; 'link_type' source
    type differs from the declared output type; 'double' an input slot fed twice;
    'in_type' value type differs from what shipped files use on that slot; 'root' bad
    root entry; 'cycle' a node recursively pulls itself via data links; 'exec' bad execution edge;
    'property' invalid PropertyAccess bindings; 'rbf' inconsistent RBF table or slots;
    'curve' invalid KeyFrameCurve payload; 'id' wrong sound selector size;
    'unknown_type' type not in the catalog.
    """
    problems = []
    nodes = G['nodes']
    n = len(nodes)
    seen_app = False
    for i, nd in enumerate(nodes):
        if nd['app']:
            seen_app = True
        elif seen_app:
            problems.append(('order', i, None))
        if nd['type'] not in catalog():
            problems.append(('unknown_type', i, nd['type']))
        if nd['type'] in ('via.sound.exprgraph.SelectGroupIdNode', 'via.sound.exprgraph.SelectIdNode'):
            count = 2 if short_name(nd['type']) == 'SelectGroupIdNode' else 1
            if len(nd.get('extra', b'')) != count*4:
                problems.append(('id', i, 'Expected %d ID bytes' % (count*4)))
        if nd['type'] == _MOTION + 'KeyFrameCurveNode':
            import jxg_curve
            try:
                jxg_curve.unpack(nd.get('extra', b''))
            except ValueError as exc:
                problems.append(('curve', i, str(exc)))
        if nd['type'] == _RBF:
            try:
                _validate_rbf(nd)
            except ValueError as exc:
                problems.append(('rbf', i, str(exc)))
        if nd['type'] == _ACCESS:
            try:
                bindings = jxg_format.unpack_property_access(nd.get('extra', b''))
                slots = {s for s, _, _ in bindings}
                if len(slots) != len(bindings) or 255 in slots:
                    raise ValueError('duplicate or reserved property slot')
                if (any(s not in slots for s, _ in nd['outputs']) or
                        any(s not in slots for s, _, _ in nd['props']) or
                        any(l['dst_slot'] not in slots and l['dst_slot'] != 255 for l in nd['inputs'])):
                    raise ValueError('unbound property slot')
                if any(l['dst_slot'] == 255 and (l['dst_type'], l['src_type']) != ('object', 'object')
                       for l in nd['inputs']):
                    raise ValueError('slot 255 requires a GameObject')
            except ValueError as exc:
                problems.append(('property', i, str(exc)))
        exits = nd.get('exits', ())
        if len(exits) > 255:
            problems.append(('exec', i, len(exits)))
        for edge in exits:
            if (not 0 <= edge['dst'] < n or edge.get('flags', 0) & ~0x6000 or
                    not all(0 <= edge[k] <= 255 for k in ('src_slot', 'dst_slot'))):
                problems.append(('exec', i, edge))
        expect = {s: t for s, t, _ in input_slots(nd['type'])}
        if nd['type'] == _ACCESS:
            expect.update(nd['outputs'])
        fed = [p[0] for p in nd['props']] + [l['dst_slot'] for l in nd['inputs']]
        for s in {s for s in fed if fed.count(s) > 1}:
            problems.append(('double', i, s))
        for s, t, _ in nd['props']:
            if s in expect and expect[s] != t:
                problems.append(('in_type', i, (s, t, expect[s])))
        for l in nd['inputs']:
            if not 0 <= l['src'] < n or l['src'] == i:
                problems.append(('link_src', i, l['src']))
                continue
            outs = dict(nodes[l['src']]['outputs'])
            if l['src_slot'] not in outs:
                problems.append(('link_slot', i, (l['src'], l['src_slot'])))
            elif outs[l['src_slot']] != l['src_type']:
                problems.append(('link_type', i, (l['src'], l['src_slot'], l['src_type'], outs[l['src_slot']])))
            s = l['dst_slot']
            if s in expect and expect[s] != l['dst_type'] and l['dst_type'] != 'any':
                problems.append(('in_type', i, (s, l['dst_type'], expect[s])))
    roots = [r for r, _ in G['roots']]
    for r in roots:
        if not 0 <= r < n or ('entries' not in G and roots.count(r) > 1):
            problems.append(('root', r if 0 <= r < n else None, r))
    # Only explicit, non-pulled FloatValue roots have verified scalar feedback semantics.
    # In flow mode the consumer reads +0x20 without evaluating these sources. Keep checking
    # each root's own input expression and reject self links and all other data cycles.
    registers = set()
    if G.get('flags', 0) & jxg_format.EXEC_FLOW:
        registers = {r for r, f in G['roots'] if f == 0 and 0 <= r < n
                     and nodes[r]['type'] == _USERDATA + 'FloatValueNode'
                     and nodes[r]['kind'] == 1 and not nodes[r]['app']}
    # cycles: depth-first over pull dependencies
    state = [0] * n
    for start in range(n):
        if state[start]:
            continue
        stack = [(start, iter(nodes[start]['inputs']))]
        state[start] = 1
        while stack:
            i, it = stack[-1]
            l = next(it, None)
            if l is None:
                state[i] = 2
                stack.pop()
                continue
            s = l['src']
            if not 0 <= s < n or (s in registers and s != i):
                continue
            if state[s] == 1:
                problems.append(('cycle', i, s))
            elif state[s] == 0:
                state[s] = 1
                stack.append((s, iter(nodes[s]['inputs'])))
    return problems
