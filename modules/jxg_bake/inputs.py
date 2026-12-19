"""Animation inputs shared by the scene panel and the background sampler."""


def constraints_of(obj):
    yield from getattr(obj, 'constraints', ())
    if getattr(obj, 'pose', None):
        for bone in obj.pose.bones:
            yield from bone.constraints


def motion_inputs(scene, rig):
    """Follow the rig's controls without scanning unrelated scene animation.

    The library writer collects the actual dependencies for evaluation. Here
    we need the sources of key times, including hidden followers and drivers.
    """
    pending = [rig]
    seen = set()
    while pending:
        owner = pending.pop()
        if owner is None or owner.session_uid in seen:
            continue
        seen.add(owner.session_uid)
        yield owner
        if hasattr(owner, 'constraints'):
            pending.extend((owner.parent, owner.data))
            for c in constraints_of(owner):
                if c.mute:
                    continue
                for attr in ('target', 'pole_target', 'space_object', 'camera'):
                    target = getattr(c, attr, None)
                    if hasattr(target, 'session_uid'):
                        pending.append(target)
                pending.extend(t.target for t in getattr(c, 'targets', ()))
        ad = getattr(owner, 'animation_data', None)
        if ad:
            for fc in ad.drivers:
                if fc.mute:
                    continue
                for var in fc.driver.variables:
                    if var.type == 'CONTEXT_PROP':
                        pending.append(scene)
                    else:
                        pending.extend(t.id for t in var.targets)
