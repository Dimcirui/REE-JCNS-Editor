"""JXG native property bindings and ordered execution ports for Blender."""
import csv
import json
import os
import uuid
from functools import lru_cache
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy.types import Operator, Panel

from . import jxg_editor as ed
from .modules_shim import T
import jxg_format as fmt
import jxg_nodes as jn
from hashing.mmh3.pymmh3 import hashUTF8

ACCESS = 'via.userdata.exprgraph.ExprPropertyAccessNode'
FIND = 'via.userdata.exprgraph.FindGameObjectNode'
TYPES = [(v, 'GameObject' if v == 'object' else v, '') for v in fmt.VALUE_TYPES.values() if v != 'any']
KNOWN = {v for v, _, _ in TYPES}


def short(n):
    return jn.short_name(n.type_name)


def identifier(text):
    text = text.strip()
    if not text:
        raise ValueError(T('editors.logic.empty'))
    if text.lower().startswith('0x'):
        val = int(text, 16)
        if not 0 <= val <= 0xffffffff:
            raise ValueError(text)
        return val
    return hashUTF8(text) & 0xffffffff


@lru_cache(maxsize=4)
def load_catalog(path, mtime):
    by_name, by_hash = {}, {}
    with open(path, encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not {'component', 'property'} <= set(reader.fieldnames or ()):
            raise ValueError('CSV: component, property, read, write')
        for row in reader:
            c, p = row['component'].strip(), row['property'].strip()
            types = row.get('read') or '', row.get('write') or ''
            by_name.setdefault(c, {})[p] = types
            by_hash[identifier(c), identifier(p)] = c, p
    return by_name, by_hash, ''


def catalog(tree):
    try:
        path = (bpy.path.abspath(tree.logic_csv) if tree.logic_csv else
                str(Path(fmt.NODES_PATH).with_name('jxg_properties.csv')))
        return load_catalog(path, os.stat(path).st_mtime_ns)
    except (OSError, ValueError, AttributeError, csv.Error) as exc:
        return {}, {}, str(exc)


def bindings(n):
    if not n.extra_hex:
        return []
    try:
        return fmt.unpack_property_access(bytes.fromhex(n.extra_hex))
    except ValueError:
        # Keep malformed extras visible for diagnostics. Validation rejects export.
        return []


def names(n, component, prop):
    saved = json.loads(n.binding_names or '{}')
    return saved.get('%08X.%08X' % (component, prop)) or catalog(n.id_data)[1].get(
        (component, prop), ('0x%08X' % component, '0x%08X' % prop))


def title(n, slot):
    if slot == 255:
        return 'Target'
    for k, c, p in bindings(n):
        if k == slot:
            return '%s [%d]' % (names(n, c, p)[1], k)
    return '#%d' % slot


def flow(tree):
    return bool(json.loads(tree.header_json or '{}').get('flags', 0) & fmt.EXEC_FLOW)


def port(n, output, slot, flags=0):
    sockets = n.outputs if output else n.inputs
    if not output:
        for s in sockets:
            if s.vtype == 'exec' and s.slot == slot:
                return s
    s = sockets.new('JCNS_JXG_SocketExec', 'Exec')
    s.slot = slot
    s.edge_flags = flags
    s.link_limit = 1 if output else 4095
    s.display_shape = 'DIAMOND'
    return s


def init_ports(n, edges=()):
    n["jxg_ports"] = True
    port(n, False, 0)
    kind = short(n)
    if kind.endswith('ForLoopNode'):
        port(n, False, 12)
    for edge in edges:
        port(n, True, edge['src_slot'], edge.get('flags', 0))
    defaults = {'ExeFlowCtrlIfNode': [0, 1], 'ExeFlowCtrlSequentialNode': [10, 11],
                'ExeFlowCtrlCaseSwitchNode': [9, 10, 11], 'ExeFlowCtrlBitFlagsSequentialNode': [10, 11]}
    for slot in defaults.get(kind, [0]):
        if not any(s.vtype == 'exec' and s.slot == slot for s in n.outputs):
            port(n, True, slot)


def draw_port(s, n, layout):
    label = 'Exec'
    if s.is_output and short(n) == 'ExeFlowCtrlIfNode':
        label = {0: 'True', 1: 'False'}.get(s.slot, label)
    if not s.is_output and short(n).endswith('ForLoopNode') and s.slot == 12:
        label = 'Break'
    layout.label(text='%s [%d]' % (label, s.slot))


def import_edges(tree, made, graph):
    for n, nd in zip(made, graph['nodes']):
        if nd['type'] == ACCESS and not n.inputs.get('in_255'):
            sock = n.inputs.new('JCNS_JXG_SocketObject', 'Target', identifier='in_255')
            sock.slot = 255
        if graph['flags'] & fmt.EXEC_FLOW or nd['exits']:
            init_ports(n, nd['exits'])
    for n, nd in zip(made, graph['nodes']):
        outputs = [s for s in n.outputs if s.vtype == 'exec']
        for edge, s in zip(nd['exits'], outputs):
            tree.links.new(s, port(made[edge['dst']], False, edge['dst_slot']))


def execution_edges(tree, index):
    # Never mix white execution links with data input records. Preserve outlet order,
    # including repeated slot numbers and multiple edges into the same node.
    by_socket = {}
    for link in tree.links:
        if link.to_node.bl_idname != ed.NODE_ID:
            continue
        dst, src = link.to_socket, ed._real_source(link)
        if src is None:
            continue
        if (src.vtype == 'exec') != (dst.vtype == 'exec'):
            raise ValueError(T('editors.logic.cross'))
        if src.vtype == 'exec':
            edge = dict(src_slot=src.slot, dst_slot=dst.slot, dst=index[dst.node.as_pointer()])
            if src.edge_flags:
                edge['flags'] = src.edge_flags
            by_socket.setdefault(src.as_pointer(), []).append(edge)
        elif (src.vtype == 'object') != (dst.vtype == 'object') and 'any' not in (src.vtype, dst.vtype):
            raise ValueError(T('editors.logic.object'))
    return by_socket


def set_flow(tree, enabled):
    g = ed.tree_to_graph(tree)
    if enabled == flow(tree):
        return
    if not enabled and (any(n['exits'] for n in g['nodes']) or 'entries' in g):
        raise ValueError(T('editors.logic.unlink'))
    h = json.loads(tree.header_json or '{}')
    h['flags'] = (g['flags'] | fmt.EXEC_FLOW) if enabled else (g['flags'] & ~fmt.EXEC_FLOW)
    nodes = ed.jxg_nodes_of(tree)
    tree.roots_json = json.dumps([(nodes[r].guid, f) for r, f in g['roots']])
    tree.roots_default = not enabled and g['roots'] == jn.default_roots(g['nodes'])
    tree.header_json = json.dumps(h)
    for n in nodes:
        if enabled:
            if not n.get('jxg_ports', False):
                init_ports(n)
        else:
            for sockets in (n.inputs, n.outputs):
                for s in list(sockets):
                    if s.vtype == 'exec':
                        sockets.remove(s)


def root_rows(tree):
    lookup = {n.guid: n for n in ed.jxg_nodes_of(tree)}
    return [(lookup[key], flag) for key, flag in json.loads(tree.roots_json) if key in lookup]


def edit_roots(tree, action, n, i, dest):
    rows = root_rows(tree)
    if 'entries' in json.loads(tree.header_json or '{}'):
        raise ValueError(T('editors.logic.entries'))
    if action == 'ADD':
        if any(a == n for a, _ in rows):
            raise ValueError(T('editors.logic.duplicate'))
        rows.insert(min(dest, len(rows)), (n, 0x6000 if n.kind == 3 else 0))
    elif action == 'REMOVE':
        rows.pop(i)
    elif action == 'MOVE':
        rows.insert(min(dest, len(rows)-1), rows.pop(i))
    elif action == 'CURVES':
        # Opt-in bulk scheduling for an ordinary baked graph. Never add clocks here.
        curves = [a for a in ed.jxg_nodes_of(tree) if short(a) == 'KeyFrameCurveNode'
                  and not any(old == a for old, _ in rows)
                  and not any(s.vtype == 'exec' and s.is_linked for s in a.inputs)]
        pos = next((k for k, (a, _) in enumerate(rows) if short(a).startswith('JointSet')), len(rows))
        rows[pos:pos] = [(a, 0) for a in curves]
    tree.roots_default = False
    tree.roots_json = json.dumps([(a.guid, f) for a, f in rows])


def change_binding(n, old, slot, component, prop, dtype, mode):
    entries = bindings(n)
    raw = json.loads(n.raw or '{}')
    outputs = raw.get('outputs', [])
    if mode != 'REMOVE':
        c, p = identifier(component), identifier(prop)
        if any(k == slot and k != old for k, _, _ in entries) or not 0 <= slot < 255:
            raise ValueError(T('editors.logic.slot'))
        if dtype not in KNOWN:
            raise ValueError(dtype)
    if mode != 'REMOVE' and old != slot and (n.inputs.get('in_%d' % slot) or n.outputs.get('out_%d' % slot)):
        raise ValueError(T("editors.logic.slot"))
    if old >= 0 and not any(k == old for k, _, _ in entries):
        raise ValueError(T('editors.logic.slot'))
    # Keep other sockets in place. Blender drops all their links if inputs.clear() is used.
    removed = []
    for is_out, sockets in ((True, n.outputs), (False, n.inputs)):
        s = sockets.get(('out_' if is_out else 'in_') + str(old))
        want = mode == 'BOTH' or mode == ('READ' if is_out else 'WRITE')
        if s and (not want or dtype != s.vtype or slot != old):
            if s.is_linked or getattr(s, 'use_value', False):
                raise ValueError(T('editors.logic.used'))
            removed.append((sockets, s))
    for sockets, s in removed:
        sockets.remove(s)
    entries = [e for e in entries if e[0] != old]
    outputs = [o for o in outputs if o[0] != old]
    if mode != 'REMOVE':
        entries.append((slot, c, p))
        saved = json.loads(n.binding_names or '{}')
        saved['%08X.%08X' % (c, p)] = [component.strip(), prop.strip()]
        n.binding_names = json.dumps(saved)
        for out, sockets in ((True, n.outputs), (False, n.inputs)):
            if mode != 'BOTH' and mode != ('READ' if out else 'WRITE'):
                continue
            key = ('out_' if out else 'in_') + str(slot)
            if not sockets.get(key):
                s = sockets.new(ed._SOCKET_FOR[dtype].bl_idname, prop, identifier=key)
                s.slot = slot
            if out:
                outputs.append([slot, dtype])
    if not n.inputs.get('in_255'):
        n.inputs.new('JCNS_JXG_SocketObject', 'Target', identifier='in_255').slot = 255
    n.extra_hex = fmt.pack_property_access(entries).hex() if entries else ''
    n.raw = json.dumps(dict(raw, outputs=outputs))
    n.link_meta = json.dumps([m for m in json.loads(n.link_meta or '[]') if m[0] != old])


def _tree(ctx):
    return ed._active_tree(ctx)


def _components(self, ctx, text):
    return sorted(catalog(_tree(ctx))[0])


def _properties(self, ctx, text):
    by_name = catalog(_tree(ctx))[0]
    if self.component:
        return sorted(by_name.get(self.component, {}))
    term = text.casefold()
    return [p + ' @ ' + c for c, fields in by_name.items() for p in fields
            if term in p.casefold()][:250]


def _infer(self, ctx):
    if ' @ ' in self.prop:
        prop, component = self.prop.rsplit(' @ ', 1)
        self.prop = prop
        self.component = component
    if ctx and _tree(ctx):
        types = catalog(_tree(ctx))[0].get(self.component, {}).get(self.prop)
        if types:
            v = types[self.mode == 'WRITE'] or types[0] or types[1]
            if v in KNOWN:
                self.dtype = v


class JCNS_OT_JXGBinding(Operator):
    bl_idname = 'jcns.jxg_binding'
    bl_label = T('editors.logic.binding')
    bl_options = {'UNDO'}
    guid: StringProperty()
    old: IntProperty(default=-1)
    slot: IntProperty(min=0, max=254)
    component: StringProperty(name=T('editors.logic.component'), search=_components, update=_infer)
    prop: StringProperty(name=T('editors.logic.property'), search=_properties, update=_infer)
    dtype: EnumProperty(name=T('editors.logic.type'), items=TYPES, default='bool')
    mode: EnumProperty(name=T('editors.logic.direction'), items=[(k, T('editors.logic.'+k), '') for k in
                                                        ('READ', 'WRITE', 'BOTH', 'REMOVE')], update=_infer)

    def invoke(self, ctx, event):
        n = next(n for n in ed.jxg_nodes_of(_tree(ctx)) if n.guid == self.guid)
        if self.mode == 'REMOVE':
            return self.execute(ctx)
        if self.old >= 0:
            _, c, p = next(a for a in bindings(n) if a[0] == self.old)
            self.component, self.prop = names(n, c, p)
            self.slot = self.old
            inp, out = n.inputs.get('in_%d' % self.old), n.outputs.get('out_%d' % self.old)
            self.mode = 'BOTH' if inp and out else ('READ' if out else 'WRITE')
            if out or inp:
                self.dtype = (out or inp).vtype
        else:
            used = {a[0] for a in bindings(n)}
            self.slot = next((k for k in range(255) if k not in used), 0)
        return ctx.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, ctx):
        col = self.layout
        col.prop(self, 'component')
        col.prop(self, 'prop')
        col.prop(self, 'mode')
        if self.mode in ('WRITE', 'BOTH'):
            col.label(text=T('editors.logic.write'), icon='INFO')
        col.prop(self, 'dtype')
        col.prop(self, 'slot', text='Slot')
        db, _, err = catalog(_tree(ctx))
        if err:
            col.label(text=err, icon='ERROR')
        else:
            types = db.get(self.component, {}).get(self.prop)
            if types:
                col.label(text=T('editors.logic.hint', types[0] or '?', types[1] or '?'))
            else:
                col.label(text=T('editors.logic.manual'), icon='INFO')

    def execute(self, ctx):
        try:
            n = next(n for n in ed.jxg_nodes_of(_tree(ctx)) if n.guid == self.guid)
            change_binding(n, self.old, self.slot, self.component, self.prop, self.dtype, self.mode)
        except (ValueError, StopIteration) as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


