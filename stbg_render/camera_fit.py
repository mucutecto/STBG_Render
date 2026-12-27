# SPDX-License-Identifier: GPL-3.0-or-later
"""Camera Fit: every camera frames its model in the Center-Cut area.

For each camera and the model it renders (05 Cameras):

  * The camera keeps its angle (rotation). It only moves in X, Y, Z.
  * It points at the model's null (the "_B" root empty): the null lies on
    the camera's optical axis. The camera moves along that axis (closer or
    farther) until the model covers FILL (80 %) of the Center-Cut Title Safe
    area of Global Parameters (margins Center Title Safe X / Y) on its
    limiting side; the other side is smaller.
  * Shift X / Y centres the model in that area (the null need not be the
    middle of the product).
  * The sensor changes only when moving is not possible: the model would come
    closer than Clip Start, or the camera would go behind scene geometry that
    is not clipped (an object of the scene on the optical axis, behind the
    model, farther than Clip Start in front of the camera), or past Clip End.

When it runs:

  * Import of a model: if it is the only model of the scene, every camera is
    fitted at once. With several models, a camera is fitted when its model is
    chosen in 05 Cameras (and cameras that already chose the imported model).
  * The null is moved, turned or scaled: the cameras that were fitted to
    that model are fitted again once the null stands still (0.2 s), so they
    follow it. Opening a file never moves a camera; a restored camera no
    longer follows.
  * Buttons in 05 Cameras > Camera Fit: all cameras, the active one, restore.

The automatic fit follows the STBG_Render Settings switch; the buttons always
work. Before the first fit the camera's position, sensor and shift are kept on
the camera ("Restore Cameras" puts them back).
"""

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty
from bpy.types import Operator, Panel, PropertyGroup
from mathutils import Vector

from . import global_params
from . import render_automation as ra
from .common import SidebarPanel, get_prefs, mark_prefs_dirty, prefs_group, ui_note

PREFS_KEY = "camera_fit"
BACKUP_KEY = "stbg_fit_backup"

# Object types whose geometry counts for the size of a model.
GEOMETRY_TYPES = {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT', 'CURVES', 'POINTCLOUD',
                  'VOLUME', 'GREASEPENCIL'}


class STBG_CameraFitSettings(PropertyGroup):
    auto_fit: BoolProperty(
        name="Fit Cameras Automatically",
        description="Import of the only model: every camera is fitted. Several models: "
                    "a camera is fitted when its model is chosen in 05 Cameras",
        default=True, update=mark_prefs_dirty)
    fill: FloatProperty(
        name="Fill",
        description="Part of the Center-Cut Title Safe area the model covers on its "
                    "limiting side (width or height)",
        min=0.05, max=1.0, default=0.8, precision=2, subtype='FACTOR',
        update=mark_prefs_dirty)


def get_settings(context=None):
    return prefs_group(PREFS_KEY, context)


def _fill(context=None):
    settings = get_settings(context)
    return settings.fill if settings is not None else 0.8


def center_cut_margins(context=None):
    """Center Title Safe margins (X, Y) of Global Parameters; the scene's
    values when the preferences are not available."""
    settings = global_params.get_settings(context)
    if settings is not None:
        return settings.center_title_x, settings.center_title_y
    return tuple((context or bpy.context).scene.safe_areas.title_center)


# =============================================================================
# GEOMETRY
# =============================================================================

def model_points(context, root):
    """World positions (N x 3) of the rendered geometry of a model: the
    vertices of its meshes, the bounding box corners of everything else
    (curves, instances). Hidden for render: skipped."""
    owners = {root} | set(root.children_recursive)
    depsgraph = context.evaluated_depsgraph_get()
    chunks = []
    for inst in depsgraph.object_instances:
        obj = inst.object
        owner = inst.parent.original if inst.is_instance and inst.parent else obj.original
        if owner not in owners or obj.type not in GEOMETRY_TYPES:
            continue
        if owner.hide_render or obj.original.hide_render:
            continue
        matrix = np.array(inst.matrix_world, dtype=np.float64)
        local = None
        if obj.type == 'MESH' and not inst.is_instance:
            mesh = obj.data
            count = len(mesh.vertices)
            if count:
                local = np.empty(count * 3, dtype=np.float64)
                mesh.vertices.foreach_get("co", local)
                local = local.reshape(-1, 3)
        if local is None:
            local = np.array([tuple(c) for c in obj.bound_box], dtype=np.float64)
        if not len(local):
            continue
        chunks.append(local @ matrix[:3, :3].T + matrix[:3, 3])
    if not chunks:
        return None
    return np.concatenate(chunks)


