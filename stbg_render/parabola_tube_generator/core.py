"""Orchestration: find empties, validate, solve (with collision avoidance),
build the tube object, material and helper plane, and keep per-scene status.
"""

import traceback

import bpy
import numpy as np
from mathutils import Matrix

from . import collision, compat, geometry, hose, material
from . import parabola_math as pm

START_NAME = "S_01"
END_NAME = "S_02"
TUBE_NAME = "Parabola_S01_S02"
PLANE_NAME = "Parabola_ProjectingPlane"
MARKER_PROP = "parabola_tube_generator"

SETTING_KEYS = (
    "curve_model", "stiffness",
    "length_mode", "length", "stub_length", "bend_radius", "roundness",
    "diameter", "segments", "sides", "caps",
    "normalize_uv", "use_default_material", "material_name", "use_checker", "checker_scale",
    "show_plane", "avoid_collisions", "collision_radius",
    "collision_clearance", "max_extension",
)

COLLISION_SCAN_STEPS = 60      # coarse scan between L and L * (1 + max_ext)
COLLISION_REFINE_TOL = 0.0005  # refine the adjusted value to 0.5 mm

# scene name -> Result of the last generation (shown in the panel)
STATUS = {}


class Result:
    """Outcome of one generation: success flag, messages and numeric info."""

    def __init__(self):
        self.ok = False
        self.messages = []      # list of (level, text); level in INFO/WARNING/ERROR
        self.info = {}

    def _add(self, level, text):
        self.messages.append((level, text))
        compat.log("%s: %s" % (level, text))

    def error(self, text):
        self.ok = False
        self._add('ERROR', text)

    def warn(self, text):
        self._add('WARNING', text)

    def note(self, text):
        self._add('INFO', text)

    @property
    def level(self):
        levels = [lvl for lvl, _ in self.messages]
        for lvl in ('ERROR', 'WARNING', 'INFO'):
            if lvl in levels:
                return lvl
        return 'INFO'


def get_status(scene):
    return STATUS.get(scene.name)


def set_status(scene, result):
    STATUS[scene.name] = result


def settings_signature(settings):
    return tuple(getattr(settings, k) for k in SETTING_KEYS)


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------
def find_empties(scene):
    """Return (s1, s2, errors) looking up S_01 / S_02 in ``scene``."""
    errors = []
    found = []
    for name, role in ((START_NAME, "start"), (END_NAME, "end")):
        obj = scene.objects.get(name)
        if obj is None:
            errors.append("Empty '%s' (%s) not found in the scene." % (name, role))
        elif obj.type != 'EMPTY':
            errors.append("Object '%s' must be an Empty, but it is a %s."
                          % (name, obj.type.title()))
            obj = None
        found.append(obj)
    return found[0], found[1], errors


def world_location(obj):
    """World-space location (works for parented empties)."""
    return tuple(float(c) for c in obj.matrix_world.translation)


# --------------------------------------------------------------------------
# Solve with collision avoidance
# --------------------------------------------------------------------------
def is_hose(settings):
    return getattr(settings, "curve_model", 'HOSE') == 'HOSE'


def _solve(plane, settings, value):
    if is_hose(settings):
        return hose.solve_hose(plane, settings.length_mode, value,
                               getattr(settings, "stub_length", 0.05),
                               getattr(settings, "stiffness", hose.DEFAULT_STIFFNESS),
                               settings.segments)
    return pm.solve_path(plane, settings.length_mode, value,
                         getattr(settings, "stub_length", 0.0),
                         getattr(settings, "bend_radius", 0.0),
                         getattr(settings, "roundness", 0.0))


def _collision_check(plane, path, obstacles, settings, radius):
    count = collision.collision_sample_count(path.total_length, radius,
                                             settings.segments)
    samples = pm.sample_centerline(plane, path, count)
    pts = np.array([s.point for s in samples], dtype=np.float64)
    threshold = radius + settings.collision_clearance
    hit = collision.find_collision(pts, obstacles,
                                   settings.collision_radius + radius, threshold)
    if hit is None:
        return None
    name, index, depth = hit
    return name, samples[index].s, depth


