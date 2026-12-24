"""Bake evaluated bone poses in background Blender and publish the graph on the main thread."""
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
from types import SimpleNamespace

import bpy
from bpy.props import BoolProperty, EnumProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ExportHelper

from . import jxg_editor
from .modules_shim import T, get_lang
from jxg_bake.inputs import motion_inputs


_WORKER = Path(__file__).with_name('jcns_animation_worker.py')
_SUFFIX = '.jntexprgraph.6'
_job = None
_status = None


def _armature(self, obj):
    return obj.type == 'ARMATURE'


class JCNS_PG_animation_bake(PropertyGroup):
    rig: PointerProperty(type=bpy.types.Object, poll=_armature, name=T('bake.rig'))
    action_range: BoolProperty(name=T('bake.range'), default=True, description=T('bake.range_tip'))
    skip_phase: BoolProperty(name=T('bake.skip'), default=True, description=T('bake.skip_tip'))
    output: EnumProperty(name=T('bake.output'), default='SCENE', items=[
        ('SCENE', T('bake.scene'), T('bake.scene_tip')),
        ('FILE', T('bake.file'), T('bake.file_tip')),
        ('BOTH', T('bake.both'), T('bake.both_tip')),
    ])


def _motion_range(scene, rig):
    ranges = []
    evaluated = bool(rig.constraints or any(b.constraints for b in rig.pose.bones))
    for owner in motion_inputs(scene, rig):
        ad = getattr(owner, 'animation_data', None)
        if not ad:
            continue
        evaluated |= bool(ad.drivers or owner != rig)
        if ad.action:
            ranges.append(tuple(ad.action.frame_range))
        if ad.use_nla:
            for track in ad.nla_tracks:
                if not track.mute:
                    ranges.extend((s.frame_start, s.frame_end) for s in track.strips if not s.mute)
                    evaluated = True
    if not evaluated and not ranges:
        raise ValueError(T('bake.no_action'))
    if scene.jcns_animation_bake.action_range and ranges:
        first = min(start for start, _ in ranges)
        last = max(end for _, end in ranges)
    else:
        first, last = scene.frame_start, scene.frame_end
    if int(first) != first or int(last) != last or last - first < 2:
        raise ValueError(T('bake.bad_range'))
    label = T('bake.evaluated') if evaluated else rig.animation_data.action.name
    return label, int(first), int(last)


def _selection(context):
    scene = context.scene
    opts = scene.jcns_animation_bake
    rig = opts.rig
    if not rig and context.object:
        obj = context.object
        rig = obj if obj.type == 'ARMATURE' else obj.find_armature()
    if not rig:
        rigs = [obj for obj in scene.objects if obj.type == 'ARMATURE']
        rig = rigs[0] if len(rigs) == 1 else None
    if not rig or scene.objects.get(rig.name) != rig:
        raise ValueError(T('bake.choose'))
    if rig.data.pose_position != 'POSE':
        raise ValueError(T('bake.pose'))
    return (rig, *_motion_range(scene, rig))


def _excluded(scene, rig):
    bone = rig.data.bones.get('TrackPhase')
    if not scene.jcns_animation_bake.skip_phase or not bone:
        return []
    if bone.children or not bone.parent:
        raise ValueError(T('bake.bad_helper'))
    for obj in scene.objects:
        if obj.type != 'MESH' or obj.find_armature() != rig:
            continue
        group = obj.vertex_groups.get(bone.name)
        if (obj.parent_type == 'BONE' and obj.parent_bone == bone.name) or (
                group and any(g.group == group.index and g.weight > 0
                              for vertex in obj.data.vertices for g in vertex.groups)):
            raise ValueError(T('bake.bad_helper'))
    return [bone.name]


def _redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'NODE_EDITOR'}:
                area.tag_redraw()


def _filename(rig):
    stem = rig.name.removesuffix(' Armature').removesuffix(_SUFFIX).removesuffix('.jntexprgraph')
    return (bpy.path.clean_name(stem) or 'animation') + _SUFFIX


def _target(scene, rig):
    # Never keep RNA references across timers, undo, or file loads.
    inputs = []
    for owner in motion_inputs(scene, rig):
        ad = getattr(owner, 'animation_data', None)
        inputs.append((owner.session_uid, ad.action.session_uid if ad and ad.action else None,
                       getattr(ad, 'action_slot_handle', None)))
    return scene.session_uid, rig.session_uid, tuple(inputs)


def _write_file(path, data):
    stage = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with stage:
            stage.write(data)
        os.replace(stage.name, path)
    finally:
        Path(stage.name).unlink(missing_ok=True)


