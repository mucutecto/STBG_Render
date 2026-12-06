"""Live update: depsgraph handler + throttled timer.

* ``depsgraph_update_post`` only looks at what changed. It schedules a rebuild
  when S_01 / S_02 moved, a setting changed, or (with collision avoidance on)
  another object moved or was edited. Updates of the tube / helper plane
  themselves are ignored, so a rebuild never triggers another rebuild.
* The rebuild itself runs in a ``bpy.app.timers`` callback, throttled to at
  most one rebuild every THROTTLE seconds, with a trailing rebuild for the
  final position. Dragging an empty therefore stays smooth, and the mesh is
  never modified from inside the depsgraph evaluation.
"""

import time
import traceback

import bpy
from bpy.app.handlers import persistent

from . import collision, compat, core

THROTTLE = 0.06   # seconds between rebuilds while dragging

_pending = set()       # scene names waiting for a rebuild
_last_sig = {}         # scene name -> signature of the last rebuild
_obstacle_rev = {}     # scene name -> counter bumped when other objects change
_last_run = [0.0]


def _loc(obj):
    if obj is None:
        return None
    return tuple(round(c, 9) for c in obj.matrix_world.translation) + (obj.type,)


def signature(scene):
    props = scene.parabola_tube
    return (
        _loc(scene.objects.get(core.START_NAME)),
        _loc(scene.objects.get(core.END_NAME)),
        core.settings_signature(props),
        _obstacle_rev.get(scene.name, 0) if props.avoid_collisions else 0,
    )


def mark_generated(scene):
    """Remember the current state so live update does not rebuild it again."""
    try:
        _last_sig[scene.name] = signature(scene)
    except (AttributeError, ReferenceError):
        pass


def schedule(scene_name, force=False):
    if force:
        _last_sig.pop(scene_name, None)
    _pending.add(scene_name)
    if not bpy.app.timers.is_registered(_timer):
        wait = THROTTLE - (time.perf_counter() - _last_run[0])
        bpy.app.timers.register(_timer, first_interval=max(0.01, wait))


def _timer():
    names = list(_pending)
    _pending.clear()
    for name in names:
        scene = bpy.data.scenes.get(name)
        props = getattr(scene, "parabola_tube", None) if scene else None
        if props is None or not props.live_update:
            continue
        try:
            sig = signature(scene)
            if _last_sig.get(name) == sig:
                continue
            _last_sig[name] = sig
            core.generate_from_scene(scene)
        except Exception as exc:     # a timer must never raise
            traceback.print_exc()
            res = core.Result()
            res.error("Live update failed: %s" % exc)
            core.set_status(scene, res)
    _last_run[0] = time.perf_counter()
    compat.tag_redraw_all()
    return None   # one-shot


@persistent
def ptg_on_depsgraph_update(*args):
    scene = args[0] if args else None
    depsgraph = args[1] if len(args) > 1 else None
    props = getattr(scene, "parabola_tube", None) if scene is not None else None
    if props is None:
        return
    try:
        relevant = False
        own = {core.TUBE_NAME, core.PLANE_NAME}
        empties = {core.START_NAME, core.END_NAME}
        if depsgraph is not None:
            for upd in depsgraph.updates:
                idb = upd.id
                if isinstance(idb, bpy.types.Object):
                    name = idb.name
                    if name in own:
                        continue
                    if upd.is_updated_geometry:
                        collision.invalidate(name)
                    if name in empties:
                        relevant = True
                    elif props.avoid_collisions and (
                            upd.is_updated_geometry or upd.is_updated_transform):
                        _obstacle_rev[scene.name] = _obstacle_rev.get(scene.name, 0) + 1
                        relevant = True
                elif isinstance(idb, bpy.types.Scene):
                    relevant = True
        else:
            relevant = True
        if not props.live_update or not relevant:
            return
        if signature(scene) != _last_sig.get(scene.name):
            schedule(scene.name)
    except (ReferenceError, AttributeError):
        pass


@persistent
def ptg_on_load_post(*_args):
    reset_state()


def reset_state():
    _pending.clear()
    _last_sig.clear()
    _obstacle_rev.clear()
    collision.invalidate()
    core.STATUS.clear()


def _remove_handler(handler_list, name):
    for h in list(handler_list):
        if getattr(h, "__name__", "") == name:
            handler_list.remove(h)


def register():
    _remove_handler(bpy.app.handlers.depsgraph_update_post, "ptg_on_depsgraph_update")
    _remove_handler(bpy.app.handlers.load_post, "ptg_on_load_post")
    bpy.app.handlers.depsgraph_update_post.append(ptg_on_depsgraph_update)
    bpy.app.handlers.load_post.append(ptg_on_load_post)


def unregister():
    _remove_handler(bpy.app.handlers.depsgraph_update_post, "ptg_on_depsgraph_update")
    _remove_handler(bpy.app.handlers.load_post, "ptg_on_load_post")
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    reset_state()