def _native_types(self, ctx, text):
    return sorted(t for t in jn.catalog() if not jn.is_managed(t) and t not in jn.creatable_types())


class JCNS_OT_JXGCustom(Operator):
    bl_idname = 'jcns.jxg_custom'
    bl_label = T('editors.logic.custom')
    bl_options = {'UNDO'}
    type_name: StringProperty(name=T('editors.logic.type_name'), search=_native_types)

    def invoke(self, ctx, event):
        return ctx.window_manager.invoke_props_dialog(self, width=510)

    def draw(self, ctx):
        self.layout.prop(self, 'type_name')
        self.layout.label(text=T('editors.logic.untested'), icon='INFO')

    def execute(self, ctx):
        if self.type_name not in _native_types(self, ctx, ''):
            self.report({'ERROR'}, T('editors.logic.unknown'))
            return {'CANCELLED'}
        tree = _tree(ctx)
        n = tree.nodes.new(ed.NODE_ID)
        n.type_name = self.type_name
        n.guid = str(uuid.uuid4())
        n.raw = json.dumps({'outputs': []})
        n.kind = 1
        n.file_index = tree.next_index
        tree.next_index += 1
        n.location = ctx.space_data.cursor_location
        if flow(tree):
            init_ports(n)
        for a in tree.nodes:
            a.select = a == n
        tree.nodes.active = n
        return {'FINISHED'}