def _show_result(window, tree):
    # Leave pinned trees, shader and geometry editors alone.
    for area in window.screen.areas:
        if area.type == 'NODE_EDITOR':
            space = area.spaces.active
            if space.tree_type == jxg_editor.TREE_ID and not space.pin:
                space.node_tree = tree
    # The original operator finished before the timer changed the scene.
    if not bpy.app.background and bpy.ops.ed.undo_push.poll():
        bpy.ops.ed.undo_push(message=T('bake.run'))


def _publish(job, data):
    if job.output == 'FILE':
        _write_file(job.path, data)
        return None

    context = bpy.context
    window = next((w for w in context.window_manager.windows if w.as_pointer() == job.window), None)
    if window is None or window.scene.session_uid != job.target[0]:
        raise ValueError(T('bake.changed'))
    with context.temp_override(window=window):
        rig, *_ = _selection(context)
        if _target(context.scene, rig) != job.target:
            raise ValueError(T('bake.changed'))
        name = jxg_editor.strip_version(job.path.name if job.path else _filename(rig))
        graph = jxg_editor.jxg_format.read(data)
        previous = context.scene.jcns_active_collection
        with jxg_editor.creating_graph(context, graph, name, rig, str(job.path or '')) as tree:
            jxg_editor._make_working(context, tree)
            try:
                if job.path:
                    _write_file(job.path, data)
            except Exception:
                context.scene.jcns_active_collection = previous
                raise
        try:
            _show_result(window, tree)
        except RuntimeError as exc:
            # The tree and any requested file are already committed.
            print('[JCNS]', exc)
        return tree.session_uid


def _poll():
    global _job, _status
    job = _job
    if job is None:
        return None
    code = job.process.poll()
    if code is None:
        return .5
    try:
        if job.cancelled:
            _status = (T('bake.cancelled'), None, None)
        elif code:
            error = job.temp / 'error'
            message = error.read_text(encoding='utf8') if error.exists() else T('bake.failed', code)
            _status = (message, None, None)
        else:
            tree_uid = _publish(job, (job.temp / 'graph').read_bytes())
            message = T('bake.created') if tree_uid else T('bake.done')
            _status = (message, job.path, tree_uid)
    except Exception as exc:
        # No operator report channel remains once the background task completes.
        _status = (str(exc) or type(exc).__name__, None, None)
    finally:
        _job = None
        job.workspace.cleanup()
        _redraw()
    return None