def solve_with_collisions(scene, settings, plane, exclude_names, result):
    """Solve the parabola; if it collides, look for the nearest larger value
    (arc length or sag) up to +max_extension % that is collision free.

    Returns (parabola, value_used). Raises pm.ParabolaError on failure.
    """
    mode = settings.length_mode
    value = float(settings.length)
    path, warnings = _solve(plane, settings, value)
    for w in warnings:
        result.warn(w)
    if not getattr(settings, "avoid_collisions", False):
        return path, value

    radius = 0.5 * settings.diameter
    obstacles = collision.ObstacleSet(scene, compat.get_depsgraph(scene), exclude_names)
    if not obstacles.entries:
        return path, value

    hit = _collision_check(plane, path, obstacles, settings, radius)
    if hit is None:
        return path, value

    what = "arc length" if mode == 'ARC_LENGTH' else "sag depth"
    name, s_at, _depth = hit
    result.warn("Collision: the tube with %s %.4f m hits '%s' at %.3f m from "
                "S_01. Searching a longer value (max +%.0f%%)..."
                % (what, value, name, s_at, settings.max_extension))

    v_max = value * (1.0 + settings.max_extension / 100.0)
    prev = value
    found = None
    for k in range(1, COLLISION_SCAN_STEPS + 1):
        v = value + (v_max - value) * k / COLLISION_SCAN_STEPS
        try:
            cand, _w = _solve(plane, settings, v)
        except pm.ParabolaError:
            prev = v
            continue
        if _collision_check(plane, cand, obstacles, settings, radius) is None:
            found = (v, cand)
            break
        prev = v
    if found is None:
        raise pm.ParabolaError(
            "Collision with '%s' cannot be avoided: no %s between %.4f m and "
            "%.4f m (+%.0f%%) is collision free. Move the obstacle or the empties."
            % (name, what, value, v_max, settings.max_extension))

    # Refine down to the nearest collision-free value (bisection).
    lo, (hi, best) = prev, found
    while hi - lo > COLLISION_REFINE_TOL:
        mid = 0.5 * (lo + hi)
        try:
            cand, _w = _solve(plane, settings, mid)
        except pm.ParabolaError:
            lo = mid
            continue
        if _collision_check(plane, cand, obstacles, settings, radius) is None:
            hi, best = mid, cand
        else:
            lo = mid
    result.warn("Collision avoided: %s adjusted from %.4f m to %.4f m (+%.2f%%)."
                % (what, value, hi, 100.0 * (hi - value) / value))
    result.info["adjusted"] = True
    return best, hi


# --------------------------------------------------------------------------
# Objects
# --------------------------------------------------------------------------
def remove_object(obj):
    if obj is None:
        return
    data = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if data is not None and getattr(data, "users", 1) == 0:
        try:
            bpy.data.meshes.remove(data)
        except (TypeError, ReferenceError, RuntimeError):
            pass


def _link(obj, scene, collection):
    if obj.name in scene.objects:
        return
    target = collection if collection is not None else scene.collection
    try:
        target.objects.link(obj)
    except RuntimeError:
        scene.collection.objects.link(obj)


def _get_or_create_mesh_object(name, scene, collection):
    obj = bpy.data.objects.get(name)
    if obj is not None and obj.type != 'MESH':
        raise pm.ParabolaError(
            "An object named '%s' exists but is not a mesh; rename or delete it." % name)
    if obj is None:
        mesh = bpy.data.meshes.new(name)
        obj = bpy.data.objects.new(name, mesh)
    _link(obj, scene, collection)
    return obj


def update_plane_helper(scene, plane, parabola, show, name=PLANE_NAME, collection=None):
    obj = bpy.data.objects.get(name)
    if not show:
        remove_object(obj)
        return None
    if obj is not None and obj.type != 'MESH':
        return None
    if obj is None:
        mesh = bpy.data.meshes.new(name)
        obj = bpy.data.objects.new(name, mesh)
        obj.display_type = 'WIRE'
        obj.hide_render = True
        obj.hide_select = True
        obj.show_in_front = True
    _link(obj, scene, collection)
    bm = geometry.build_plane_helper_bmesh(plane, parabola)
    try:
        bm.to_mesh(obj.data)
    finally:
        bm.free()
    obj.data.update()
    obj.matrix_world = Matrix.Translation(plane.p1)
    return obj