def _frame_units(scene, cam_data):
    """(ax, ay, sensor_attr): frame width and height in units of the fitted
    dimension, and the sensor property Blender uses (as Blender's viewplane)."""
    r = scene.render
    winx = r.resolution_x * r.pixel_aspect_x
    winy = r.resolution_y * r.pixel_aspect_y
    fit = cam_data.sensor_fit
    if fit == 'AUTO':
        fit = 'HORIZONTAL' if winx >= winy else 'VERTICAL'
    fitted = winx if fit == 'HORIZONTAL' else winy
    sensor_attr = "sensor_height" if cam_data.sensor_fit == 'VERTICAL' else "sensor_width"
    return winx / fitted, winy / fitted, sensor_attr


def _first_obstacle(context, origin, direction, model_objects, limit):
    """Distances along the ray to scene geometry that the camera can see
    (the model itself, objects hidden for render or for camera rays are
    passed through). Returns the sorted list of hit distances."""
    depsgraph = context.evaluated_depsgraph_get()
    scene = context.scene
    hits = []
    travelled = 0.0
    start = origin.copy()
    for _ in range(64):
        if limit - travelled <= 0:
            break
        hit, loc, _n, _i, obj, _m = scene.ray_cast(depsgraph, start, direction,
                                                   distance=limit - travelled)
        if not hit:
            break
        step = (loc - start).length
        travelled += step
        original = obj.original if obj is not None else None
        if (original is not None and original not in model_objects
                and not original.hide_render and getattr(original, "visible_camera", True)):
            hits.append(travelled)
            break
        start = loc + direction * 1e-4
        travelled += 1e-4
        if travelled >= limit:
            break
    return hits


# =============================================================================
# FIT
# =============================================================================