class JCNS_OT_JXGSlot(Operator):
    bl_idname = 'jcns.jxg_slot'
    bl_label = T('editors.logic.data')
    bl_options = {'UNDO'}
    slot: IntProperty(name='Slot', min=0, max=255)
    output: BoolProperty(name=T('editors.logic.output'))
    dtype: EnumProperty(name=T('editors.logic.type'), items=TYPES)
    remove: BoolProperty(name=T('editors.logic.drop'))

    def invoke(self, ctx, event):
        return ctx.window_manager.invoke_props_dialog(self)

    def execute(self, ctx):
        n = _tree(ctx).nodes.active
        if n.managed or n.type_name in (ACCESS, FIND):
            return {'CANCELLED'}
        sockets = n.outputs if self.output else n.inputs
        raw = json.loads(n.raw or '{}')
        key = ('out_' if self.output else 'in_') + str(self.slot)
        if self.remove:
            s = sockets.get(key)
            if not s or s.is_linked or getattr(s, 'use_value', False):
                self.report({'ERROR'}, T('editors.logic.used'))
                return {'CANCELLED'}
            sockets.remove(s)
            if self.output:
                raw['outputs'] = [k for k in raw['outputs'] if k[0] != self.slot]
            else:
                n.link_meta = json.dumps([i for i in json.loads(n.link_meta or '[]') if i[0] != self.slot])
        else:
            if sockets.get(key):
                self.report({'ERROR'}, T('editors.logic.duplicate_slot'))
                return {'CANCELLED'}
            s = sockets.new(ed._SOCKET_FOR[self.dtype].bl_idname, key, identifier=key)
            s.slot = self.slot
            if self.output:
                raw['outputs'].append([self.slot, self.dtype])
        n.raw = json.dumps(raw)
        return {'FINISHED'}