# --------------------------------------------------------------------------
# Generation
# --------------------------------------------------------------------------
def generate(scene, settings, s1, s2, tube_name=TUBE_NAME,
             plane_name=PLANE_NAME, collection=None):
    """Build/update the tube between empties ``s1`` and ``s2``. Returns Result."""
    result = Result()
    warning = compat.version_warning()
    if warning:
        result.warn(warning)

    for obj, label in ((s1, START_NAME), (s2, END_NAME)):
        if obj is None or obj.type != 'EMPTY':
            result.error("'%s' must be an existing Empty object." % label)
            return result

    tube_obj = bpy.data.objects.get(tube_name)
    if compat.object_in_edit_mode(tube_obj):
        result.error("'%s' is in Edit Mode. Switch to Object Mode first." % tube_name)
        return result

    p1 = world_location(s1)
    p2 = world_location(s2)
    radius = 0.5 * float(settings.diameter)
    if radius <= 0.0:
        result.error("Tube diameter must be greater than zero.")
        return result

    try:
        plane = pm.ProjectingPlane(p1, p2)
        result.info["chord"] = plane.chord_length
        result.info["horizontal"] = plane.d
        exclude = {tube_name, plane_name, s1.name, s2.name}
        path, value_used = solve_with_collisions(scene, settings, plane, exclude, result)
        samples = pm.sample_centerline(plane, path, settings.segments)
        metrics = pm.verify_centerline(plane, path, samples)
    except pm.ParabolaError as exc:
        result.error(str(exc))
        return result

    if radius * path.max_curvature() >= 1.0:
        fix = ("increase the Stiffness" if getattr(path, "is_hose", False)
               else "use a larger bend radius")
        result.warn("Tube radius (%.4f m) is not smaller than the tightest bend "
                    "of the centerline (%.4f m): the tube self-intersects there. "
                    "Use a thinner tube or %s." % (radius, 1.0 / path.max_curvature(), fix))
    if getattr(path, "is_hose", False):
        gap = path.min_self_distance(4.0 * radius)
        if gap < 2.0 * radius:
            result.warn("The two sides of the hose come within %.4f m of each other "
                        "(less than the diameter): the tube touches itself. Increase "
                        "the Stiffness or move the empties apart." % gap)

    try:
        obj = _get_or_create_mesh_object(tube_name, scene, collection)
    except pm.ParabolaError as exc:
        result.error(str(exc))
        return result

    bm = geometry.build_tube_bmesh(samples, plane, radius, settings.sides,
                                   caps=settings.caps,
                                   normalize_uv=settings.normalize_uv,
                                   origin=p1)
    geometry.write_bmesh_to_mesh(bm, obj.data)
    obj.matrix_world = Matrix.Translation(p1)      # origin at S_01
    obj[MARKER_PROP] = True

    if settings.use_default_material:
        mat = None if settings.use_checker else             material.find_scene_material(getattr(settings, "material_name", ""))
        if mat is None:
            mat, mwarn = material.ensure_material(settings.use_checker, settings.checker_scale)
            for w in mwarn:
                result.warn(w)
        if mat is not None:
            material.assign_material(obj, mat)

    update_plane_helper(scene, plane, path, settings.show_plane, plane_name, collection)

    x_low, z_low = path.lowest_point
    result.info.update({
        "object": obj.name,
        "arc_length": path.total_length,
        "parabola_length": path.lengths[pm.PIECE_PARABOLA],
        "value_used": value_used,
        "a": path.a,
        "vertex_x": path.vertex_x,
        "lowest_z": z_low,
        "sag_below_lower": min(plane.z1, plane.z2) - z_low,
        "vertex_inside": path.x1 <= path.vertex_x <= path.x2,
        "vertex_curvature": path.bottom_curvature(),
        "min_bend_radius": 1.0 / max(path.max_curvature(), 1e-12),
        "is_hose": getattr(path, "is_hose", False),
        "curve_segments": (path.N if getattr(path, "is_hose", False) else
                           pm.piece_segment_counts(path, settings.segments)[pm.PIECE_PARABOLA]),
        "bend_angles": (path.alpha, path.beta),
        "ring_count": len(samples),
        "metrics": metrics,
        "path": path,
        "plane": plane,
        "samples": samples,
    })
    result.ok = True
    result.note("Tube '%s' generated: total length %.4f m, lowest point %.4f m below "
                "the lower empty." % (obj.name, path.total_length,
                                      result.info["sag_below_lower"]))
    return result


def generate_from_scene(scene, collection=None):
    """Front-end used by the operator and live update."""
    settings = scene.parabola_tube
    s1, s2, errors = find_empties(scene)
    if errors:
        result = Result()
        for e in errors:
            result.error(e)
    else:
        try:
            result = generate(scene, settings, s1, s2, collection=collection)
        except Exception as exc:   # never crash the UI / handler
            traceback.print_exc()
            result = Result()
            result.error("Unexpected error: %s" % exc)
    # Do not keep heavy objects in the status cache.
    for key in ("path", "plane", "samples"):
        result.info.pop(key, None)
    set_status(scene, result)
    return result


def apply_static(scene):
    """Freeze the current tube: rename it so it is never regenerated again."""
    result = Result()
    obj = bpy.data.objects.get(TUBE_NAME)
    if obj is None:
        result.error("No '%s' object to apply. Generate one first." % TUBE_NAME)
        return result
    if compat.object_in_edit_mode(obj):
        result.error("Switch '%s' to Object Mode first." % TUBE_NAME)
        return result
    settings = scene.parabola_tube
    if settings.live_update:
        settings.live_update = False
    new_name = TUBE_NAME + "_static"
    obj.name = new_name
    if obj.data is not None:
        obj.data.name = obj.name
    if MARKER_PROP in obj.keys():
        del obj[MARKER_PROP]
    remove_object(bpy.data.objects.get(PLANE_NAME))
    result.ok = True
    result.note("Tube frozen as '%s'. Live update turned off; the next "
                "Generate creates a new tube." % obj.name)
    set_status(scene, result)
    return result