def fit_camera(context, cam_obj, roots, fill=None, margins=None, width_only=False):
    """Fit one camera to one model (a root null) or to a group of models (a
    list of roots). One model: the camera points at its null. A group: at the
    centre of the group's bounding box. width_only: only the width of the
    model fills the area (its height may be larger). Returns (message, is_error)."""
    scene = context.scene
    cam = cam_obj.data
    roots = list(roots) if isinstance(roots, (list, tuple, set)) else [roots]
    if cam_obj.type != 'CAMERA':
        return f"'{cam_obj.name}' is not a camera.", True
    if cam.type == 'PANO':
        return f"Camera '{cam_obj.name}' is panoramic: not fitted.", True
    if not roots or any(r is None or scene.objects.get(r.name) is None for r in roots):
        return f"Camera '{cam_obj.name}': its model is not in the scene.", True
    label = roots[0].name if len(roots) == 1 else f"group of {len(roots)} models"
    if any(c.type in {'TRACK_TO', 'DAMPED_TRACK', 'LOCKED_TRACK', 'CHILD_OF', 'COPY_LOCATION',
                      'COPY_TRANSFORMS', 'FOLLOW_PATH', 'LIMIT_LOCATION'} and c.enabled
           and c.influence > 0 for c in cam_obj.constraints):
        return (f"Camera '{cam_obj.name}' has constraints that move or turn it: "
                f"not fitted."), True
    if ra.find_fcurve(cam_obj, "location") is not None:
        return f"Camera '{cam_obj.name}' has an animated location: not fitted.", True

    fill = _fill(context) if fill is None else fill
    mx, my = center_cut_margins(context) if margins is None else margins
    ax, ay, sensor_attr = _frame_units(scene, cam)
    # Half size of the target box, in units of the fitted frame dimension.
    wx = fill * max(1e-6, 1.0 - mx) * ax / 2.0
    wy = fill * max(1e-6, 1.0 - my) * ay / 2.0

    chunks = [p for p in (model_points(context, r) for r in roots) if p is not None]
    if not chunks:
        return f"{label}: no visible geometry.", True
    points = np.concatenate(chunks)

    mw = cam_obj.matrix_world
    rot = mw.to_3x3().normalized()
    back = Vector(rot.col[2]).normalized()   # the camera looks along -back
    if len(roots) == 1:
        null = roots[0].matrix_world.translation.copy()
    else:   # a group: the middle of everything
        null = Vector(((points.min(axis=0) + points.max(axis=0)) / 2.0).tolist())
    r_np = np.array(rot, dtype=np.float64)
    # Model in camera axes, relative to the null: vz > 0 is towards the camera.
    v = (points - np.array(null)) @ r_np
    vx, vy, vz = v[:, 0], v[:, 1], v[:, 2]

    clip_start, clip_end = cam.clip_start, cam.clip_end
    t_now = (mw.translation - null).dot(back)

    if cam.type == 'ORTHO':
        # Distance does not change the size: keep it, but the model must lie
        # between the clipping planes.
        t = max(t_now, float(vz.max()) + clip_start * 1.02 + 1e-4)
        half_x = (vx.max() - vx.min()) / 2.0
        half_y = (vy.max() - vy.min()) / 2.0
        scale = max(half_x / wx, 0.0 if width_only else half_y / wy, 1e-6)
        _backup(cam_obj)
        _place(cam_obj, null, back, t, t_now)
        cam.ortho_scale = scale
        cam.shift_x = float((vx.max() + vx.min()) / 2.0 / scale)
        cam.shift_y = float((vy.max() + vy.min()) / 2.0 / scale)
        return (f"Camera '{cam_obj.name}' fitted to '{label}' "
                f"(orthographic scale {scale:.3f})."), False

    lens = cam.lens
    sensor_now = getattr(cam, sensor_attr)
    wanted = sensor_now / lens          # frame size at depth 1 with this sensor

    def need(t):
        """Frame size at depth 1 the model needs with the camera at t, and
        the centre of the model's image (both in tangent units)."""
        depth = t - vz
        tx, ty = vx / depth, vy / depth
        half_x = (tx.max() - tx.min()) / 2.0
        half_y = (ty.max() - ty.min()) / 2.0
        centre = ((tx.max() + tx.min()) / 2.0, (ty.max() + ty.min()) / 2.0)
        if width_only:
            return half_x / wx, centre
        return max(half_x / wx, half_y / wy), centre

    # Closest: the nearest point of the model beyond Clip Start.
    t_min = float(vz.max()) + clip_start * 1.02 + 1e-4
    # Farthest: the farthest point inside Clip End ...
    t_max = float(vz.min()) + clip_end * 0.98
    # ... and not behind scene geometry the camera would then see. Geometry
    # nearer to the camera than Clip Start is clipped; obstacles that the
    # current position already accepts (visible in front of it) are ignored.
    model_objects = set()
    for r in roots:
        model_objects |= {r} | set(r.children_recursive)
    probe = null + back * max(0.0, float(vz.max()))
    limit = max(t_max, t_now) + clip_start + 1.0
    note = ""
    for h in _first_obstacle(context, probe, back, model_objects, limit):
        h += max(0.0, float(vz.max()))
        if h + clip_start > t_now - 1e-6:
            bound = h + clip_start * 0.98
            if bound < t_max:
                t_max = bound
                note = " (scene geometry behind the camera)"
    t_max = max(t_max, t_min)

    size_min, _c = need(t_min)
    size_max, _c = need(t_max)
    if size_min <= wanted:
        t, size = t_min, size_min          # Too small even when closest.
        reason = " Sensor made smaller: the model is small for Clip Start."
    elif size_max >= wanted:
        t, size = t_max, size_max          # Too big even when farthest.
        reason = " Sensor made larger" + (note or " (Clip End)") + "."
    else:
        lo, hi = t_min, t_max
        for _ in range(80):
            mid = (lo + hi) / 2.0
            if need(mid)[0] > wanted:
                lo = mid
            else:
                hi = mid
        t, size = hi, wanted
        reason = ""
    reached, (cx, cy) = need(t)
    if reason:
        size = reached   # sensor follows the model; otherwise it stays as it is

    sensor = size * lens
    if sensor < 1.0:   # Blender's smallest sensor
        sensor = 1.0
        reason += " Sensor at its minimum (1 mm)."
    _backup(cam_obj)
    _place(cam_obj, null, back, t, t_now)
    if abs(sensor - sensor_now) > 1e-6:
        setattr(cam, sensor_attr, sensor)
    frame = sensor / lens
    cam.shift_x = float(cx / frame)
    cam.shift_y = float(cy / frame)
    return (f"Camera '{cam_obj.name}' fitted to '{label}'"
            f"{' (width)' if width_only else ''}: {t:.3f} m from the "
            f"{'null' if len(roots) == 1 else 'group centre'}, "
            f"sensor {sensor:.2f} mm, shift {cam.shift_x:.3f} / {cam.shift_y:.3f}."
            f"{reason}"), False


