"""Blender 4.3+ regression check with a looping Action or constrained rig.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P tools/check_animation_bake.py [-- curve|scene|source.blend]
"""
import importlib.util
import math
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bpy

if not bpy.app.background:
    raise RuntimeError("Run this check in a separate background Blender")

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('jcns_check', root / '__init__.py')
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bake = addon.jcns_animation_bake
editor = addon.jxg_editor


def test_rig(mode):
    bpy.ops.object.armature_add(enter_editmode=True)
    rig = bpy.context.object
    bones = rig.data.edit_bones
    child = bones.new('Tooth')
    child.parent = bones[0]
    child.head, child.tail = (0, 0, 1), (0, 0, 2)
    bpy.ops.object.mode_set(mode='OBJECT')
    tooth = rig.pose.bones['Tooth']
    if mode in ('curve', 'scene'):
        bpy.ops.curve.primitive_bezier_circle_add(radius=0.2)
        track = bpy.context.object
        track.data.use_path = True
        controller = bpy.context.scene if mode == 'scene' else track
        for frame, lap in [(1, 0.), (25, 1.)]:
            controller['Lap'] = lap
            controller.keyframe_insert('["Lap"]', frame=frame)
        follower = bpy.data.objects.new('Follower', None)
        align = bpy.data.objects.new('Align', None)
        for obj in (follower, align):
            bpy.context.scene.collection.objects.link(obj)
            obj.hide_set(True)
        align.parent = follower
        follow = follower.constraints.new('FOLLOW_PATH')
        follow.target = track
        follow.use_fixed_location = True
        driver = follow.driver_add('offset_factor').driver
        var = driver.variables.new()
        var.name = 'lap'
        var.targets[0].id_type = controller.id_type
        var.targets[0].id = controller
        var.targets[0].data_path = '["Lap"]'
        driver.expression = 'lap'
        tooth.constraints.new('COPY_TRANSFORMS').target = align
        bpy.context.scene.frame_end = 24
        bpy.context.scene.frame_set(5)
        return rig
    for frame, x in [(1, 0), (13, 0.1), (25, 0)]:
        tooth.location.x = x
        tooth.keyframe_insert('location', index=0, frame=frame)
    return rig


def start(path=None):
    if path:
        result = bpy.ops.jcns.bake_animation_jxg(filepath=str(path))
    else:
        result = bpy.ops.jcns.bake_animation_jxg('INVOKE_DEFAULT')
    assert result == {'FINISHED'} and bake._job
    return bake._job


def finish(job, success=True):
    # A synchronous background script must drive the registered timer itself.
    bpy.app.timers.unregister(bake._poll)
    job.process.wait(timeout=120)
    graph = job.temp / 'graph'
    data = graph.read_bytes() if graph.exists() else None
    assert bake._poll() is None and bake._job is None and not job.temp.exists()
    message, path, uid = bake._status
    assert bool(path or uid) == success, message
    if success:
        assert path == job.path
        assert bool(uid) == (job.output != 'FILE')
    return data


def inventory():
    return tuple(set(x.session_uid for x in ids) for ids in
                 (bpy.data.objects, bpy.data.collections, bpy.data.node_groups, bpy.data.actions))


def current_tree():
    return editor.tree_of_collection(bpy.context.scene.jcns_active_collection)[1]


def animation_state(rig):
    """Compare the original controls, bindings and curve shapes even after reload."""
    state = []
    for obj in bake.motion_inputs(bpy.context.scene, rig):
        ad = getattr(obj, 'animation_data', None)
        if ad and ad.action:
            state.append((obj.name, ad.action.name, tuple(ad.action.frame_range)))
        if ad:
            state.extend((obj.name, f.data_path, f.driver.expression) for f in ad.drivers)
        if isinstance(obj, bpy.types.Object):
            for owner in [obj, *(obj.pose.bones if obj.pose else ())]:
                state.extend((owner.name, c.type, getattr(getattr(c, 'target', None), 'name', None), c.mute)
                             for c in owner.constraints)
            if obj.type == 'CURVE':
                state.extend((tuple(p.co), tuple(p.handle_left), tuple(p.handle_right))
                             for s in obj.data.splines for p in s.bezier_points)
    return state


