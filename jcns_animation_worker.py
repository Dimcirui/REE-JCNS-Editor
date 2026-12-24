"""Sample the evaluated rig and its dependencies in an isolated Blender process."""
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Quaternion

sys.path.insert(0, str(Path(__file__).resolve().parent / 'modules'))
from jcns_i18n import T
from jxg_bake.graph import compile_graph
from jxg_bake.inputs import constraints_of, motion_inputs
from jxg_bake.motion import POSITION_EPS, ROTATION_EPS, classify, closing_errors


def sampling_step(intervals, bones):
    # The raw pose array stores seven doubles per joint per sample. Limit growth
    # on long clips, keeping at least the original four samples per frame.
    step = 32
    while step > 4 and intervals * bones * step > 4_000_000:
        step //= 2
    return step


def pose(pb):
    matrix = pb.parent.matrix.inverted() @ pb.matrix
    if any(abs(x - 1) > 1e-5 for x in matrix.to_scale()):
        raise ValueError(T('bake.scale'))
    return (*matrix.translation, *matrix.to_quaternion())


def sample(scene, arm, names, start, intervals, step):
    tracks = np.empty((intervals * step + 1, len(names), 7))
    roots = {b.name: np.asarray(b.matrix_local) for b in arm.data.bones if not b.parent}
    for i in range(len(tracks)):
        scene.frame_set(start + i // step, subframe=(i % step) / step)
        bones = arm.evaluated_get(bpy.context.evaluated_depsgraph_get()).pose.bones
        if bpy.app.autoexec_fail:
            raise ValueError(T('bake.driver_failed'))
        if i == 0:
            # Invalid targets can otherwise silently bake a partial pose.
            for owner in motion_inputs(scene, arm):
                ad = getattr(owner, 'animation_data', None)
                if ad and any(not f.mute and not f.driver.is_valid for f in ad.drivers):
                    raise ValueError(T('bake.driver_failed') + ' (' + owner.name + ')')
                for c in constraints_of(owner):
                    if not c.mute and c.influence and not c.is_valid:
                        raise ValueError(T('bake.missing_target') + ' (' + owner.name + ' / ' + c.name + ')')
        # matrix_basis does not include constraints. JXG only writes child bones.
        for name, rest in roots.items():
            if np.max(abs(np.asarray(bones[name].matrix) - rest)) > 1e-5:
                raise ValueError(T('bake.root'))
        tracks[i] = [pose(bones[n]) for n in names]
    if not np.isfinite(tracks).all():
        raise ValueError('Non-finite pose')
    return tracks


def channels_of(tracks, rest):
    groups = []
    for i, name in enumerate(rest):
        data, r = tracks[:, i], rest[name]
        axes = {a: data[:, a] * 100 for a in range(3)
                if np.max(abs(data[:, a] - r.translation[a])) > 1e-6}
        if axes:
            groups.append((name, False, False, axes))
        q = data[:, 3:]
        ref = np.array(r.to_quaternion())
        if np.max(np.minimum(np.linalg.norm(q - ref, axis=1),
                             np.linalg.norm(q + ref, axis=1))) < 1e-6:
            continue
        relative = False
        if np.max(abs(ref[1:])) > 1e-6:
            inv = r.to_quaternion().inverted()
            delta = np.array([tuple(inv @ Quaternion(row)) for row in q])
            if np.count_nonzero(np.max(abs(delta[:, 1:]), axis=0) > 1e-6) == 1:
                q, relative = delta, True
        axis = int(np.argmax(np.max(abs(q[:, 1:]), axis=0)))
        if np.max(abs(np.delete(q[:, 1:], axis, axis=1))) <= 1e-6:
            angle = np.unwrap(2 * np.arctan2(q[:, axis + 1], q[:, 0]))
            axes = {axis: np.degrees(angle)}
        else:
            angles = []
            for row in q:
                rot = Quaternion(row)
                e = rot.to_euler('XYZ', angles[-1]) if angles else rot.to_euler('XYZ')
                angles.append(e)
            axes = {a: np.degrees([e[a] for e in angles]) for a in range(3)}
        groups.append((name, True, relative, axes))
    return groups


def load_rig(path, rig_name, scene_name, layer_name):
    # libraries.write({rig}) includes indirectly referenced objects and their Actions.
    # Linking just the rig leaves external controllers outside the active depsgraph.
    with bpy.data.libraries.load(str(path)) as (source, data):
        has_scene = scene_name in source.scenes
        if has_scene:
            # Scene properties used by drivers must animate in the active scene.
            data.scenes = [scene_name]
            data.objects = [rig_name]
        else:
            index = source.objects.index(rig_name)
            data.objects = source.objects
    if has_scene:
        scene = data.scenes[0]
        bpy.context.window.scene = scene
        bpy.context.window.view_layer = scene.view_layers[layer_name]
        return data.objects[0]
    for obj in data.objects:
        if obj is None or obj.is_missing:
            raise ValueError(T('bake.missing_target'))
        bpy.context.scene.collection.objects.link(obj)
    return data.objects[index]


def bake(folder, rig_name, start, end, fps, skip, scene_name='', layer_name=''):
    render = bpy.context.scene.render
    render.fps = max(1, round(fps))
    render.fps_base = render.fps / fps
    arm = load_rig(folder / 'rig.blend', rig_name, scene_name, layer_name)
    scene = bpy.context.scene
    rest = {b.name: b.parent.matrix_local.inverted() @ b.matrix_local
            for b in arm.data.bones if b.parent and b.name != skip}
    if not rest:
        raise ValueError(T('bake.no_motion'))
    step = sampling_step(end - start, len(rest))
    tracks = sample(scene, arm, rest, start, end - start, step)
    loop = classify(tracks, step)
    if not loop:
        names = list(rest)
        position, rotation = closing_errors(tracks)
        lines = [T('bake.open_clip')]
        i, j = position.argmax(), rotation.argmax()
        if position[i] > POSITION_EPS:
            lines.append(T('bake.position_error', names[i], position[i]))
        if rotation[j] > ROTATION_EPS:
            # Unit quaternion chord length is 2 sin(angle / 4).
            degrees = np.degrees(4 * np.arcsin(rotation[j] / 2))
            lines.append(T('bake.rotation_error', names[j], degrees))
        lines.append(T('bake.closing_hint'))
        raise ValueError('\n'.join(lines))
    mode, period, kept = loop
    cycle = tracks[:kept * step + 1]
    if mode == 'pingpong':
        cycle = cycle[::-1]
    channels = channels_of(cycle, rest)
    if not channels:
        raise ValueError(T('bake.no_motion'))
    # The curve domain is independent of the number of joints and skipped helpers.
    return compile_graph(channels, mode, period / fps, step, 1.)


if __name__ == '__main__':
    path, name, start, end, fps, scene, layer, *skip = sys.argv[sys.argv.index('--') + 1:]
    folder = Path(path)
    try:
        result = bake(folder, name, int(start), int(end), float(fps), skip[0] if skip else None, scene, layer)
        (folder / 'graph').write_bytes(result)
    except ValueError as exc:
        (folder / 'error').write_text(str(exc), encoding='utf8')
        raise