def _place(cam_obj, null, back, t, t_now):
    """Camera on the null's optical axis at distance t; rotation unchanged."""
    mw = cam_obj.matrix_world.copy()
    mw.translation = null + back * t
    cam_obj.matrix_world = mw
    cam = cam_obj.data
    if cam.dof.use_dof and cam.dof.focus_object is None:
        cam.dof.focus_distance = max(0.0, cam.dof.focus_distance + (t - t_now))


def _backup(cam_obj):
    """Keep the camera as it was before the first fit."""
    if BACKUP_KEY in cam_obj:
        return
    cam = cam_obj.data
    cam_obj[BACKUP_KEY] = {
        "matrix": [v for row in cam_obj.matrix_world for v in row],
        "sensor_width": cam.sensor_width, "sensor_height": cam.sensor_height,
        "shift_x": cam.shift_x, "shift_y": cam.shift_y,
        "ortho_scale": cam.ortho_scale, "focus_distance": cam.dof.focus_distance,
    }


def restore_camera(cam_obj):
    data = cam_obj.get(BACKUP_KEY)
    if data is None:
        return False
    from mathutils import Matrix
    m = list(data["matrix"])
    cam_obj.matrix_world = Matrix([m[0:4], m[4:8], m[8:12], m[12:16]])
    cam = cam_obj.data
    for key in ("sensor_width", "sensor_height", "shift_x", "shift_y", "ortho_scale"):
        setattr(cam, key, data[key])
    cam.dof.focus_distance = data["focus_distance"]
    del cam_obj[BACKUP_KEY]
    return True


def scene_cameras(scene):
    return sorted((o for o in scene.objects if o.type == 'CAMERA'),
                  key=lambda o: ra.natural_key(o.name))


FIT_MODES = (
    ('FIT', "Fit", "The model covers the Fill of the Center-Cut area on its limiting "
                   "side (width or height)"),
    ('WIDTH', "Width", "Only the width of the model covers the Fill of the Center-Cut "
                       "width; the height may be larger"),
    ('KEEP', "Not Moved", "This camera is never fitted; it stays as it is"),
)


def all_roots(scene):
    """Roots of every imported model that is in the scene."""
    return [e.root for e in scene.ra_imported_models
            if e.root is not None and scene.objects.get(e.root.name) is not None]


def camera_targets(scene, cam_obj):
    """(roots, width_only, error) that the camera frames, from its own choice:
    'Whole Group' frames every imported model, otherwise the model it renders
    (05 Cameras). Mode 'Not Moved': ([], False, None)."""
    mode = getattr(cam_obj, "stbg_fit_mode", 'FIT')
    if mode == 'KEEP':
        return [], False, None
    if getattr(cam_obj, "stbg_fit_group", False):
        roots = all_roots(scene)
        if not roots:
            return [], False, "no model imported. Import a model first."
        return roots, mode == 'WIDTH', None
    _model, root, err = ra.model_for_camera(scene, cam_obj)
    if err:
        return [], False, err
    return [root], mode == 'WIDTH', None