def check_motion(rig, tree, first, last):
    """Replay the graph on rest bones, independently of the live constraint stack."""
    preview = addon.jxg_preview
    scene = bpy.context.scene
    original = scene.frame_current, scene.frame_subframe
    graph = editor.tree_to_graph(tree)
    names = preview._hashes(rig)
    base = preview.skeleton_of(rig, names)
    rest = {h: (base.parent[h], *pq, *pq) for h, pq in base.rest.items()}
    position = rotation = 0.
    try:
        for i in range((last - first) * 4 + 1):
            scene.frame_set(first + i // 4, subframe=(i % 4) / 4)
            ev = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
            result = preview.jxg_eval.Skeleton(rest)
            elapsed = i / 4 * scene.render.fps_base / scene.render.fps
            report = preview.jxg_eval.evaluate(graph, result, elapsed)
            assert report.writes and not report.unsupported and not report.missing_joints
            for h, name in names.items():
                if base.parent[h] is None or name == 'TrackPhase':
                    continue
                p, q = preview._pq(preview._local_of(ev.pose.bones[name]))
                pos, rot = result.local[h]
                position = max(position, math.dist(p, pos) * 1000)
                chord = min(math.dist(q, rot), math.dist(q, [-v for v in rot]))
                rotation = max(rotation, math.degrees(4 * math.asin(chord / 2)))
    finally:
        scene.frame_set(original[0], subframe=original[1])
    print('Samples', i + 1, 'max local errors (mm, degrees)', position, rotation, flush=True)
    assert position < 0.15 and rotation < 0.01


def check_stale_target(job, data, rig):
    def rejected():
        before = inventory()
        try:
            bake._publish(job, data)
        except ValueError as exc:
            assert str(exc) == bake.T('bake.changed')
        else:
            raise AssertionError("Published into a different target")
        assert inventory() == before

    scene = bpy.context.scene
    other = bpy.data.scenes.new('Other scene')
    bpy.context.window.scene = other
    rejected()
    bpy.context.window.scene = scene
    bpy.data.scenes.remove(other)
    duplicate = rig.copy()
    scene.collection.objects.link(duplicate)
    scene.jcns_animation_bake.rig = duplicate
    rejected()
    scene.jcns_animation_bake.rig = rig
    bpy.data.objects.remove(duplicate, do_unlink=True)
    for owner in bake.motion_inputs(scene, rig):
        animation = getattr(owner, 'animation_data', None)
        if not animation or not animation.action:
            continue
        original = animation.action
        copy = original.copy()
        animation.action = copy
        rejected()
        animation.action = original
        bpy.data.actions.remove(copy)
        break


def check(folder, rig):
    scene = bpy.context.scene
    opts = scene.jcns_animation_bake
    opts.rig = rig
    source = animation_state(rig)
    frame = scene.frame_current, scene.frame_subframe
    _, _, first_frame, last_frame = bake._selection(bpy.context)
    opts.action_range = False
    assert bake._selection(bpy.context)[2:] == (scene.frame_start, scene.frame_end)
    opts.action_range = True
    assert opts.output == 'SCENE'
    before = inventory()
    job = start()
    assert job.path is None
    data = finish(job)
    tree = current_tree()
    assert tree.armature == rig and not tree.preview_on
    assert not tree.source_filepath and not tree.asset_path
    assert editor.export_bytes(tree) == data
    assert len(tree.nodes) and tree.session_uid not in before[2]
    print('Baked', tree.name, len(tree.nodes), 'nodes,', len(data), 'bytes')
    assert animation_state(rig) == source and before[3] == inventory()[3]
    assert (scene.frame_current, scene.frame_subframe) == frame
    check_motion(rig, tree, first_frame, last_frame)
    check_stale_target(job, data, rig)
    before = inventory()
    with patch.object(editor, 'layout_tree', side_effect=RuntimeError('layout failed')):
        try:
            bake._publish(job, data)
        except RuntimeError as exc:
            assert str(exc) == 'layout failed'
        else:
            raise AssertionError("Expected a tree construction failure")
    assert inventory() == before and current_tree() == tree
    # Edit a clock, then bake again under the same name.
    clock = next(n for n in tree.nodes if n.type_name.endswith(('WaveNode', 'AngleNode')))
    clock.inputs['in_1'].value *= 2
    edited = editor.export_bytes(tree)
    assert edited != data
    first = tree.name
    finish(start())
    assert current_tree() != tree and editor.export_bytes(tree) == edited
    assert animation_state(rig) == source
    assert (scene.frame_current, scene.frame_subframe) == frame

    opts.output = 'FILE'
    before = inventory()
    active = current_tree()
    file_data = finish(start(folder / 'file'))
    assert (folder / 'file.jntexprgraph.6').read_bytes() == file_data
    assert current_tree() == active and inventory() == before

    opts.output = 'BOTH'
    path = folder / 'natives' / 'stm' / 'Art' / 'dual.jntexprgraph.6'
    path.parent.mkdir(parents=True)
    both = finish(start(path))
    dual = current_tree()
    assert dual.source_filepath == str(path) and dual.asset_path == 'Art/dual.jntexprgraph'
    assert dual.armature == rig and not dual.preview_on
    assert editor.export_bytes(dual) == path.read_bytes() == both
    assert animation_state(rig) == source

    # Fail after creating the tree and header. All previous data must survive.
    before = inventory()
    with patch.object(bake, '_write_file', side_effect=OSError('disk error')):
        finish(start(path), success=False)
    assert bake._status[0] == 'disk error'
    assert inventory() == before and current_tree() == dual and path.read_bytes() == both
    job = start(path)
    assert bpy.ops.jcns.cancel_animation_bake() == {'FINISHED'}
    finish(job, success=False)
    assert inventory() == before and path.read_bytes() == both

    opts.output = 'SCENE'
    saved = str(folder / 'roundtrip.blend')
    bpy.context.preferences.filepaths.file_preview_type = 'NONE'
    bpy.ops.wm.save_as_mainfile(filepath=saved, relative_remap=False)
    pending = start()
    bpy.ops.wm.open_mainfile(filepath=saved, load_ui=False, use_scripts=False)
    assert bake._job is None and not pending.temp.exists() and pending.process.poll() is not None
    assert not bpy.app.timers.is_registered(bake._poll)
    tree = bpy.data.node_groups[first]
    assert not tree.preview_on and not tree.source_filepath
    assert animation_state(tree.armature) == source
    assert editor.export_bytes(tree) == edited and editor.export_bytes(current_tree()) == both
    out = folder / 'edited.jntexprgraph.6'
    assert bpy.ops.jcns.export_jxg(tree_name=first, filepath=str(out)) == {'FINISHED'}
    assert out.read_bytes() == edited
    assert editor.export_bytes(editor.do_import(str(out), bpy.context, tree.armature)) == edited


try:
    if '--' in sys.argv and sys.argv[-1] not in ('curve', 'scene'):
        bpy.ops.wm.open_mainfile(filepath=str(Path(sys.argv[-1]).resolve()), load_ui=False, use_scripts=False)
        armature = next(o for o in bpy.context.scene.objects if o.type == 'ARMATURE')
    else:
        armature = test_rig(sys.argv[-1])
        assert bake._selection(bpy.context)[2:] == (1, 25)
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), armature)
    print('Animation Bake checks passed')
finally:
    addon.unregister()