class JCNS_OT_animation_bake(Operator, ExportHelper):
    bl_idname = 'jcns.bake_animation_jxg'
    bl_label = T('bake.run')
    bl_description = T('bake.run_tip')
    filename_ext = _SUFFIX
    filter_glob: StringProperty(default='*' + _SUFFIX, options={'HIDDEN'})

    def invoke(self, context, event):
        if context.scene.jcns_animation_bake.output == 'SCENE':
            self.filepath = ''
            return self.execute(context)
        try:
            rig, *_ = _selection(context)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        directory = Path(bpy.data.filepath).parent if bpy.data.filepath else Path.home()
        self.filepath = str(directory / _filename(rig))
        return ExportHelper.invoke(self, context, event)

    def check(self, context):
        # Blender's default extension check splits a compound suffix at the last dot.
        path = bpy.path.ensure_ext(self.filepath, _SUFFIX)
        if self.filepath == path:
            return False
        self.filepath = path
        return True

    @classmethod
    def poll(cls, context):
        return _job is None and context.mode in {'OBJECT', 'POSE'}

    def execute(self, context):
        global _job, _status
        workspace = None
        try:
            scene = context.scene
            rig, action, start, end = _selection(context)
            output = scene.jcns_animation_bake.output
            # Existing scripts pass a filepath directly without opening the panel.
            if output == 'SCENE' and self.filepath:
                output = 'FILE'
            path = None
            if output != 'SCENE':
                if not self.filepath:
                    return {'CANCELLED'}
                path = Path(bpy.path.abspath(bpy.path.ensure_ext(self.filepath, _SUFFIX)))
            if any(b.get('reAxisCorrection') is not None for b in rig.data.bones):
                raise ValueError(T('bake.axes'))
            target = _target(scene, rig)
            window = context.window.as_pointer() if context.window else None
            if not window and output != 'FILE':
                raise ValueError(T('bake.changed'))
            skip = _excluded(scene, rig)
            workspace = tempfile.TemporaryDirectory(prefix='ree-jxg-')
            temp = Path(workspace.name)
            # A context-property driver has no explicit ID link to its scene.
            snapshot = {rig}
            if scene in motion_inputs(scene, rig):
                snapshot.add(scene)
            bpy.data.libraries.write(str(temp / 'rig.blend'), snapshot, path_remap='ABSOLUTE')
            fps = scene.render.fps / scene.render.fps_base
            command = [bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec',
                       '--python-exit-code', '1', '-P', str(_WORKER), '--', str(temp),
                       rig.name, str(start), str(end), str(fps), scene.name, context.view_layer.name, *skip]
            process = subprocess.Popen(command, env=dict(os.environ, JCNS_LANG=get_lang()),
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            job = SimpleNamespace(process=process, workspace=workspace, temp=temp,
                                  path=path, action=action, cancelled=False, output=output,
                                  window=window, target=target)
        except (ValueError, OSError, RuntimeError) as exc:
            if workspace:
                workspace.cleanup()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _status, _job = None, job
        bpy.app.timers.register(_poll, first_interval=.5)
        _redraw()
        return {'FINISHED'}


class JCNS_OT_cancel_animation_bake(Operator):
    bl_idname = 'jcns.cancel_animation_bake'
    bl_label = T('bake.cancel')

    @classmethod
    def poll(cls, context):
        return _job is not None and not _job.cancelled

    def execute(self, context):
        _job.cancelled = True
        if _job.process.poll() is None:
            _job.process.terminate()
        return {'FINISHED'}


def _message(layout, context, message):
    width = max(18, int(context.region.width / (8 * context.preferences.system.ui_scale)) - 5)
    if not message.isascii():
        width = max(12, width * 2 // 3)
    lines = (line for part in message.splitlines() for line in textwrap.wrap(part, width=width))
    for i, line in enumerate(lines):
        layout.label(text=line, icon='ERROR' if not i else 'BLANK1')


class JCNS_PT_animation_bake(Panel):
    bl_idname = 'JCNS_PT_animation_bake'
    bl_label = T('bake.title')
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = T('common.category')
    bl_order = 1
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        if _job:
            layout.label(text=_job.action, icon='ACTION')
            layout.label(text=T('bake.sampling'), icon='TIME')
            layout.operator('jcns.cancel_animation_bake', text=T('bake.cancel'), icon='CANCEL')
            return
        if _status:
            message, path, tree_uid = _status
            box = layout.box()
            if tree_uid or path:
                box.label(text=message, icon='CHECKMARK')
                if tree_uid:
                    tree = jxg_editor.tree_of_collection(context.scene.jcns_active_collection)[1]
                    if tree and tree.session_uid == tree_uid:
                        box.operator('jcns.jxg_window', text=tree.name, icon='NODETREE').tree_name = tree.name
                if path:
                    box.label(text=path.name, icon='FILE')
                    box.operator('wm.path_open', text=T('bake.show'), icon='FILE_FOLDER').filepath = str(path.parent)
            elif message == T('bake.cancelled'):
                box.label(text=message)
            else:
                _message(box, context, message)
        scene = context.scene
        opts = scene.jcns_animation_bake
        layout.prop(opts, 'rig', text=T('bake.rig'))
        layout.prop(opts, 'action_range', text=T('bake.range'))
        try:
            rig, action, start, end = _selection(context)
        except ValueError as exc:
            _message(layout, context, str(exc))
            return
        if not opts.rig:
            layout.label(text=rig.name, icon='ARMATURE_DATA')
        layout.label(text=action, icon='ACTION')
        secs = (end - start) * scene.render.fps_base / scene.render.fps
        layout.label(text=T('bake.duration', start, end, secs), icon='TIME')
        if rig.data.bones.get('TrackPhase'):
            layout.prop(opts, 'skip_phase', text=T('bake.skip'))
        layout.prop(opts, 'output', text=T('bake.output'))
        if context.mode not in {'OBJECT', 'POSE'}:
            layout.label(text=T('bake.mode'), icon='INFO')
        row = layout.row()
        row.scale_y = 1.3
        icon = 'EXPORT' if opts.output == 'FILE' else 'NODETREE'
        row.operator('jcns.bake_animation_jxg', text=T('bake.run'), icon=icon)


_CLASSES = (JCNS_PG_animation_bake, JCNS_OT_animation_bake, JCNS_OT_cancel_animation_bake,
            JCNS_PT_animation_bake)


def register():
    if bpy.app.version < (4, 3, 0):
        return
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.jcns_animation_bake = PointerProperty(type=JCNS_PG_animation_bake)
    bpy.app.handlers.load_pre.append(_stop)


@bpy.app.handlers.persistent
def _stop(*_args):
    global _job, _status
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)
    if _job:
        if _job.process.poll() is None:
            _job.process.terminate()
            _job.process.wait()
        _job.workspace.cleanup()
    _job = _status = None


def unregister():
    if bpy.app.version < (4, 3, 0):
        return
    bpy.app.handlers.load_pre.remove(_stop)
    _stop()
    del bpy.types.Scene.jcns_animation_bake
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