def fit_by_choice(context, cam_obj):
    """Fit a camera as it is set up. Returns (message, is_error, skipped)."""
    roots, width_only, err = camera_targets(context.scene, cam_obj)
    if err:
        return f"Camera '{cam_obj.name}': {err}", True, False
    if not roots:
        return f"Camera '{cam_obj.name}' is set to 'Not Moved'.", False, True
    message, is_error = fit_camera(context, cam_obj, roots, width_only=width_only)
    return message, is_error, False


def fit_cameras(context, cameras):
    """Fit each camera as it is set up (05 Cameras and Camera Fit).
    Returns (fitted, messages of the cameras that were not fitted)."""
    fitted, errors = 0, []
    for cam_obj in cameras:
        message, is_error, skipped = fit_by_choice(context, cam_obj)
        if is_error:
            errors.append(message)
        elif not skipped:
            fitted += 1
    return fitted, errors


def _auto_enabled(context):
    settings = get_settings(context)
    prefs = get_prefs(context)
    return (settings is not None and settings.auto_fit
            and getattr(prefs, "use_stbg_settings", True))


# =============================================================================
# AUTOMATIC FIT (hooks of Render Automation)
# =============================================================================

def after_import(context, model_name, root):
    """Called by Import Model. Only model: every camera. Several: the cameras
    that already chose this model in 05 Cameras."""
    if not _auto_enabled(context):
        return None
    scene = context.scene
    if len(scene.ra_imported_models) == 1:
        cameras = scene_cameras(scene)
    elif scene.ra_per_camera_models:
        cameras = [c for c in scene_cameras(scene) if c.ra_render_model.strip() == model_name]
    else:
        cameras = []
    if not cameras:
        if len(scene.ra_imported_models) > 1:
            return "Cameras: choose the model of each camera in 05 Cameras to fit it."
        return None
    fitted, errors = fit_cameras(context, cameras)
    note = f"Cameras fitted: {fitted} of {len(cameras)}."
    if errors:
        note += " " + " ".join(errors)
    return note


def on_camera_model(cam_obj, context):
    """Called when a camera's model is chosen in 05 Cameras."""
    scene = context.scene
    name = cam_obj.ra_render_model.strip()
    if not name or not scene.ra_per_camera_models or not _auto_enabled(context):
        return
    entry = scene.ra_imported_models.get(name)
    if entry is None or entry.root is None:
        return
    message, is_error, skipped = fit_by_choice(context, cam_obj)
    if not skipped:
        ra.set_status(context, message, is_error)


def on_fit_choice(cam_obj, context):
    """'Whole Group' or the mode of a camera changed: fit it again."""
    if not _auto_enabled(context) or not all_roots(context.scene):
        return
    message, is_error, skipped = fit_by_choice(context, cam_obj)
    if not skipped:
        ra.set_status(context, message, is_error)


# =============================================================================
# FOLLOW THE NULL: a moved, turned or scaled "_B" null refits its cameras
# =============================================================================

# Last known world matrix of every model null, by object name ("scene/name").
_NULL_MATRICES = {}
# Nulls that moved and wait for the refit (the timer runs once the null has
# been still for FOLLOW_DELAY seconds, so dragging stays smooth).
_PENDING = set()
FOLLOW_DELAY = 0.2


def _matrix_key(obj):
    return tuple(round(v, 7) for row in obj.matrix_world for v in row)


def _model_roots(scene):
    roots = {}
    for entry in getattr(scene, "ra_imported_models", ()):
        if entry.root is not None and scene.objects.get(entry.root.name) is not None:
            roots[f"{scene.name}/{entry.root.name}"] = entry.root
    return roots


def _follow_cameras(scene, root):
    """Cameras that follow this null: fitted before (not restored) and
    framing this model (alone or in the whole group)."""
    cameras = []
    for cam in scene_cameras(scene):
        if BACKUP_KEY not in cam:
            continue
        roots, _width, err = camera_targets(scene, cam)
        if not err and root in roots:
            cameras.append(cam)
    return cameras