def restore_ports(tree):
    # Older .blend files retained exits only in node.raw. Materialize them on request.
    g = ed.tree_to_graph(tree)
    nodes = ed.jxg_nodes_of(tree)
    for n, nd in zip(nodes, g['nodes']):
        if not n.get('jxg_ports', False):
            init_ports(n, nd['exits'])
    for n, nd in zip(nodes, g['nodes']):
        for s, edge in zip((s for s in n.outputs if s.vtype == 'exec'), nd['exits']):
            if not s.is_linked:
                tree.links.new(s, port(nodes[edge['dst']], False, edge['dst_slot']))


class JCNS_OT_JXGFlowEdit(Operator):
    bl_idname = 'jcns.jxg_flow_edit'
    bl_label = T('editors.logic.flow')
    bl_options = {'UNDO'}
    action: StringProperty()
    i: IntProperty(default=-1)
    dest: IntProperty(min=0, default=65535)

    def execute(self, ctx):
        tree = _tree(ctx)
        n = tree.nodes.active
        try:
            if self.action == 'FLOW':
                set_flow(tree, not flow(tree))
            elif self.action in ('ADD', 'REMOVE', 'MOVE', 'CURVES'):
                edit_roots(tree, self.action, n, self.i, self.dest)
            elif self.action == 'RESTORE':
                restore_ports(tree)
            elif self.action == 'RELOAD':
                load_catalog.cache_clear()
                error = catalog(tree)[2]
                if error:
                    raise ValueError(error)
            else:
                sockets = n.outputs if self.action.endswith('_OUT') else n.inputs
                if self.action.startswith('NEW'):
                    next_id = max((s.slot for s in sockets if s.vtype == 'exec'), default=-1)+1
                    port(n, self.action.endswith('_OUT'), min(next_id, 255))
                elif self.action.startswith('DROP'):
                    if sockets[self.i].is_linked:
                        raise ValueError(T('editors.logic.used'))
                    sockets.remove(sockets[self.i])
                else:
                    sockets.move(self.i, self.dest)
        except (IndexError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class JCNS_OT_JXGRaw(Operator):
    bl_idname = 'jcns.jxg_raw'
    bl_label = T('editors.logic.raw')
    bl_options = {'UNDO'}
    data: StringProperty()
    path: BoolProperty(options={'HIDDEN'})

    def invoke(self, ctx, event):
        n = _tree(ctx).nodes.active
        self.data = n.extra_hex
        if self.path:
            self.data = bytes.fromhex(self.data)[8:].decode('utf-16-le', 'replace').rstrip('\0')
        return ctx.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, ctx):
        self.layout.prop(self, 'data', text='Path' if self.path else 'Hex')

    def execute(self, ctx):
        n = _tree(ctx).nodes.active
        try:
            blob = jn.new_find_game_object(self.data)['extra'] if self.path else bytes.fromhex(self.data)
            if len(blob) > 65535:
                raise ValueError('65535 bytes')
            if n.type_name == ACCESS:
                if {s for s, _, _ in fmt.unpack_property_access(blob)} != {s for s, _, _ in bindings(n)}:
                    raise ValueError(T('editors.logic.slot'))
            n.extra_hex = blob.hex()
        except ValueError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


