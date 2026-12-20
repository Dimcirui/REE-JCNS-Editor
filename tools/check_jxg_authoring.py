"""Blender -b --factory-startup --python-exit-code 1 -P tools/check_jxg_authoring.py"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[1]
assert bpy.app.background, 'Run in a dedicated background Blender process'
if os.environ.get('JXG_INSTALLED'):
    addon = sys.modules['bl_ext.user_default.ree_jcns_editor']
else:
    spec = importlib.util.spec_from_file_location('jcns_author_check', ROOT / '__init__.py')
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
ed = addon.jxg_editor
logic = ed.logic
jn, fmt = ed.jxg_nodes, ed.jxg_format
import jxg_eval

P = 'via.userdata.exprgraph.'


def add(tree, name):
    node = tree.nodes.new(ed.NODE_ID)
    ed.setup_node(node, name, jn.output_slots(name))
    node.file_index = tree.next_index
    tree.next_index += 1
    return node


def connect(t, src, a, dst, b):
    t.links.new(src.outputs['out_%s' % a], dst.inputs['in_%s' % b])


def exec_port(n, out, slot):
    return next(s for s in (n.outputs if out else n.inputs) if s.vtype == 'exec' and s.slot == slot)


def check_editor():
    t = ed.graph_to_tree(jn.new_graph(), 'demo')
    db, rev, err = logic.catalog(t)
    assert not err and db['app.Weapon']['_Owner'][0] == 'object'
    assert db['app.HunterCharacter']['_IsWeaponOn'][0] == 'bool'
    print('Catalog', len(db), len(rev))
    with tempfile.TemporaryDirectory() as d:
        file = Path(d) / 'test.csv'
        file.write_text('component,property,read,write\nDemo,_On,bool,bool\n')
        t.logic_csv = str(file)
        assert logic.catalog(t)[0] == {'Demo': {'_On': ('bool', 'bool')}}
        t.logic_csv = ''
    for name in jn.creatable_types():
        n = add(t, name)
        assert n.type_name == name
        t.nodes.remove(n)
    logic.set_flow(t, True)
    owner = add(t, logic.ACCESS)
    state = add(t, logic.ACCESS)
    gate = add(t, P + 'ExeFlowCtrlIfNode')
    saw = add(t, P + 'SawToothWaveNode')
    ed._set_socket_value(saw.inputs['in_1'], 10.)
    ed._set_socket_value(saw.inputs['in_2'], 0.)
    ed._set_socket_value(saw.inputs['in_3'], 44.)
    logic.change_binding(owner, -1, 0, 'app.Weapon', '_Owner', 'object', 'READ')
    logic.change_binding(state, -1, 2, 'app.HunterCharacter', '_IsWeaponOn', 'bool', 'READ')
    connect(t, owner, 0, state, 255)
    connect(t, state, 2, gate, 0)
    t.links.new(exec_port(gate, True, 0), exec_port(saw, False, 0))
    logic.edit_roots(t, 'ADD', gate, -1, 0)
    logic.change_binding(state, -1, 7, '0x12345678', '0xabcdef01', 'float', 'BOTH')
    ed._set_socket_value(state.inputs['in_7'], .3)
    assert len(t.links) == 3
    data = ed.export_bytes(t)
    graph = fmt.read(data)
    assert graph['nodes'][2]['exits'] == [dict(dst=3, dst_slot=0, src_slot=0)]
    assert graph['nodes'][1]['inputs'][0]['dst_slot'] == 255
    assert graph['nodes'][1]['props'][0][:2] == (7, 'float')
    assert graph['roots'] == [(2, 0)]
    assert ed.export_bytes(ed.graph_to_tree(graph, 'back')) == data
    pg = jxg_eval.preview_graph(graph)
    assert pg['roots'] == [(3, 0)] and graph['roots'] == [(2, 0)]
    st = {}
    jxg_eval.evaluate(pg, jxg_eval.Skeleton({}), .5, st, .5)
    assert st[saw.guid] == .5
    try:
        logic.change_binding(state, 2, 3, 'app.HunterCharacter', '_IsWeaponOn', 'bool', 'READ')
        raise AssertionError('linked binding changed')
    except ValueError:
        pass
    state.inputs['in_7'].use_value = False
    logic.change_binding(state, 7, 7, '', '', 'bool', 'REMOVE')
    assert len(t.links) == 3
    t.links.remove(exec_port(gate, True, 0).links[0])
    assert not ed.tree_to_graph(t)['nodes'][2]['exits']
    logic.edit_roots(t, 'ADD', saw, 0, 1)
    logic.edit_roots(t, 'MOVE', saw, 1, 0)
    assert ed.tree_to_graph(t)['roots'] == [(3, 0), (2, 0)]
    logic.edit_roots(t, 'REMOVE', saw, 0, 0)
    logic.set_flow(t, False)
    assert not logic.flow(t)
    print('Flow, preview, binding and menu checks passed')


def check_local():
    base = ROOT / 'artifacts/JXGResearch'
    for folder in ('hope_draw_only', 'hope_swing'):
        path = base / folder / 'it0000_0004_0.jntexprgraph.6'
        if not path.exists():
            continue
        data = path.read_bytes()
        graph = fmt.read(data)
        ref = ed.graph_to_tree(graph, folder)
        assert ed.export_bytes(ref) == data
        if folder == 'hope_draw_only':
            from hashing.mmh3.pymmh3 import hashUTF16
            j = (None, jxg_eval.ZERO3, jxg_eval.IDQ, jxg_eval.ZERO3, jxg_eval.IDQ)
            skel = jxg_eval.Skeleton({hashUTF16('Tooth_%02d' % i) & 0xffffffff: j for i in range(1, 45)})
            pg = jxg_eval.preview_graph(graph)
            state = {}
            a = jxg_eval.evaluate(pg, skel, .1, state, .1)
            b = jxg_eval.evaluate(pg, skel, .2, state, .1)
            assert len(a.writes) == len(b.writes) == 44 and a.writes != b.writes
            assert not b.unsupported, b.unsupported
            assert fmt.write(graph) == data
        # Rebuild the additional logic using the same templates and ports as Shift+A.
        raw = fmt.read(data)
        raw['nodes'] = raw['nodes'][:221]
        raw['roots'] = jn.default_roots(raw['nodes'])
        raw['flags'] = 0
        if folder == 'hope_swing':
            raw['nodes'][0] = jn.new_node(P+'SawToothWaveNode')
        t = ed.graph_to_tree(raw, folder+'_author')
        logic.set_flow(t, True)
        items = ed.jxg_nodes_of(t)
        for i, nd in enumerate(graph['nodes']):
            if i < 221 and not (folder == 'hope_swing' and i == 0):
                continue
            if i == 0:
                n = items[0]
                ed.setup_node(n, nd['type'], nd['outputs'])
            else:
                n = add(t, nd['type'])
                items.append(n)
            n.kind = nd['kind']
            n.guid = nd['guid']
            if n.type_name == logic.ACCESS:
                for slot, c, p in fmt.unpack_property_access(nd['extra']):
                    logic.change_binding(n, -1, slot, *logic.names(n, c, p), dict(nd['outputs'])[slot], 'READ')
            for slot, _, value in nd['props']:
                ed._set_socket_value(n.inputs['in_%d' % slot], value)
        for i, nd in enumerate(graph['nodes']):
            if folder == 'hope_swing' or i >= 221:
                for link in nd['inputs']:
                    connect(t, items[link['src']], link['src_slot'], items[i], link['dst_slot'])
            for e in nd['exits']:
                t.links.new(exec_port(items[i], True, e['src_slot']), exec_port(items[e['dst']], False, e['dst_slot']))
        logic.edit_roots(t, 'CURVES', None, 0, 0)
        for i, _ in reversed(graph['roots'][:-220]):
            logic.edit_roots(t, 'ADD', items[i], 0, 0)
        back = fmt.read(ed.export_bytes(t))
        assert back['roots'] == graph['roots']
        for i, (a, b) in enumerate(zip(back['nodes'], graph['nodes'])):
            assert a == b, (i, a['type'], [k for k in a if a[k] != b[k]])
        assert ed.export_bytes(t) == data
        print('Rebuilt', folder, len(data))


def check_operators():
    ctx = bpy.context
    area = next(a for a in ctx.screen.areas if a.type == 'VIEW_3D')
    area.type = 'NODE_EDITOR'
    area.ui_type = ed.TREE_ID
    t = ed.graph_to_tree(jn.new_graph(), 'operator-test')
    t.use_fake_user = True
    area.spaces.active.node_tree = t
    region = next(r for r in area.regions if r.type == 'WINDOW')
    with ctx.temp_override(area=area, region=region):
        ops = bpy.ops.jcns
        def make(name):
            assert ops.add_jxg_node(type_name=name) == {'FINISHED'}
            n = ed.jxg_nodes_of(t)[-1]
            t.nodes.active = n
            return n
        assert ops.jxg_flow_edit(action='FLOW') == {'FINISHED'}
        a = make(logic.ACCESS)
        assert ops.jxg_binding(guid=a.guid, component='app.Weapon', prop='_Owner',
                               slot=0, dtype='object', mode='READ') == {'FINISHED'}
        b = make(logic.ACCESS)
        assert ops.jxg_binding(guid=b.guid, component='app.HunterCharacter', prop='_IsWeaponOn',
                               slot=2, dtype='bool', mode='READ') == {'FINISHED'}
        connect(t, a, 0, b, 255)
        cond = make(P+'ExeFlowCtrlIfNode')
        connect(t, b, 2, cond, 0)
        assert ops.jxg_flow_edit(action='ADD') == {'FINISHED'}
        clock = make(P+'SawToothWaveNode')
        t.links.new(exec_port(cond, True, 0), exec_port(clock, False, 0))
        assert ops.jxg_flow_edit(action='NEW_OUT') == {'FINISHED'}
        assert len([s for s in clock.outputs if s.vtype == 'exec']) == 2
        assert ops.jxg_custom(type_name='via.motion.exprgraph.ExpMapToQuatNode') == {'FINISHED'}
        custom = t.nodes.active
        assert ops.jxg_slot(slot=3, output=True, dtype='quat') == {'FINISHED'}
        assert custom.outputs['out_3'].vtype == 'quat'
        assert ops.jxg_slot(slot=3, output=True, remove=True) == {'FINISHED'}
        t.nodes.remove(custom)
        for n in t.nodes:
            n.select = n in (clock,cond)
        t.nodes.active = cond
        assert bpy.ops.node.duplicate() == {'FINISHED'}
        copied = ed.jxg_nodes_of(t)[-2:]
        assert len({n.guid for n in t.nodes}) == 6
        assert any(s.is_linked for n in copied for s in n.outputs if s.vtype == 'exec')
        for n in copied:
            t.nodes.remove(n)
        assert ed.tree_to_graph(t)['nodes'][2]['exits'][0]['dst'] == 3
        before = ed.export_bytes(t)
    if bpy.app.background:
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/'test.blend')
            bpy.ops.wm.save_as_mainfile(filepath=path)
            bpy.ops.wm.open_mainfile(filepath=path)
            assert before == ed.export_bytes(bpy.data.node_groups['operator-test'])
    print('Blender operator, duplicate, deletion and .blend persistence passed')


check_editor()
check_local()

check_operators()