@persistent
def _on_depsgraph_update(scene, _depsgraph=None):
    try:
        roots = _model_roots(scene)
        changed = False
        for key, root in roots.items():
            matrix = _matrix_key(root)
            old = _NULL_MATRICES.get(key)
            _NULL_MATRICES[key] = matrix
            if old is not None and old != matrix:
                _PENDING.add(key)
                changed = True
        if changed:
            # Restart the delay on every move: the refit runs when the null
            # stops moving.
            if bpy.app.timers.is_registered(_refit_pending):
                bpy.app.timers.unregister(_refit_pending)
            bpy.app.timers.register(_refit_pending, first_interval=FOLLOW_DELAY)
    except Exception as exc:  # noqa: BLE001 - a handler must never raise
        print("STBG_Render: camera follow:", exc)


def _refit_pending():
    context = bpy.context
    keys = set(_PENDING)
    _PENDING.clear()
    if ra.render_job_running() or not _auto_enabled(context):
        return None
    scene = context.scene
    roots = _model_roots(scene)
    cameras = []
    for key in keys:
        root = roots.get(key)
        if root is None:
            continue
        for cam in _follow_cameras(scene, root):
            if cam not in cameras:   # a group camera once, also if several moved
                cameras.append(cam)
    fitted, errors = fit_cameras(context, cameras)
    if fitted or errors:
        message = f"Null moved: {fitted} camera(s) refitted."
        if errors:
            message += " " + " ".join(errors)
        ra.set_status(context, message, bool(errors))
        ra.redraw('VIEW_3D')
    return None


@persistent
def _on_load(*_args):
    # Another file: remember its nulls before anything can move.
    _NULL_MATRICES.clear()
    _PENDING.clear()


# =============================================================================
# OPERATORS
# =============================================================================

class STBG_OT_fit_cameras(Operator):
    """Move each camera (same angle) so its model covers the Center-Cut area; sensor and shift as needed"""
    bl_idname = "stbg_render.fit_cameras"
    bl_label = "Fit Cameras"
    bl_options = {'REGISTER', 'UNDO'}

    active_only: BoolProperty(name="Active Camera Only", default=False)

    def execute(self, context):
        scene = context.scene
        if self.active_only:
            cam = scene.camera
            if cam is None:
                return ra.fail(self, context, "The scene has no active camera.")
            cameras = [cam]
        else:
            cameras = scene_cameras(scene)
            if not cameras:
                return ra.fail(self, context, "The scene has no cameras.")
        fitted, errors = fit_cameras(context, cameras)
        for error in errors:
            self.report({'WARNING'}, error)
        message = f"{fitted} of {len(cameras)} camera(s) fitted."
        if errors:
            message += " " + " ".join(errors)
        self.report({'INFO'}, message)
        ra.set_status(context, message, fitted == 0)
        return {'FINISHED'} if fitted else {'CANCELLED'}


class STBG_OT_restore_cameras(Operator):
    """Put every fitted camera back where it was before its first fit (position, sensor, shift)"""
    bl_idname = "stbg_render.restore_cameras"
    bl_label = "Restore Cameras"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        count = sum(1 for c in scene_cameras(context.scene) if restore_camera(c))
        message = f"{count} camera(s) restored."
        self.report({'INFO'}, message)
        ra.set_status(context, message)
        return {'FINISHED'}


# =============================================================================
# PANEL
# =============================================================================