def button(row, action, text='', icon='NONE', i=-1, dest=65535):
    op = row.operator('jcns.jxg_flow_edit', text=text, icon=icon)
    op.action, op.i, op.dest = action, i, dest


def draw_bindings(layout, n):
    if n.type_name == FIND:
        if n.extra_hex.startswith('02'):
            layout.label(text=bytes.fromhex(n.extra_hex)[8:].decode('utf-16-le', 'replace').rstrip('\0'))
        layout.operator('jcns.jxg_raw', text=T('editors.logic.path'), icon='VIEWZOOM').path = True
        return
    if n.type_name != ACCESS:
        return
    for k, c, p in bindings(n):
        component, label = names(n, c, p)
        box = layout.box()
        box.label(text=component)
        row = box.row(align=True)
        op = row.operator('jcns.jxg_binding', text='%d · %s' % (k, label), icon='GREASEPENCIL')
        op.guid, op.old, op.mode = n.guid, k, 'READ'
        op = row.operator('jcns.jxg_binding', text='', icon='X')
        op.guid, op.old, op.mode = n.guid, k, 'REMOVE'
    op = layout.operator('jcns.jxg_binding', text=T('editors.logic.add'), icon='ADD')
    op.guid, op.old, op.mode = n.guid, -1, 'READ'