class STBG_PT_camera_fit(SidebarPanel, Panel):
    bl_idname = "STBG_PT_camera_fit"
    bl_label = "Camera Fit"
    bl_parent_id = "RA_PT_cameras"
    bl_order = 1

    def draw_header(self, context):
        settings = get_settings(context)
        if settings is not None:
            self.layout.prop(settings, "auto_fit", text="")

    def draw(self, context):
        layout = self.layout
        settings = get_settings(context)
        if settings is None:
            layout.label(text="Preferences not available.", icon='ERROR')
            return
        mx, my = center_cut_margins(context)
        row = layout.row()
        row.prop(settings, "fill")
        ui_note(layout, f"The model covers {settings.fill:.0%} of the Center-Cut Title "
                        f"Safe area ({1 - mx:.0%} x {1 - my:.0%} of the frame, Global "
                        f"Parameters). The camera keeps its angle and points at the "
                        f"model's null; Shift centres the model, the sensor changes only "
                        f"when moving is not possible.")
        if settings.auto_fit:
            if not getattr(get_prefs(context), "use_stbg_settings", True):
                ui_note(layout, "Automatic fit is off while STBG_Render Settings is off.",
                        icon='INFO')
            else:
                ui_note(layout, "Automatic: one model, all cameras on import; several "
                                "models, a camera when its model is chosen. Moving the "
                                "model's null refits its cameras.")
        cameras = scene_cameras(context.scene)
        if cameras:
            col = layout.column(align=True)
            for cam in cameras:
                row = col.row(align=True)
                split = row.split(factor=0.2, align=True)
                split.label(text=cam.name, icon='CAMERA_DATA')
                split.prop(cam, "stbg_fit_group", text="Group", toggle=True)
                split.prop(cam, "stbg_fit_mode", text="")
            ui_note(layout, "Group: the camera frames every imported model together. "
                            "Width: only the width fills the area. Not Moved: never "
                            "fitted.")
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator(STBG_OT_fit_cameras.bl_idname, text="Fit All",
                     icon='VIEW_CAMERA').active_only = False
        row.operator(STBG_OT_fit_cameras.bl_idname, text="Fit Active",
                     icon='CAMERA_DATA').active_only = True
        if any(BACKUP_KEY in c for c in scene_cameras(context.scene)):
            layout.operator(STBG_OT_restore_cameras.bl_idname, icon='LOOP_BACK')


property_classes = (STBG_CameraFitSettings,)
classes = (STBG_OT_fit_cameras, STBG_OT_restore_cameras, STBG_PT_camera_fit)

_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def _drop_hooks():
    ra.AFTER_IMPORT_HOOKS[:] = [h for h in ra.AFTER_IMPORT_HOOKS
                                if getattr(h, "__name__", "") != "after_import"]
    ra.CAMERA_MODEL_HOOKS[:] = [h for h in ra.CAMERA_MODEL_HOOKS
                                if getattr(h, "__name__", "") != "on_camera_model"]


_HANDLERS = (("depsgraph_update_post", "_on_depsgraph_update"), ("load_post", "_on_load"))


def _drop_handlers():
    # By name: after Reload Scripts the old functions are other objects.
    for kind, name in _HANDLERS:
        handlers = getattr(bpy.app.handlers, kind)
        for func in [h for h in handlers if getattr(h, "__name__", "") == name
                     and getattr(h, "__module__", "") == __name__]:
            handlers.remove(func)
    if bpy.app.timers.is_registered(_refit_pending):
        bpy.app.timers.unregister(_refit_pending)


def _fit_choice_update(self, context):
    try:
        on_fit_choice(self, context)
    except Exception as exc:  # noqa: BLE001 - an update callback must not raise
        ra.set_status(context, f"Camera fit: {exc}", True)


def register():
    _register_classes()
    bpy.types.Object.stbg_fit_group = BoolProperty(
        name="Whole Group",
        description="The camera frames every imported model together (aimed at the "
                    "middle of the group) instead of the model it renders",
        default=False, update=_fit_choice_update)
    bpy.types.Object.stbg_fit_mode = EnumProperty(
        name="Fit", description="How the camera frames its model or group",
        items=FIT_MODES, default='FIT', update=_fit_choice_update)
    _drop_hooks()
    ra.AFTER_IMPORT_HOOKS.append(after_import)
    ra.CAMERA_MODEL_HOOKS.append(on_camera_model)
    _drop_handlers()
    for kind, name in _HANDLERS:
        getattr(bpy.app.handlers, kind).append(globals()[name])
    _NULL_MATRICES.clear()


def unregister():
    _drop_handlers()
    _drop_hooks()
    for attr in ("stbg_fit_group", "stbg_fit_mode"):
        if hasattr(bpy.types.Object, attr):
            delattr(bpy.types.Object, attr)
    _unregister_classes()