def draw_node(layout, tree, n):
    draw_bindings(layout, n)
    if not n.managed:
        layout.prop(n, 'kind', text='Kind')
        if n.kind in (1, 5):
            layout.label(text=T('editors.logic.pull' if n.kind == 5 else 'logic.explicit'))
    if n.type_name == ACCESS and n.extra_hex and not bindings(n):
        layout.label(text=T('io.jxg.problem.property', ''), icon='ERROR')
    if not flow(tree):
        if short(n).startswith('ExeFlow'):
            layout.label(text=T('editors.logic.enable_first'), icon='INFO')
        return
    roots = root_rows(tree)
    pos = next((i for i, (a, _) in enumerate(roots) if a == n), None)
    row = layout.row(align=True)
    if pos is None:
        button(row, 'ADD', T('editors.logic.root'), 'ADD')
        button(row, 'ADD', T('editors.logic.first'), 'TRIA_UP', dest=0)
    else:
        button(row, 'REMOVE', 'Root #%d' % pos, 'REMOVE', pos)
        row.prop(tree, 'root_dest', text='')
        button(row, 'MOVE', T('editors.logic.move'), i=pos, dest=tree.root_dest)
    linked = any(s.vtype == 'exec' and s.is_linked for s in n.inputs)
    if pos is not None and linked:
        layout.label(text=T('editors.logic.twice'), icon='ERROR')
    elif n.kind == 1 and pos is None and not linked and (not n.outputs or short(n).startswith(
            ('ExeFlow', 'JointSet', 'SawTooth', 'KeyFrame', 'JointGetVelocity', 'FloatValue'))):
        layout.label(text=T('editors.logic.orphan'), icon='INFO')
    for suffix, sockets in (('_IN', n.inputs), ('_OUT', n.outputs)):
        box = layout.box()
        button(box, 'NEW'+suffix, T('editors.logic'+suffix), 'ADD')
        last = None
        for i, s in enumerate(sockets):
            if s.vtype != 'exec':
                continue
            row = box.row(align=True)
            row.prop(s, 'slot', text='Slot')
            if last is not None:
                button(row, 'UP'+suffix, icon='TRIA_UP', i=i, dest=last)
            button(row, 'DROP'+suffix, icon='X', i=i)
            last = i


class JCNS_PT_JXGFlow(ed._JXGPanel, Panel):
    bl_label = T('editors.logic.flow')
    bl_idname = 'JCNS_PT_JXGFlow'
    bl_order = 2

    def draw(self, ctx):
        t = ctx.space_data.edit_tree
        col = self.layout
        enabled = flow(t)
        button(col, 'FLOW', T('editors.logic.enabled'), 'CHECKBOX_HLT' if enabled else 'CHECKBOX_DEHLT')
        row = col.row(align=True)
        row.prop(t, 'logic_csv', text='CSV')
        button(row, 'RELOAD', icon='FILE_REFRESH')
        if any(n.type_name == ACCESS for n in ed.jxg_nodes_of(t)):
            col.label(text=T('editors.logic.runtime'), icon='INFO')
        if not enabled:
            return
        if any(not n.get('jxg_ports', False) for n in ed.jxg_nodes_of(t)):
            button(col, 'RESTORE', T('editors.logic.restore'), 'FILE_REFRESH')
        roots = root_rows(t)
        col.label(text=T('editors.logic.order', len(roots)))
        if 'entries' in json.loads(t.header_json or '{}'):
            col.label(text=T('editors.logic.entries'), icon='INFO')
        else:
            button(col, 'CURVES', T('editors.logic.curves'), 'IPO_BEZIER')
        col.prop(t, 'root_offset', text=T('editors.logic.offset'))
        start = min(t.root_offset, max(0, len(roots)-1))
        for i in range(start, min(start+10, len(roots))):
            n, _ = roots[i]
            row = col.row(align=True)
            row.operator('jcns.select_jxg_node', text='%d · #%d %s' % (i, n.file_index, n.label or short(n)),
                         depress=n == t.nodes.active).guid = n.guid
            button(row, 'MOVE', icon='TRIA_UP', i=i, dest=max(0, i-1))
            button(row, 'MOVE', icon='TRIA_DOWN', i=i, dest=i+1)
            button(row, 'REMOVE', icon='X', i=i)


CLASSES = [JCNS_OT_JXGSlot, JCNS_OT_JXGCustom, JCNS_OT_JXGBinding, JCNS_OT_JXGFlowEdit, JCNS_OT_JXGRaw, JCNS_PT_JXGFlow]
