# SPDX-License-Identifier: GPL-3.0-or-later
"""
Render tab - product rendering helper.

Workflow (3D Viewport Sidebar > STBG_Render > Render):
  1. Choose the source scene (currently open scene, or a scene .blend file).
  2. Choose the collection of that scene that receives the imported model.
  3. Choose a model .blend file and import its "_B" hierarchy into that
     collection. The hierarchy is moved to the paired "_T" empty (location
     only, optional rotation) and is NOT parented to it. The "_T" empty only
     marks the position and may be anywhere in the scene.
  4. Save the result as "{model}_Szene.blend" ("Set_{model}_Szene.blend"
     when more than one model is imported).
  5. Render manually in Blender's normal render window (current frame, the
     scene's frame range, or Ctrl+F12). Output file
     names are built from the model name, the animated material index
     (finish), the date, the active camera and a configurable prefix/suffix.

Persistent settings (folders, tables, naming) live in the add-on preferences,
so they survive opening other .blend files. Per-file state (selected
collection, imported model name) lives on the Scene and is saved with the
.blend file.
"""

import os
import re
from datetime import datetime

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.app.handlers import persistent
from bpy.types import AddonPreferences, Operator, Panel, PropertyGroup, UIList
from mathutils import Matrix

from ..common import (  # noqa: F401 - several are used by the other tabs as ra.*
    ADDON_ID, SidebarPanel, addon_version, draw_wrapped, edit_list, get_prefs, list_buttons,
    mark_prefs_dirty, redraw, ui_action, ui_field, ui_note,
)


# =============================================================================
# 1. CONSTANTS AND DEFAULT DATA
# =============================================================================

# Identifier used in dynamic dropdowns when there is nothing to choose.
NONE_ID = "__NONE__"

# Default "_B" (import) -> "_T" (scene) empty pairs. Editable in the UI.
DEFAULT_EMPTY_PAIRS = (
    ("WT01_B", "WT01_T"),
    ("WT02_B", "WT02_T"),
    ("WA01_B", "WA01_T"),
    ("WA02_B", "WA02_T"),
    ("WA03_B", "WA03_T"),
    ("DU01_B", "DU01_T"),
    ("DU02_B", "DU02_T"),
    ("DU03_B", "DU03_T"),
    ("DU04_B", "DU04_T"),
    ("DU05_B", "DU05_T"),
)

# Default material index -> finish suffix mapping. Editable in the UI.
# Index 0 is Chrom: nothing is added to the file name.
DEFAULT_FINISH_MAP = (
    # (material index, finish, file name suffix)
    (0, "Chrom", ""),
    (1, "Rose Gold", "_RG"),
    (2, "Mattblack", "_S"),
    (3, "Dark Bronze", "_DB"),
    (4, "Brushed Nickel", "_BN"),
    (5, "Brushed Gold", "_BG"),
    (6, "Brushed Copper", "_BC"),
    (7, "Brushed Warm Bronze", "_BWB"),
    (8, "Brushed Gun Metal", "_BGM"),
    (9, "Brushed Steel", "_BS"),
)
# Version of the default table. Tables saved before (1.0-1.5: other index
# order, no finish names) that still hold an old default are replaced once.
FINISH_MAP_VERSION = 2
OLD_FINISH_MAPS = (
    [(0, ""), (1, "_S"), (2, "_RG"), (3, "_BN"), (4, "_BG"), (5, "_BC"), (6, "_BWB"),
     (7, "_BDB"), (8, "_BGM"), (9, "_BS")],
    [(0, ""), (1, "_S"), (2, "_RG"), (3, "_BN"), (4, "_BG"), (5, "_BC"), (6, "_BWB"),
     (7, "_DB"), (8, "_BGM"), (9, "_BS")],
)

# Data-block collections checked when cleaning up data that was appended
# together with the model but is not used by the imported hierarchy.
# Missing attributes (differences between Blender versions) are skipped.
CLEANUP_ID_TYPES = (
    "objects", "meshes", "curves", "hair_curves", "pointclouds", "volumes",
    "metaballs", "lattices", "fonts", "armatures", "lights", "cameras",
    "grease_pencils", "materials", "node_groups", "textures", "images",
    "actions", "collections",
)

# Blender requires Python to keep a reference to the strings returned by
# dynamic EnumProperty callbacks, otherwise the UI can show garbage.
_ENUM_CACHE = {"scene_files": [], "model_files": [], "collections": []}


# =============================================================================
# 2. GENERAL HELPERS
# =============================================================================

def make_dir_update(attr_name):
    """Update callback factory: convert "//" relative folders to absolute.

    Relative paths would be resolved against whichever .blend file is open,
    which changes during the workflow, so folders are stored as absolute.
    """
    def _update(self, context):
        value = getattr(self, attr_name)
        if value.startswith("//"):
            # Setting the value triggers this callback again, but then the
            # path is absolute and nothing more happens.
            setattr(self, attr_name, os.path.normpath(bpy.path.abspath(value)))
            return
        mark_prefs_dirty(self, context)
    return _update


def base_name(name):
    """Strip Blender's numeric duplicate suffix, e.g. 'WT01_B.001' -> 'WT01_B'."""
    return re.sub(r"\.\d{3,}$", "", name)


def abs_dir(path):
    """Resolve a (possibly relative) folder path to an absolute path."""
    if not path or not path.strip():
        return ""
    return os.path.normpath(bpy.path.abspath(path.strip()))


def same_path(a, b):
    """Compare two file paths in a platform independent way."""
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(os.path.abspath(bpy.path.abspath(p))))
    return norm(a) == norm(b)


def list_blend_files(folder):
    """Return the sorted .blend file names found directly in a folder."""
    directory = abs_dir(folder)
    if not directory or not os.path.isdir(directory):
        return []
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(
        (n for n in names
         if n.lower().endswith(".blend") and os.path.isfile(os.path.join(directory, n))),
        key=str.lower,
    )


def selected_file_path(folder, identifier, label):
    """Build and validate the full path of a file chosen in a dropdown.

    Returns (path, error_message). Exactly one of both is None.
    """
    directory = abs_dir(folder)
    if not directory:
        return None, f"No {label} folder is set."
    if not os.path.isdir(directory):
        return None, f"The {label} folder does not exist: {directory}"
    if not identifier or identifier == NONE_ID:
        return None, f"No {label} file is selected."
    path = os.path.join(directory, identifier)
    if not os.path.isfile(path):
        return None, f"The {label} file was not found: {path}"
    return path, None


def selected_scene_path(prefs):
    return selected_file_path(prefs.scene_folder, prefs.scene_file, "scene")


def selected_model_path(prefs):
    return selected_file_path(prefs.model_folder, prefs.model_file, "model")


def set_status(context, message, is_error=False):
    """Store the last message so the panel can show it."""
    wm = context.window_manager
    wm.ra_status = message
    wm.ra_status_is_error = is_error


def fail(operator, context, message):
    """Report an error in the status bar and the panel, then cancel."""
    operator.report({'ERROR'}, message)
    set_status(context, message, is_error=True)
    return {'CANCELLED'}


# =============================================================================
# 3. DYNAMIC DROPDOWN ITEMS
# =============================================================================

def blend_file_items(kind):
    """Dropdown items factory: .blend files in the '<kind>_folder'."""
    def items(self, context):
        folder = getattr(self, kind + "_folder")
        result = [(f, f, os.path.join(abs_dir(folder), f)) for f in list_blend_files(folder)]
        if not result:
            result = [(NONE_ID, "No .blend files found", f"Set a valid {kind} folder")]
        _ENUM_CACHE[kind + "_files"] = result
        return result
    return items


def collection_items(self, context):
    """Dropdown items: collections that exist in this scene (self = Scene)."""
    seen = set()
    items = []
    for coll in sorted(self.collection.children_recursive, key=lambda c: c.name.lower()):
        if coll.name in seen:
            continue
        seen.add(coll.name)
        items.append((coll.name, coll.name, f"Collection '{coll.name}'"))
    if not items:
        items = [(NONE_ID, "No collections in scene", "The scene has no collections")]
    _ENUM_CACHE["collections"] = items
    return items


def get_selected_collection(scene):
    """Return the collection chosen in the dropdown, if it belongs to the scene."""
    try:
        name = scene.ra_collection
    except Exception:
        return None
    if not name or name == NONE_ID:
        return None
    for coll in scene.collection.children_recursive:
        if coll.name == name:
            return coll
    return None


# =============================================================================
# 4. TABLE VALIDATION (EMPTY PAIRS AND FINISH MAPPING)
# =============================================================================

def validated_pairs(prefs):
    """Return ({b_name: t_name}, error). Pairs must be complete and one-to-one."""
    pairs = {}
    seen_t = set()
    for row, item in enumerate(prefs.empty_pairs, start=1):
        b_name, t_name = item.b_name.strip(), item.t_name.strip()
        if not b_name or not t_name:
            return None, f"Empty pair row {row} is incomplete."
        if b_name in pairs:
            return None, f"Import empty '{b_name}' appears in more than one pair."
        if t_name in seen_t:
            return None, f"Scene empty '{t_name}' appears in more than one pair."
        pairs[b_name] = t_name
        seen_t.add(t_name)
    if not pairs:
        return None, "The empty pairs table is empty."
    return pairs, None


def validated_finish_map(prefs):
    """Return ({index: suffix}, error). Each index may appear only once."""
    mapping = {}
    for item in prefs.finish_map:
        if item.index in mapping:
            return None, f"Index {item.index} appears more than once in the finish mapping."
        mapping[item.index] = item.suffix.strip()
    if not mapping:
        return None, "The finish mapping table is empty."
    return mapping, None


def fill_default_pairs(prefs):
    prefs.empty_pairs.clear()
    for b_name, t_name in DEFAULT_EMPTY_PAIRS:
        item = prefs.empty_pairs.add()
        item.b_name = b_name
        item.t_name = t_name
    prefs.empty_pairs_index = 0


def fill_default_finish_map(prefs):
    prefs.finish_map.clear()
    for index, label, suffix in DEFAULT_FINISH_MAP:
        item = prefs.finish_map.add()
        item.index = index
        item.label = label
        item.suffix = suffix
    prefs.finish_map_index = 0
    prefs.finish_map_version = FINISH_MAP_VERSION


def migrate_finish_map(prefs):
    """Once per older table: an untouched old default becomes the current
    default; an edited table is kept and gets the finish names by suffix."""
    if prefs.finish_map_version >= FINISH_MAP_VERSION:
        return False
    rows = [(e.index, e.suffix.strip()) for e in prefs.finish_map]
    if rows in OLD_FINISH_MAPS:
        fill_default_finish_map(prefs)
        return True
    names = {suffix: label for _i, label, suffix in DEFAULT_FINISH_MAP}
    for entry in prefs.finish_map:
        if not entry.label:
            entry.label = names.get(entry.suffix.strip(), "")
    prefs.finish_map_version = FINISH_MAP_VERSION
    return True


def finish_entry(prefs, index):
    """The row of the finish table for a material index, or None."""
    return next((e for e in prefs.finish_map if e.index == index), None)


def finish_text(entry):
    """'Rose Gold (_RG)' / 'Chrom (no suffix)'."""
    suffix = entry.suffix.strip() or "no suffix"
    return f"{entry.label} ({suffix})" if entry.label else suffix


# =============================================================================
# 5. FINISH (MATERIAL INDEX) DETECTION
# =============================================================================

def material_matches(material, wanted):
    """True if the material name CONTAINS the wanted text, ignoring case.

    Example: 'Steinberg_Flat' matches 'Steinberg_Flat', 'steinberg_flat.001'
    and 'MAT_Steinberg_Flat_v2'.
    """
    return material is not None and bool(wanted) and wanted.lower() in material.name.lower()


def hierarchy_objects(scene, root):
    """Return root + all descendants if root is in the scene, else None."""
    if root is None or scene.objects.get(root.name) is None:
        return None
    return [root] + list(root.children_recursive)


def find_finish_objects(scene, prefs, root=None):
    """Return [(object, material)] for all objects using the finish material.

    With a model root, only that model's hierarchy is searched (each imported
    model carries its own copy of the finish material). Without a root the
    whole scene is searched. Objects are sorted by name, so "the first one
    found" is deterministic.
    """
    wanted = prefs.finish_material.strip()
    found = []
    if not wanted:
        return found
    candidates = hierarchy_objects(scene, root)
    if candidates is None:
        candidates = scene.objects
    for obj in sorted(candidates, key=lambda o: o.name):
        for slot in obj.material_slots:
            if material_matches(slot.material, wanted):
                found.append((obj, slot.material))
                break
    return found


def find_fcurve(id_block, data_path):
    """Return the F-Curve that animates data_path on id_block, or None.

    Supports slotted/layered actions (Blender 4.4+ and 5.x, where
    Action.fcurves no longer exists) and legacy actions (Blender 4.0-4.3).
    """
    anim = getattr(id_block, "animation_data", None)
    if anim is None or anim.action is None:
        return None
    action = anim.action

    slot = getattr(anim, "action_slot", None)
    layers = getattr(action, "layers", None)
    if slot is not None and layers is not None:
        for layer in layers:
            for strip in layer.strips:
                if not hasattr(strip, "channelbag"):
                    continue
                bag = strip.channelbag(slot)
                if bag is not None:
                    fcurve = bag.fcurves.find(data_path)
                    if fcurve is not None:
                        return fcurve

    legacy = getattr(action, "fcurves", None)
    if legacy is not None:
        try:
            return legacy.find(data_path)
        except Exception:
            return None
    return None


def finish_index_at(prefs, obj, material, frame):
    """Return the finish (material) index for a frame.

    The F-Curve is evaluated directly at that frame. This does not change the
    scene frame, and it is correct during Ctrl+F12: Blender renders an
    animation with its own depsgraph and does NOT update the original
    property per frame, so reading material.pass_index there would be wrong.
    Without animation the static property value is used.
    """
    target = obj if prefs.index_source == 'OBJECT' else material
    fcurve = find_fcurve(target, "pass_index")
    if fcurve is not None:
        return int(round(fcurve.evaluate(frame)))
    return int(target.pass_index)


def camera_for_frame(scene, frame):
    """Return the camera Blender renders at a frame.

    Timeline markers bound to cameras switch the active camera during an
    animation render (same rule as Blender). Without such markers the
    scene's active camera is used. The add-on never changes the camera.
    """
    markers = [m for m in scene.timeline_markers if m.camera is not None]
    if not markers:
        return scene.camera
    before = [m for m in markers if m.frame <= frame]
    if before:
        return max(before, key=lambda m: m.frame).camera
    return min(markers, key=lambda m: m.frame).camera


# =============================================================================
# 6. OUTPUT FILE NAME
# =============================================================================

def build_file_name(prefs, model, finish, camera_name, when=None):
    """Build the output file name.

    {SERIES_PRODUCT}[_{VARIATION}]{FINISH}_{YYMM}{PREFIX}{CAMERA}{SUFFIX}.png
    The prefix keeps its own leading underscore ("_st"), exactly like the
    suffix ("_q_o"). Example: 100_1814_3_S_2611_st3_q_o.png
    """
    yymm = (when or datetime.now()).strftime("%y%m")
    return f"{model}{finish}_{yymm}{prefs.name_prefix}{camera_name}{prefs.name_suffix}.png"


def unique_path(path, overwrite):
    """Return path, or path with _01, _02 ... appended if it must not be overwritten."""
    if overwrite or not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    counter = 1
    while True:
        candidate = f"{stem}_{counter:02d}{ext}"
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def scene_has_models(scene):
    """True if models were imported into this scene by the add-on."""
    return (len(getattr(scene, "ra_imported_models", ())) > 0
            or bool(getattr(scene, "ra_model_name", "").strip()))


def model_for_camera(scene, camera):
    """Return (model_name, root_object, error) for a camera.

    'Model per camera' off (default): every camera renders the single
    imported model. With several models, the model in the 'Name' field of
    '06 Save Scene' (the last imported one) is used.
    'Model per camera' on:
    1. The model assigned to the camera in '05 Camera Models'.
    2. If nothing is assigned and exactly one model is imported: that model.
    Scenes from older versions: the stored model name.
    """
    models = scene.ra_imported_models
    name = scene.ra_model_name.strip()
    per_camera = getattr(scene, "ra_per_camera_models", False)
    assigned = camera.ra_render_model.strip() if per_camera and camera is not None else ""
    if assigned:
        entry = models.get(assigned)
        if entry is None:
            return None, None, (f"camera '{camera.name}' uses the model '{assigned}', "
                                f"which is not imported in this scene.")
    elif len(models) == 1:
        entry = models[0]
    elif len(models) > 1:
        if per_camera:
            return None, None, (f"camera '{camera.name}' has no model assigned. "
                                f"Choose one in '05 Camera Models'.")
        entry = models.get(name) or models[len(models) - 1]
    elif name:  # Scenes from older versions: only the stored model name.
        return name, scene.ra_imported_root, None
    else:
        return None, None, "no model imported. Import a model first."
    return entry.name, entry.root, None


_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|]')


def clean_set_name(text):
    """The set name as typed, without the characters Windows does not allow."""
    return _BAD_NAME_CHARS.sub("", text or "").strip()


def camera_file_name(scene, camera, model):
    """Return the name block of the file name for a camera.

    With '05 Cameras' on and a set name typed for the camera (a camera that
    shows several products), the set name replaces the model name. The finish
    is still read from the chosen model. Otherwise: the model name.
    """
    if camera is not None and getattr(scene, "ra_per_camera_models", False):
        name = clean_set_name(getattr(camera, "ra_render_name", ""))
        if name:
            return name
    return model


def camera_number(scene, camera, model):
    """Return the camera number written into the file name ({camera}).

    'Model per camera' off: the camera name, as before.
    'Model per camera' on: the cameras are counted per file name (the set
    name if one is typed, else the model), in the order of '05 Cameras'
    (natural sort of the camera names). The first camera of a name gives 1,
    the next camera with the same name 2, and so on.
    Example: 1 -> A, 2 -> B, 3 -> B gives A_st1, B_st1, B_st2.
    """
    if camera is None or not getattr(scene, "ra_per_camera_models", False):
        return camera.name if camera is not None else ""
    target = camera_file_name(scene, camera, model)
    cameras = sorted((o for o in scene.objects if o.type == 'CAMERA'),
                     key=lambda o: natural_key(o.name))
    number = 0
    for cam in cameras:
        cam_model, _root, err = model_for_camera(scene, cam)
        if err or camera_file_name(scene, cam, cam_model) != target:
            continue
        number += 1
        if cam == camera:
            return str(number)
    return camera.name


def resolve_frame_output(scene, prefs, frame):
    """Collect everything needed to name the render of one frame.

    Camera and material index are read FOR THAT FRAME (markers and F-Curves
    are evaluated at the frame), without changing the current frame.
    Returns (info_dict, error_message).
    """
    camera = camera_for_frame(scene, frame)
    if camera is None:
        return None, "The scene has no active camera."

    # The model (file name block and finish material) depends on the camera.
    model, root, err = model_for_camera(scene, camera)
    if err:
        return None, f"Frame {frame}: {err}"

    out_dir = abs_dir(prefs.output_folder)
    if not out_dir:
        return None, "No output folder is set."

    mapping, err = validated_finish_map(prefs)
    if err:
        return None, err

    users = find_finish_objects(scene, prefs, root)
    if not users:
        where = f"model '{model}'" if hierarchy_objects(scene, root) else "the scene"
        return None, (f"No object in {where} uses a material whose name contains "
                      f"'{prefs.finish_material}'.")
    obj, material = users[0]

    index = finish_index_at(prefs, obj, material, frame)
    if index not in mapping:
        return None, (f"Frame {frame}: material index {index} (object '{obj.name}') "
                      f"has no entry in the finish mapping. Nothing is rendered.")
    finish = mapping[index]

    return {
        "frame": frame,
        "camera": camera.name,
        "object": obj.name,
        "index": index,
        "finish": finish,
        "dir": out_dir,
        "model": model,
        "name": build_file_name(prefs, camera_file_name(scene, camera, model), finish,
                                camera_number(scene, camera, model)),
    }, None


# =============================================================================
# 7. PROPERTY GROUPS AND ADD-ON PREFERENCES
# =============================================================================

class RA_EmptyPair(PropertyGroup):
    """One row of the empty pairs table."""
    b_name: StringProperty(
        name="Import Empty",
        description="Name of the '_B' empty in the model file",
        update=mark_prefs_dirty,
    )
    t_name: StringProperty(
        name="Scene Empty",
        description="Name of the paired '_T' empty in the scene collection",
        update=mark_prefs_dirty,
    )


class RA_FinishEntry(PropertyGroup):
    """One row of the material index -> finish suffix table."""
    index: IntProperty(
        name="Index",
        description="Material index value",
        min=0,
        update=mark_prefs_dirty,
    )
    label: StringProperty(
        name="Finish",
        description="Name of the finish (only shown, not written into the file name)",
        update=mark_prefs_dirty,
    )
    suffix: StringProperty(
        name="Suffix",
        description="Finish suffix added to the file name (empty = nothing is added)",
        update=mark_prefs_dirty,
    )


class RA_ImportedModel(PropertyGroup):
    """One model imported into the scene (stored on the Scene).

    'name' (built in) is the model file name without extension; it is what
    the per-camera dropdowns show and what is written into the file names.
    """
    root: PointerProperty(
        name="Root",
        description="Root '_B' empty of the imported model",
        type=bpy.types.Object,
    )


class RA_AddonPreferences(AddonPreferences):
    """Persistent settings. They survive opening other .blend files."""
    bl_idname = ADDON_ID

    # --- Source scene ---------------------------------------------------------
    source_mode: EnumProperty(
        name="Source",
        description="Where the source scene comes from",
        items=(
            ('OPEN', "Open Scene", "Use the scene that is currently open"),
            ('FILE', "Scene File", "Open a scene .blend file from the scene folder"),
        ),
        default='OPEN',
        update=mark_prefs_dirty,
    )
    scene_folder: StringProperty(
        name="Scene Folder",
        description="Folder containing the scene .blend files",
        subtype='DIR_PATH',
        update=make_dir_update("scene_folder"),
    )
    scene_file: EnumProperty(
        name="Scene File",
        description="Scene .blend file to open",
        items=blend_file_items("scene"),
    )

    # --- Model ----------------------------------------------------------------
    model_folder: StringProperty(
        name="Model Folder",
        description="Folder containing the 3D model .blend files",
        subtype='DIR_PATH',
        update=make_dir_update("model_folder"),
    )
    model_file: EnumProperty(
        name="Model File",
        description="Model .blend file to import",
        items=blend_file_items("model"),
    )
    match_rotation: BoolProperty(
        name="Match Rotation",
        description="Also copy the world rotation of the '_T' empty to the imported root",
        default=False,
        update=mark_prefs_dirty,
    )
    reuse_materials: BoolProperty(
        name="Reuse Scene Materials",
        description="Imported materials whose name already exists in this file are "
                    "replaced by the existing material (no '.001' duplicates). "
                    "Materials that do not exist yet are imported from the model file",
        default=True,
        update=mark_prefs_dirty,
    )

    # --- Empty pairs ----------------------------------------------------------
    empty_pairs: CollectionProperty(type=RA_EmptyPair)
    empty_pairs_index: IntProperty(name="Active Pair", default=0)

    # --- Finish mapping -------------------------------------------------------
    finish_material: StringProperty(
        name="Finish Material",
        description="Text that must appear in the finish material name "
                    "(not case-sensitive, partial match)",
        default="Steinberg_Flat",
        update=mark_prefs_dirty,
    )
    index_source: EnumProperty(
        name="Index Source",
        description="Which value is read as the finish index",
        # Note: Object.active_material_index cannot be keyframed in Blender,
        # so the animated "material index" is the material's Pass Index.
        items=(
            ('MATERIAL', "Material Pass Index",
             "Read the animated Pass Index of the finish material "
             "(Material Properties > Settings > Pass Index)"),
            ('OBJECT', "Object Pass Index",
             "Read the animated Pass Index of the object that uses the finish material "
             "(Object Properties > Relations > Pass Index)"),
        ),
        default='MATERIAL',
        update=mark_prefs_dirty,
    )
    finish_map: CollectionProperty(type=RA_FinishEntry)
    finish_map_index: IntProperty(name="Active Mapping", default=0)
    finish_map_version: IntProperty(default=0, options={'HIDDEN'})

    # --- Output naming --------------------------------------------------------
    output_folder: StringProperty(
        name="Output Folder",
        description="Folder for the rendered PNG files (created if missing)",
        subtype='DIR_PATH',
        update=make_dir_update("output_folder"),
    )
    name_prefix: StringProperty(
        name="Prefix",
        description="Text placed before the camera name (keep the underscore)",
        default="_st",
        update=mark_prefs_dirty,
    )
    name_suffix: StringProperty(
        name="Suffix",
        description="Text placed after the camera name (keep the underscore)",
        default="_q_o",
        update=mark_prefs_dirty,
    )
    overwrite: BoolProperty(
        name="Overwrite Existing Renders",
        description="Overwrite existing files. When off, _01, _02, ... is appended",
        default=False,
        update=mark_prefs_dirty,
    )
    auto_naming: BoolProperty(
        name="Automatic Names for Ctrl+F12",
        description="Ctrl+F12 and Render > Render Animation save the frames with the "
                    "automatic file names when the scene has an imported model",
        default=True,
        update=mark_prefs_dirty,
    )

    # --- Scene save -----------------------------------------------------------
    save_folder: StringProperty(
        name="Scene Save Folder",
        description="Folder for '{model}_Szene.blend'. Empty = use the output folder",
        subtype='DIR_PATH',
        update=make_dir_update("save_folder"),
    )

    # Internal: default tables are filled only once, so that a user who
    # deletes all rows does not get them back automatically.
    defaults_initialized: BoolProperty(default=False, options={'HIDDEN'})

    def draw(self, context):
        draw_preferences(self, context, self.layout)


# =============================================================================
# 8. UI LISTS
# =============================================================================

class RA_UL_empty_pairs(UIList):
    """Editable list of _B -> _T empty pairs."""
    bl_idname = "RA_UL_empty_pairs"

    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "b_name", text="")
        row.label(text="", icon='FORWARD')
        row.prop(item, "t_name", text="")


class RA_UL_finish_map(UIList):
    """Editable list of material index -> finish name and suffix."""
    bl_idname = "RA_UL_finish_map"

    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        split = row.split(factor=0.14, align=True)
        split.prop(item, "index", text="")
        split = split.split(factor=0.7, align=True)
        split.prop(item, "label", text="")
        split.prop(item, "suffix", text="")


def _section(layout, title, icon):
    box = layout.box()
    box.label(text=title, icon=icon)
    return box


# Settings of the preferences page (draw_preferences). The Reset button of the
# sidebar keeps them; they change only there.
PREFERENCES_PAGE_KEYS = (
    "finish_material", "index_source", "finish_map", "finish_map_index",
    "finish_map_version", "empty_pairs", "empty_pairs_index",
    "name_prefix", "name_suffix", "overwrite", "auto_naming",
    "scene_folder", "model_folder", "output_folder", "save_folder",
    "defaults_initialized",
)


def draw_preferences(prefs, context, layout):
    """Preferences > Add-ons > STBG_Render: the tables and names that stay the
    same in every file."""
    head = layout.row()
    if context.preferences.use_preferences_save:
        head.label(text="Changes are saved automatically (Auto-Save Preferences is on).",
                   icon='CHECKMARK')
    else:
        head.label(text="Save Preferences to keep the changes after Blender restarts.",
                   icon='INFO')
        head.operator("wm.save_userpref", text="Save Preferences", icon='FILE_TICK')

    box = _section(layout, "Finish Mapping  ·  material index › finish › file name suffix",
                   'MATERIAL')
    box.prop(prefs, "finish_material", text="Finish material")
    row = box.row()
    row.prop(prefs, "index_source", expand=True)
    head = box.row()
    split = head.split(factor=0.14)
    split.label(text="Index")
    split = split.split(factor=0.7)
    split.label(text="Finish")
    split.label(text="Suffix")
    head.label(text="", icon='BLANK1')
    row = box.row()
    # Every row visible: the table grows with each finish that is added.
    row.template_list(RA_UL_finish_map.bl_idname, "prefs", prefs, "finish_map",
                      prefs, "finish_map_index", rows=max(10, len(prefs.finish_map)))
    col = list_buttons(row, RA_OT_list_action.bl_idname,
                       (('ADD', 'ADD'), ('REMOVE', 'REMOVE'), None,
                        ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN'), None),
                       list_name='FINISH')
    op = col.operator(RA_OT_load_defaults.bl_idname, text="", icon='LOOP_BACK')
    op.list_name = 'FINISH'
    row = box.row()
    row.scale_y = 1.3
    op = row.operator(RA_OT_list_action.bl_idname, text="Add Finish", icon='ADD')
    op.list_name, op.action = 'FINISH', 'ADD'
    _mapping, err = validated_finish_map(prefs)
    if err:
        ui_note(box, err, icon='ERROR')
    else:
        seen, twice = set(), []
        for entry in prefs.finish_map:
            suffix = entry.suffix.strip()
            if suffix and suffix in seen and suffix not in twice:
                twice.append(suffix)
            seen.add(suffix)
        if twice:
            ui_note(box, "Same suffix on several rows: " + ", ".join(twice), icon='ERROR')
        ui_note(box, "Add Finish adds the next index. Type the name and suffix; the "
                     "suffix goes into the file name (empty: nothing is added).")

    box = _section(layout, "Empty Pairs  ·  model empty _B › scene empty _T",
                   'EMPTY_ARROWS')
    row = box.row()
    row.template_list(RA_UL_empty_pairs.bl_idname, "prefs", prefs, "empty_pairs",
                      prefs, "empty_pairs_index", rows=5)
    col = list_buttons(row, RA_OT_list_action.bl_idname,
                       (('ADD', 'ADD'), ('REMOVE', 'REMOVE'), None), list_name='PAIRS')
    op = col.operator(RA_OT_load_defaults.bl_idname, text="", icon='LOOP_BACK')
    op.list_name = 'PAIRS'
    _pairs, err = validated_pairs(prefs)
    if err:
        ui_note(box, err, icon='ERROR')

    box = _section(layout, "File Names", 'SORTALPHA')
    row = box.row()
    row.prop(prefs, "name_prefix")
    row.prop(prefs, "name_suffix")
    row = box.row()
    row.prop(prefs, "overwrite")
    row.prop(prefs, "auto_naming")

    box = _section(layout, "Folders", 'FILE_FOLDER')
    col = box.column()
    col.prop(prefs, "scene_folder", text="Scenes")
    col.prop(prefs, "model_folder", text="Models")
    col.prop(prefs, "output_folder", text="Renders")
    col.prop(prefs, "save_folder", text="Saved scenes")


# =============================================================================
# 9. OPERATORS - TABLE EDITING
# =============================================================================

LIST_ITEMS = (
    ('PAIRS', "Empty Pairs", "Empty pairs table"),
    ('FINISH', "Finish Mapping", "Finish mapping table"),
)


class RA_OT_list_action(Operator):
    """Add, remove or move rows of a table"""
    bl_idname = "render_automation.list_action"
    bl_label = "Edit Table"
    bl_options = {'INTERNAL'}

    list_name: EnumProperty(items=LIST_ITEMS)
    action: EnumProperty(items=(
        ('ADD', "Add", "Add a row"),
        ('REMOVE', "Remove", "Remove the selected row"),
        ('UP', "Move Up", "Move the selected row up"),
        ('DOWN', "Move Down", "Move the selected row down"),
    ))

    @classmethod
    def description(cls, context, properties):
        return {
            'ADD': "Add a row",
            'REMOVE': "Remove the selected row",
            'UP': "Move the selected row up",
            'DOWN': "Move the selected row down",
        }.get(properties.action, "Edit the table")

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            return fail(self, context, "Add-on preferences are not available.")
        coll_attr = "empty_pairs" if self.list_name == 'PAIRS' else "finish_map"
        if self.action == 'ADD':
            coll = getattr(prefs, coll_attr)
            item = coll.add()
            if self.list_name == 'PAIRS':
                item.b_name, item.t_name = "NEW_B", "NEW_T"
            else:
                item.index = max((e.index for e in coll if e != item), default=-1) + 1
                item.label = "New Finish"
                item.suffix = "_"
            setattr(prefs, coll_attr + "_index", len(coll) - 1)
        else:
            edit_list(prefs, coll_attr, coll_attr + "_index", self.action)
        mark_prefs_dirty(None, context)
        return {'FINISHED'}


class RA_OT_load_defaults(Operator):
    """Replace the table with the built-in default values"""
    bl_idname = "render_automation.load_defaults"
    bl_label = "Load Defaults"
    bl_options = {'INTERNAL'}

    list_name: EnumProperty(items=LIST_ITEMS)

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            return fail(self, context, "Add-on preferences are not available.")
        if self.list_name == 'PAIRS':
            fill_default_pairs(prefs)
        else:
            fill_default_finish_map(prefs)
        mark_prefs_dirty(None, context)
        self.report({'INFO'}, "Default values loaded.")
        return {'FINISHED'}


class RA_OT_open_preferences(Operator):
    """Open Preferences > Add-ons > STBG_Render: finish table, empty pairs, file names and folders"""
    bl_idname = "render_automation.open_preferences"
    bl_label = "Edit in Preferences"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        try:
            bpy.ops.preferences.addon_show(module=ADDON_ID)
        except Exception:  # noqa: BLE001 - older Blender
            bpy.ops.screen.userpref_show(section='ADDONS')
            context.window_manager.addon_search = "STBG_Render"
        return {'FINISHED'}


def draw_prefs_link(layout, text):
    row = layout.row(align=True)
    row.label(text=text)
    row.operator(RA_OT_open_preferences.bl_idname, text="", icon='PREFERENCES')


# =============================================================================
# 10. OPERATOR - OPEN SCENE FILE
# =============================================================================

class RA_OT_open_scene_file(Operator):
    """Open the selected scene .blend file (asks for confirmation if the current file has unsaved changes)"""
    bl_idname = "render_automation.open_scene_file"
    bl_label = "Open Scene File"

    # Set by invoke() when the user had to confirm discarding unsaved changes.
    confirmed: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        prefs = get_prefs(context)
        path, err = selected_scene_path(prefs)
        if err:
            return fail(self, context, err)
        if bpy.data.is_dirty:
            self.confirmed = True
            return context.window_manager.invoke_props_dialog(self, width=420)
        return self.execute(context)

    def draw(self, context):
        layout = self.layout
        layout.label(text="The current file has unsaved changes.", icon='ERROR')
        layout.label(text="They will be lost if you open the scene file.")
        layout.label(text="Click OK to discard them and continue.")

    def execute(self, context):
        prefs = get_prefs(context)
        path, err = selected_scene_path(prefs)
        if err:
            return fail(self, context, err)
        if bpy.data.is_dirty and not self.confirmed:
            return fail(self, context, "The current file has unsaved changes. "
                                       "Save it or use the panel button to confirm.")
        try:
            bpy.ops.wm.open_mainfile(filepath=path)
        except RuntimeError as exc:
            return fail(self, context, f"Could not open the scene file: {exc}")
        # Nothing may touch the old context after a file was loaded.
        return {'FINISHED'}


# =============================================================================
# 11. OPERATOR - IMPORT MODEL
# =============================================================================

def snapshot_ids():
    """Remember the pointers of all existing data-blocks (per type)."""
    snap = {}
    for attr in CLEANUP_ID_TYPES:
        data = getattr(bpy.data, attr, None)
        if data is not None:
            snap[attr] = {id_block.as_pointer() for id_block in data}
    return snap


def remove_new_unused_ids(before):
    """Remove data-blocks added since 'before' that are not used anymore.

    Existing data of the scene is never touched. Several passes are needed
    because removing a mesh can leave its materials unused, and so on.
    """
    for _ in range(6):
        garbage = []
        for attr, old in before.items():
            for id_block in getattr(bpy.data, attr):
                if (id_block.as_pointer() not in old and id_block.users == 0
                        and not id_block.use_fake_user and id_block.library is None):
                    garbage.append(id_block)
        if not garbage:
            break
        bpy.data.batch_remove(garbage)


def reuse_existing_materials(before):
    """Replace newly appended materials by existing ones of the same name.

    Appending 'Chrome' into a file that already has 'Chrome' creates
    'Chrome.001'. Every user of such a duplicate is remapped to the existing
    material and the duplicate is removed (its node groups and images are
    cleaned up by remove_new_unused_ids afterwards). Materials with no
    existing counterpart are kept as imported. Returns (reused, imported)
    lists of material names.
    """
    old = before.get("materials", set())
    existing = {}
    for mat in bpy.data.materials:
        if mat.as_pointer() in old:
            key = base_name(mat.name)
            # Prefer the material without a suffix ('Chrome' over 'Chrome.002').
            if key not in existing or mat.name == key:
                existing[key] = mat
    reused, imported, remove = [], [], []
    for mat in list(bpy.data.materials):
        if mat.as_pointer() in old or mat.library is not None:
            continue
        target = existing.get(base_name(mat.name))
        if target is None:
            imported.append(mat.name)
            continue
        reused.append(target.name)
        mat.user_remap(target)
        remove.append(mat)
    if remove:
        bpy.data.batch_remove(remove)
    return sorted(set(reused)), sorted(imported)


def find_scene_empty(scene, t_name):
    """Find the '_T' empty anywhere in the scene. Returns (obj, error).

    The '_T' empty only marks the target position. It does not have to be in
    the selected collection (or in any particular collection).
    """
    empties = [o for o in scene.objects if o.type == 'EMPTY']
    exact = [o for o in empties if o.name == t_name]
    if len(exact) == 1:
        return exact[0], None
    similar = [o for o in empties if base_name(o.name) == t_name]
    if len(similar) == 1:
        return similar[0], None
    if not similar:
        return None, f"The scene empty '{t_name}' was not found in the scene."
    names = ", ".join(o.name for o in similar)
    return None, f"Several empties in the scene match '{t_name}': {names}."


# Functions(context, model_name, root) -> note or None, run after a model was
# imported (STBG_Render's Camera Fit adds one).
AFTER_IMPORT_HOOKS = []
# Functions(camera_object, context), run when a camera's model is chosen.
CAMERA_MODEL_HOOKS = []


def _on_render_model(cam_obj, context):
    for hook in CAMERA_MODEL_HOOKS:
        try:
            hook(cam_obj, context)
        except Exception as exc:  # noqa: BLE001 - an update callback must not raise
            set_status(context, f"{getattr(hook, '__name__', 'hook')}: {exc}", True)


class RA_OT_import_model(Operator):
    """Import the '_B' hierarchy of the selected model and place it at its paired '_T' empty (no parenting, no render)"""
    bl_idname = "render_automation.import_model"
    bl_label = "Import Model"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        prefs = get_prefs(context)
        scene = context.scene
        if prefs is None:
            return fail(self, context, "Add-on preferences are not available.")

        # --- Source scene check -----------------------------------------------
        if prefs.source_mode == 'FILE':
            scene_path, err = selected_scene_path(prefs)
            if err:
                return fail(self, context, err)
            if not same_path(scene_path, bpy.data.filepath):
                return fail(self, context, "The selected scene file is not open. "
                                           "Click 'Open Scene File' first.")

        collection = get_selected_collection(scene)
        if collection is None:
            return fail(self, context, "No valid collection is selected for this scene.")

        model_path, err = selected_model_path(prefs)
        if err:
            return fail(self, context, err)
        model_name = os.path.splitext(os.path.basename(model_path))[0]

        pairs, err = validated_pairs(prefs)
        if err:
            return fail(self, context, err)

        # --- Pass 1: read object names only (nothing is appended yet) --------
        try:
            with bpy.data.libraries.load(model_path, link=False) as (data_from, _data_to):
                source_names = list(data_from.objects)
        except OSError as exc:
            return fail(self, context, f"Could not read the model file: {exc}")

        b_hits = [n for n in source_names if base_name(n) in pairs]
        if not b_hits:
            return fail(self, context, f"The model '{model_name}' contains no '_B' empty "
                                       f"from the empty pairs table.")
        if len(b_hits) > 1:
            return fail(self, context, f"The model '{model_name}' contains more than one "
                                       f"'_B' empty: {', '.join(b_hits)}. Exactly one is required.")
        b_source_name = b_hits[0]
        t_name = pairs[base_name(b_source_name)]

        # --- Find the paired '_T' empty before touching any data -------------
        t_obj, err = find_scene_empty(scene, t_name)
        if err:
            return fail(self, context, err)

        # --- Pass 2: append all objects as local copies ------------------------
        # Objects are appended by themselves, independent of the collections
        # they belong to in the model file (if any). Only the "_B" hierarchy is
        # kept and it is linked into the collection selected in this scene.
        before = snapshot_ids()
        try:
            with bpy.data.libraries.load(model_path, link=False) as (data_from, data_to):
                data_to.objects = list(data_from.objects)
        except OSError as exc:
            return fail(self, context, f"Could not append from the model file: {exc}")

        # data_to.objects keeps the order of the source names (None = failed).
        appended = list(zip(source_names, data_to.objects))
        all_new = [obj for _name, obj in appended if obj is not None]
        root = next((obj for name, obj in appended if name == b_source_name), None)

        if root is None or root.type != 'EMPTY':
            bpy.data.batch_remove(all_new)
            remove_new_unused_ids(before)
            return fail(self, context, f"'{b_source_name}' in the model is not an empty.")

        # Keep the root and ALL its descendants (recursive).
        keep = [root] + list(root.children_recursive)
        keep_set = set(keep)

        # The root becomes a top-level object (its source parent is not kept).
        world = root.matrix_world.copy()
        root.parent = None
        root.matrix_world = world

        # --- Link into the selected collection -------------------------------
        # Must happen BEFORE the cleanup below, otherwise the kept objects
        # still have zero users and would be removed as unused.
        for obj in keep:
            if collection.objects.get(obj.name) is None:
                collection.objects.link(obj)

        # Remove every appended object that is not part of the hierarchy,
        # then remove the data that only those objects used.
        discard = [obj for obj in all_new if obj not in keep_set]
        if discard:
            bpy.data.batch_remove(discard)
        remove_new_unused_ids(before)

        # Use the scene's materials instead of '.001' copies of them.
        reused, new_materials = [], []
        if prefs.reuse_materials:
            reused, new_materials = reuse_existing_materials(before)
            remove_new_unused_ids(before)
        context.view_layer.update()

        # --- Place the root at the '_T' empty (NO parenting) -----------------
        t_loc, t_rot, _t_scale = t_obj.matrix_world.decompose()
        _r_loc, r_rot, r_scale = root.matrix_world.decompose()
        rotation = t_rot if prefs.match_rotation else r_rot
        root.matrix_world = Matrix.LocRotScale(t_loc, rotation, r_scale)
        context.view_layer.update()

        # --- Remember the import on the scene (saved with the .blend) --------
        scene.ra_model_name = model_name
        scene.ra_imported_root = root

        # Register the model in the scene's list of imported models (used by
        # the per-camera model dropdowns). Tag the root so the list can be
        # rebuilt later with 'Refresh'.
        root["ra_model"] = model_name
        entry = scene.ra_imported_models.get(model_name)
        if entry is None:
            entry = scene.ra_imported_models.add()
            entry.name = model_name
        entry.root = root
        scene.ra_source_scene_path = bpy.data.filepath

        # Select the imported empty and its whole hierarchy; the empty is active.
        for obj in list(context.view_layer.objects.selected):
            obj.select_set(False)
        for obj in keep:
            try:
                obj.select_set(True)
            except RuntimeError:
                pass  # Object may be hidden or excluded from the view layer.
        try:
            context.view_layer.objects.active = root
        except RuntimeError:
            pass

        message = (f"Imported '{model_name}': {len(keep)} object(s) from '{root.name}' "
                   f"placed at '{t_obj.name}', linked into collection '{collection.name}'.")
        if prefs.reuse_materials:
            message += (f" Materials: {len(reused)} reused from the scene, "
                        f"{len(new_materials)} imported.")
        # Other tools (Camera Fit) react to the new model.
        for hook in AFTER_IMPORT_HOOKS:
            try:
                note = hook(context, model_name, root)
            except Exception as exc:  # noqa: BLE001 - the import itself succeeded
                note = f"{getattr(hook, '__name__', 'hook')}: {exc}"
            if note:
                message += " " + note
        self.report({'INFO'}, message)
        set_status(context, message)
        return {'FINISHED'}


class RA_OT_refresh_models(Operator):
    """Rebuild the list of imported models from the scene (removes entries whose objects were deleted)"""
    bl_idname = "render_automation.refresh_models"
    bl_label = "Refresh Imported Models"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = context.scene
        models = scene.ra_imported_models
        # Drop entries whose root is no longer in the scene.
        for i in reversed(range(len(models))):
            if hierarchy_objects(scene, models[i].root) is None:
                models.remove(i)
        # Add roots tagged at import time.
        for obj in scene.objects:
            name = obj.get("ra_model")
            if isinstance(name, str) and name and models.get(name) is None:
                entry = models.add()
                entry.name = name
                entry.root = obj
        # Scenes saved with older versions of the add-on.
        legacy_root = scene.ra_imported_root
        legacy_name = scene.ra_model_name.strip()
        if (legacy_name and models.get(legacy_name) is None
                and hierarchy_objects(scene, legacy_root) is not None):
            entry = models.add()
            entry.name = legacy_name
            entry.root = legacy_root
        message = f"{len(models)} imported model(s) in this scene."
        self.report({'INFO'}, message)
        set_status(context, message)
        return {'FINISHED'}


class RA_OT_remove_model_entry(Operator):
    """Remove this model from the list (the objects stay in the scene)"""
    bl_idname = "render_automation.remove_model_entry"
    bl_label = "Remove From List"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    model_name: StringProperty()

    def execute(self, context):
        models = context.scene.ra_imported_models
        index = models.find(self.model_name)
        if index < 0:
            return fail(self, context, f"Model '{self.model_name}' is not in the list.")
        models.remove(index)
        return {'FINISHED'}


# =============================================================================
# 12. OPERATOR - SAVE SCENE AS
# =============================================================================

SET_PREFIX = "Set_"

# Functions(context) -> note or None, run by Save Scene As before the file is
# written (STBG_Render's Global Parameters add one).
BEFORE_SAVE_HOOKS = []


def scene_file_name(scene):
    """'{model}_Szene.blend', or 'Set_{model}_Szene.blend' when more than one
    model is imported, so scenes with several products are recognizable."""
    model = scene.ra_model_name.strip()
    if len(scene.ra_imported_models) > 1 and not model.startswith(SET_PREFIX):
        model = SET_PREFIX + model
    return f"{model}_Szene.blend"


def scene_save_target(context, prefs):
    """Return (path, error) for '[Set_]{model}_Szene.blend'."""
    scene = context.scene
    model = scene.ra_model_name.strip()
    if not model:
        return None, "No model name. Import a model first or enter the model name."
    folder = abs_dir(prefs.save_folder) or abs_dir(prefs.output_folder)
    if not folder:
        return None, "No scene save folder and no output folder is set."
    path = os.path.join(folder, scene_file_name(scene))

    # Never overwrite the original scene file.
    originals = [scene.ra_source_scene_path]
    if prefs.source_mode == 'FILE':
        scene_path, _err = selected_scene_path(prefs)
        originals.append(scene_path)
    if any(same_path(path, original) for original in originals if original):
        return None, "The target path is the original scene file. Choose another folder."
    return path, None


class RA_OT_save_scene(Operator):
    """Save the current file as a new '{model}_Szene.blend' (the original scene file is not overwritten)"""
    bl_idname = "render_automation.save_scene"
    bl_label = "Save Scene As"

    # Set by invoke() after the user confirmed overwriting an existing file.
    confirmed_overwrite: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        path, err = scene_save_target(context, get_prefs(context))
        if err:
            return fail(self, context, err)
        if os.path.exists(path):
            self.confirmed_overwrite = True
            return context.window_manager.invoke_props_dialog(self, width=460)
        return self.execute(context)

    def draw(self, context):
        path, _err = scene_save_target(context, get_prefs(context))
        layout = self.layout
        layout.label(text="This file already exists:", icon='ERROR')
        draw_wrapped(layout, path or "", width=60)
        layout.label(text="Click OK to overwrite it.")

    def execute(self, context):
        path, err = scene_save_target(context, get_prefs(context))
        if err:
            return fail(self, context, err)
        if os.path.exists(path) and not self.confirmed_overwrite:
            return fail(self, context, f"The file already exists: {path}. "
                                       f"Use the panel button to confirm overwriting.")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except OSError as exc:
            return fail(self, context, f"Could not create the save folder: {exc}")
        notes = []
        for hook in BEFORE_SAVE_HOOKS:
            try:
                note = hook(context)
            except Exception as exc:  # noqa: BLE001 - never block the save
                note = f"Global parameters not applied: {exc}"
            if note:
                notes.append(note)
        try:
            # Save as a NEW file. The open file becomes the new one, so later
            # Ctrl+S cannot overwrite the original scene. No render is started.
            bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False)
        except RuntimeError as exc:
            return fail(self, context, f"Could not save the scene: {exc}")
        message = " ".join([f"Scene saved: {path}"] + notes)
        self.report({'INFO'}, message)
        set_status(context, message)
        return {'FINISHED'}


# =============================================================================
# 13. RENDERING (NORMAL RENDER WINDOW, NON-BLOCKING, MANUAL ONLY)
# =============================================================================
#
# Renders use Blender's own render job and render window, so the interface
# stays responsive and Esc cancels as usual. How the file names are applied:
#   1. Before the render starts, the output name of every frame is computed
#      (camera from markers, finish index from the F-Curve at that frame).
#   2. Blender writes each frame as PNG to a temporary name in the output
#      folder.
#   3. The render_write handler renames that file to its final name right
#      after Blender saved it.
#   4. When the job ends, a timer restores the original output settings.
# Ctrl+F12 is mapped to the same logic through an add-on keymap. Render >
# Render Animation from the menu is covered by a render_init fallback.

# State of the running automatic-name render job (module level, because
# render handlers can run in the render thread).
_JOB = {"active": False}

# Post-processing of every written frame (STBG_Render's Export tab):
#   "snapshot": f(prefs) -> plain config or None, taken in the main thread
#               when the job starts (handlers must not read Blender data);
#   "process":  f(config, path, overwrite) -> (final_path, extra_paths, errors),
#               called by render_write right after the frame got its name;
#   "finish":   f(config, written_paths, overwrite) -> status text or None,
#               called once when the whole render has ended (main thread);
#   "override": a config to use instead of the snapshot (batch worker).
AFTER_WRITE = {"snapshot": None, "process": None, "finish": None, "override": None}


def range_frames(scene):
    """Frames of the scene's predefined frame range."""
    return list(range(scene.frame_start, scene.frame_end + 1, max(1, scene.frame_step)))


def render_job_running():
    """True if any render is running (ours or a normal Blender render)."""
    if _JOB.get("active"):
        return True
    try:
        return bpy.app.is_job_running('RENDER')
    except Exception:
        return False


def build_job_plan(scene, prefs, frames):
    """Compute the output info of all frames. Returns (plan, error)."""
    plan = {}
    for frame in frames:
        info, err = resolve_frame_output(scene, prefs, frame)
        if err:
            return None, err
        plan[frame] = info
    return plan, None


def start_job(scene, prefs, plan):
    """Point the render output to a temporary PNG name. Returns error or None."""
    out_dir = abs_dir(prefs.output_folder)
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        return f"Could not create the output folder: {exc}"

    settings = scene.render.image_settings
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    _JOB.clear()
    _JOB.update(
        active=True, done=False, cancelled=False, finalized=False,
        started=datetime.now(), scene=scene.name, plan=plan,
        tmp_base=os.path.join(out_dir, f"_ra_tmp_{stamp}_"),
        overwrite=prefs.overwrite, written=[], errors=[],
        orig_filepath=scene.render.filepath,
        orig_use_ext=scene.render.use_file_extension,
        orig_media=getattr(settings, "media_type", None),
        orig_format=settings.file_format,
        exported=[],
    )
    post = AFTER_WRITE.get("override")
    if post is None and AFTER_WRITE.get("snapshot"):
        try:
            post = AFTER_WRITE["snapshot"](prefs)
        except Exception as exc:  # noqa: BLE001 - never block the render
            print("Render Automation: export settings:", exc)
            post = None
    _JOB["post"] = post
    try:
        if hasattr(settings, "media_type"):  # Blender 5.x
            settings.media_type = 'IMAGE'
        settings.file_format = 'PNG'
    except (TypeError, AttributeError) as exc:
        _JOB["active"] = False
        return f"Could not set the PNG output format: {exc}"
    scene.render.use_file_extension = True
    scene.render.filepath = _JOB["tmp_base"]
    return None


def finalize_job(context=None):
    """Restore the output settings and report the result (main thread)."""
    if not _JOB.get("active") or _JOB.get("finalized"):
        return
    _JOB["finalized"] = True
    _JOB["active"] = False

    scene = bpy.data.scenes.get(_JOB.get("scene", ""))
    if scene is not None:
        render = scene.render
        settings = render.image_settings
        try:
            if _JOB.get("orig_media") is not None:
                settings.media_type = _JOB["orig_media"]
            settings.file_format = _JOB["orig_format"]
        except (TypeError, AttributeError):
            pass
        render.use_file_extension = _JOB["orig_use_ext"]
        render.filepath = _JOB["orig_filepath"]

    written, errors = _JOB.get("written", []), _JOB.get("errors", [])
    if _JOB.get("cancelled"):
        message = f"Render cancelled. {len(written)} file(s) saved."
    else:
        message = f"Render finished. {len(written)} file(s) saved."
    if written:
        message += f" Last: {os.path.basename(written[-1])}"
    if errors:
        message += " Problems: " + " | ".join(errors)
    set_status(context or bpy.context, message, is_error=bool(errors))
    print("Render Automation:", message)

    # Export crops for all frames, now that every file is written.
    post, finish = _JOB.get("post"), AFTER_WRITE.get("finish")
    if post and finish and written:
        try:
            note = finish(post, list(written), _JOB.get("overwrite", True))
        except Exception as exc:  # noqa: BLE001 - keep the renders
            note = f"Export failed: {exc}"
            errors.append(note)
        if note:
            _JOB["export_note"] = note
            set_status(context or bpy.context, message + " " + note,
                       is_error=bool(errors) or "Problems" in note)
            print("Render Automation:", note)


def _job_watcher():
    """Persistent timer: finalize finished jobs and keep the panel updated."""
    try:
        context = bpy.context
        pending = _JOB.pop("pending_status", None)
        if pending:
            set_status(context, *pending)
        if _JOB.get("active"):
            # Safety net: the job ended without a complete/cancel callback.
            age = (datetime.now() - _JOB["started"]).total_seconds()
            if not _JOB.get("done") and age > 3.0:
                try:
                    if not bpy.app.is_job_running('RENDER'):
                        _JOB["done"] = True
                except Exception:
                    pass
            if _JOB.get("done"):
                finalize_job(context)
            redraw()
    except Exception as exc:  # A timer must never raise.
        print("Render Automation: watcher error:", exc)
    return 0.5


@persistent
def _on_render_init(scene, *_args):
    """Fallback for renders not started by the add-on (e.g. menu Render >
    Render Animation): apply automatic names if this scene has a model."""
    if _JOB.get("active"):
        return  # Started by the add-on; already prepared.
    prefs = get_prefs()
    if prefs is None or not prefs.auto_naming:
        return
    if not getattr(prefs, "use_stbg_settings", True):
        return  # Switch at the top of the sidebar off: Blender's own behaviour.
    if not scene_has_models(scene):
        return  # Not an add-on scene: normal Blender behavior.
    frames = sorted(set(range_frames(scene)) | {scene.frame_current})
    plan, err = build_job_plan(scene, prefs, frames)
    if err is None:
        err = start_job(scene, prefs, plan)
    if err:
        _JOB["pending_status"] = (f"Automatic file names NOT applied to this render: {err}", True)


@persistent
def _on_render_write(scene, *_args):
    """Rename the frame Blender has just written to its final name."""
    if not _JOB.get("active") or scene.name != _JOB.get("scene"):
        return
    frame = scene.frame_current
    base = _JOB["tmp_base"]
    candidates = (scene.render.frame_path(frame=frame), base + ".png",
                  f"{base}{frame:04d}.png")
    src = next((p for p in candidates if os.path.isfile(p)), None)
    if src is None:
        _JOB["errors"].append(f"Frame {frame}: the rendered file was not found.")
        return
    info = _JOB["plan"].get(frame)
    if info is None:
        _JOB["errors"].append(f"Frame {frame} was not planned; kept as {os.path.basename(src)}.")
        return
    dst = unique_path(os.path.join(info["dir"], info["name"]), _JOB["overwrite"])
    try:
        os.replace(src, dst)
    except OSError as exc:
        _JOB["errors"].append(f"Frame {frame}: could not rename to {info['name']}: {exc}")
        return
    post, process = _JOB.get("post"), AFTER_WRITE.get("process")
    if post and process:
        try:
            dst, extra, problems = process(post, dst, _JOB["overwrite"])
            _JOB["exported"].extend(extra)
            _JOB["errors"].extend(f"Frame {frame}: {p}" for p in problems)
        except Exception as exc:  # noqa: BLE001 - keep the rendered file
            _JOB["errors"].append(f"Frame {frame}: export failed: {exc}")
    _JOB["written"].append(dst)


@persistent
def _on_render_complete(scene, *_args):
    if _JOB.get("active") and scene.name == _JOB.get("scene"):
        _JOB["done"] = True


@persistent
def _on_render_cancel(scene, *_args):
    if _JOB.get("active") and scene.name == _JOB.get("scene"):
        _JOB["cancelled"] = True
        _JOB["done"] = True


RENDER_HANDLERS = (
    ("render_init", _on_render_init),
    ("render_write", _on_render_write),
    ("render_complete", _on_render_complete),
    ("render_cancel", _on_render_cancel),
)


class RA_OT_render(Operator):
    """Render with the active camera in the normal render window and save PNG files with automatic names"""
    bl_idname = "render_automation.render"
    bl_label = "Render"

    mode: EnumProperty(
        name="Mode",
        items=(
            ('CURRENT', "Current Frame", "Render the current frame"),
            ('RANGE', "Frame Range", "Render the scene frame range"),
        ),
        default='CURRENT',
    )
    # Set by the Ctrl+F12 keymap item: if the scene is not prepared by the
    # add-on, the key press is passed on to Blender's normal Ctrl+F12.
    from_shortcut: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        if properties.mode == 'RANGE':
            return ("Render the scene frame range with the active camera in the render "
                    "window (Esc cancels). Each frame gets its automatic file name")
        return "Render the current frame with the active camera in the render window"

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not render_job_running()

    def invoke(self, context, event):
        prefs = get_prefs(context)
        if self.from_shortcut and (prefs is None or not prefs.auto_naming
                                   or not scene_has_models(context.scene)):
            return {'PASS_THROUGH'}  # Normal Blender Ctrl+F12.
        return self._start(context, use_window=True)

    def execute(self, context):
        # Called from scripts: blocking render without the render window.
        return self._start(context, use_window=False)

    def _start(self, context, use_window):
        prefs = get_prefs(context)
        scene = context.scene
        if prefs is None:
            return fail(self, context, "Add-on preferences are not available.")

        animation = self.mode == 'RANGE'
        frames = range_frames(scene) if animation else [scene.frame_current]
        if not frames:
            return fail(self, context, "The scene frame range is empty.")

        # Validate ALL frames first: an unmapped index means nothing is rendered.
        plan, err = build_job_plan(scene, prefs, frames)
        if err:
            return fail(self, context, err)
        names = [info["name"] for info in plan.values()]
        if prefs.overwrite and len(set(names)) < len(names):
            self.report({'WARNING'}, "Several frames produce the same file name and "
                                     "will overwrite each other.")

        err = start_job(scene, prefs, plan)
        if err:
            return fail(self, context, err)

        try:
            if use_window:
                result = bpy.ops.render.render('INVOKE_DEFAULT', animation=animation,
                                               write_still=not animation)
            else:
                result = bpy.ops.render.render(animation=animation,
                                               write_still=not animation)
        except RuntimeError as exc:
            _JOB["done"] = True
            finalize_job(context)
            return fail(self, context, f"Blender could not start the render: {exc}")

        if 'CANCELLED' in result:
            _JOB["done"] = True
            finalize_job(context)
            return fail(self, context, "Blender did not start the render.")

        if not use_window:
            _JOB["done"] = True
            finalize_job(context)
            return {'FINISHED'}

        what = (f"frames {frames[0]}-{frames[-1]}" if animation
                else f"frame {frames[0]}")
        set_status(context, f"Rendering {what} in the render window. "
                            f"Press Esc there to cancel.")
        return {'FINISHED'}


# =============================================================================
# 14. PANELS (3D VIEWPORT SIDEBAR, TAB Render)
# =============================================================================

def status_summary(context):
    """One line for the header: 'Ready · 2 models · frames 1-3'."""
    scene = context.scene
    count = len(scene.ra_imported_models)
    models = "no model yet" if count == 0 else (
        "1 model" if count == 1 else f"{count} models")
    state = "Rendering" if render_job_running() else "Ready"
    return f"{state}  ·  {models}  ·  frames {scene.frame_start}–{scene.frame_end}"


class RA_PT_main(SidebarPanel, Panel):
    bl_idname = "RA_PT_main"
    bl_label = "Render Automation"

    def draw_header_preset(self, context):
        self.layout.label(text="v" + addon_version())

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            layout.label(text="Add-on preferences are not available.", icon='ERROR')
            return
        layout.label(text=status_summary(context),
                     icon='RENDER_ANIMATION' if render_job_running() else 'DOT')
        wm = context.window_manager
        if wm.ra_status:
            box = layout.box()
            draw_wrapped(box, wm.ra_status,
                         icon='ERROR' if wm.ra_status_is_error else 'INFO')


class RA_PT_source(SidebarPanel, Panel):
    bl_idname = "RA_PT_source"
    bl_label = "01   Source Scene"
    bl_parent_id = "RA_PT_main"

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            return

        row = layout.row()
        row.scale_y = 1.2
        row.prop(prefs, "source_mode", expand=True)

        if prefs.source_mode != 'FILE':
            ui_note(layout, "Working in the scene that is open now.")
            return

        ui_field(layout, prefs, "scene_folder", "Scenes folder")
        ui_field(layout, prefs, "scene_file", "Scene file")
        path, err = selected_scene_path(prefs)
        ui_action(layout, RA_OT_open_scene_file.bl_idname, "Open Scene",
                  enabled=err is None)
        if err:
            ui_note(layout, err, icon='ERROR')
        elif same_path(path, bpy.data.filepath):
            ui_note(layout, "This scene file is open.", icon='CHECKMARK')
        else:
            ui_note(layout, "Unsaved changes are confirmed before another "
                            "file opens.")


class RA_PT_model(SidebarPanel, Panel):
    bl_idname = "RA_PT_model"
    bl_label = "02   Model Import"
    bl_parent_id = "RA_PT_main"

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            return
        scene = context.scene

        ui_field(layout, scene, "ra_collection", "Collection")
        ui_field(layout, prefs, "model_folder", "Models folder")
        ui_field(layout, prefs, "model_file", "Model")
        layout.prop(prefs, "match_rotation")
        layout.prop(prefs, "reuse_materials")
        if prefs.reuse_materials:
            ui_note(layout, "Materials already in the scene are used instead of "
                            "imported copies.")

        _pairs, pairs_err = validated_pairs(prefs)
        draw_prefs_link(layout, f"Empty pairs  _B › _T:  {len(prefs.empty_pairs)}")
        if pairs_err:
            ui_note(layout, pairs_err, icon='ERROR')

        _path, err = selected_model_path(prefs)
        ui_action(layout, RA_OT_import_model.bl_idname, "Import Model",
                  enabled=err is None)
        if err:
            ui_note(layout, err, icon='ERROR')

        # Models imported into this scene (the choices of the camera dropdowns).
        layout.separator()
        header = layout.row()
        header.label(text="Imported models")
        header.operator(RA_OT_refresh_models.bl_idname, text="", icon='FILE_REFRESH',
                        emboss=False)
        if not scene.ra_imported_models:
            ui_note(layout, "None yet.")
            return
        col = layout.column(align=True)
        for entry in scene.ra_imported_models:
            row = col.box().row(align=True)
            valid = hierarchy_objects(scene, entry.root) is not None
            split = row.split(factor=0.6)
            split.label(text=entry.name, icon='NONE' if valid else 'ERROR')
            split.label(text=entry.root.name if entry.root else "missing")
            op = row.operator(RA_OT_remove_model_entry.bl_idname, text="", icon='X',
                              emboss=False)
            op.model_name = entry.name


class RA_PT_finish(SidebarPanel, Panel):
    bl_idname = "RA_PT_finish"
    bl_label = "03   Finish Mapping"
    bl_parent_id = "RA_PT_main"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            return
        scene = context.scene

        source = "Material" if prefs.index_source == 'MATERIAL' else "Object"
        draw_prefs_link(layout, f"{len(prefs.finish_map)} finishes  ·  "
                                f"'{prefs.finish_material}'  ·  {source} Pass Index")

        # Live check for the frame shown in the timeline (model of the camera
        # that renders this frame).
        box = layout.box()
        mapping, err = validated_finish_map(prefs)
        if err:
            draw_wrapped(box, err, icon='ERROR')
        camera = camera_for_frame(scene, scene.frame_current)
        model, root, model_err = model_for_camera(scene, camera)
        if model_err and scene_has_models(scene):
            draw_wrapped(box, model_err[0].upper() + model_err[1:], icon='ERROR')
            return
        users = find_finish_objects(scene, prefs, root)
        if not users:
            if not scene_has_models(scene):
                # Normal before the import: the finish material comes with the model.
                draw_wrapped(box, f"The '{prefs.finish_material}' material is "
                                  f"detected after the import.")
            else:
                draw_wrapped(box, f"No object in this scene uses a material containing "
                                  f"'{prefs.finish_material}'.", icon='ERROR')
            return
        obj, material = users[0]
        col = box.column(align=True)
        if model:
            col.label(text=f"Model    {model}")
        col.label(text=f"Material    {material.name}")
        if len(users) > 1:
            draw_wrapped(col, f"{len(users)} objects use it; reading '{obj.name}'.")
        index = finish_index_at(prefs, obj, material, scene.frame_current)
        if mapping is not None and index in mapping:
            col.label(text=f"Frame {scene.frame_current}    index {index}  ›  "
                           f"{finish_text(finish_entry(prefs, index))}",
                      icon='CHECKMARK')
        else:
            col.label(text=f"Frame {scene.frame_current}    index {index} is not mapped",
                      icon='ERROR')


class RA_PT_output(SidebarPanel, Panel):
    bl_idname = "RA_PT_output"
    bl_label = "04   Output"
    bl_parent_id = "RA_PT_main"

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            return
        scene = context.scene

        ui_field(layout, prefs, "output_folder", "Output folder")
        draw_prefs_link(layout, f"Names  {prefs.name_prefix} · {prefs.name_suffix}  ·  "
                                f"overwrite {'on' if prefs.overwrite else 'off'}")

        info, err = resolve_frame_output(scene, prefs, scene.frame_current)
        box = layout.box()
        if err:
            draw_wrapped(box, err, icon='ERROR')
        else:
            col = box.column(align=True)
            col.label(text="Next file")
            col.label(text=info["name"])


def natural_key(name):
    """Sort '2' before '10' (cameras are named with numbers)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def draw_set_name(layout, cam):
    """Text field for the set name, with a hint where Blender supports it."""
    try:
        layout.prop(cam, "ra_render_name", text="", placeholder="Set name")
    except TypeError:  # Blender without placeholders.
        layout.prop(cam, "ra_render_name", text="")


class RA_PT_cameras(SidebarPanel, Panel):
    bl_idname = "RA_PT_cameras"
    bl_label = "05   Camera Models"
    bl_parent_id = "RA_PT_main"

    def draw_header(self, context):
        self.layout.prop(context.scene, "ra_per_camera_models", text="")

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        models = scene.ra_imported_models

        if not scene.ra_per_camera_models:
            # Simple mode: the name comes from the imported file.
            model, _root, err = model_for_camera(scene, scene.camera)
            if err:
                ui_note(layout, "Import a model first.")
            elif len(models) > 1:
                ui_note(layout, f"{len(models)} models imported. All cameras use "
                                f"'{model}' for the file name. Tick the box to choose "
                                f"the model per camera.", icon='ERROR')
            else:
                ui_note(layout, f"All cameras use '{model}' for the file name. "
                                f"Tick the box to choose the model per camera.")
            return

        cameras = sorted((o for o in scene.objects if o.type == 'CAMERA'),
                         key=lambda o: natural_key(o.name))
        if not cameras:
            ui_note(layout, "The scene has no cameras.", icon='ERROR')
            return
        if not models:
            ui_note(layout, "Import a model first. The lists show only the models "
                            "imported into this scene.")
            return

        active = camera_for_frame(scene, scene.frame_current)
        col = layout.column()
        for cam in cameras:
            row = col.row(align=True)
            split = row.split(factor=0.2, align=True)
            # The camera that renders the frame shown in the timeline is marked.
            split.label(text=cam.name, icon='DOT' if cam == active else 'BLANK1')
            split.prop_search(cam, "ra_render_model", scene, "ra_imported_models",
                              text="")
            # Optional set name: replaces the model name in the file name.
            draw_set_name(split, cam)
            cam_model, _r, cam_err = model_for_camera(scene, cam)
            if not cam_err:
                # The number written after the prefix, counted per file name.
                prefix = getattr(get_prefs(context), "name_prefix", "")
                row.label(text=f"{prefix}{camera_number(scene, cam, cam_model)}")
            assigned = cam.ra_render_model.strip()
            if (assigned and models.get(assigned) is None) or \
                    (not assigned and len(models) > 1):
                row.label(text="", icon='ERROR')

        if len(models) == 1:
            ui_note(layout, f"Cameras left empty render '{models[0].name}', the "
                            f"only model.")
        else:
            ui_note(layout, "Only models imported into this scene are listed. "
                            "Every rendered camera needs one.")
        ui_note(layout, "Set name (optional): replaces the model name in the file "
                        "name when a camera shows several products. The finish "
                        "comes from the chosen model.")


class RA_PT_save(SidebarPanel, Panel):
    bl_idname = "RA_PT_save"
    bl_label = "06   Save Scene"
    bl_parent_id = "RA_PT_main"

    def draw(self, context):
        layout = self.layout
        prefs = get_prefs(context)
        if prefs is None:
            return

        ui_field(layout, context.scene, "ra_model_name", "Name")
        ui_field(layout, prefs, "save_folder", "Folder  (empty: output folder)")

        path, err = scene_save_target(context, prefs)
        if err:
            ui_action(layout, RA_OT_save_scene.bl_idname, "Save Scene As",
                      enabled=False)
            ui_note(layout, err, icon='ERROR')
            return
        ui_note(layout, f"Saves as {os.path.basename(path)}. The original scene is "
                        f"never overwritten.")
        if len(context.scene.ra_imported_models) > 1:
            ui_note(layout, f"'{SET_PREFIX}' is added because more than one model "
                            f"is imported.")
        if os.path.exists(path):
            ui_note(layout, "This file exists: you will be asked to confirm.",
                    icon='ERROR')
        ui_action(layout, RA_OT_save_scene.bl_idname, "Save Scene As")


class RA_PT_render(SidebarPanel, Panel):
    bl_idname = "RA_PT_render"
    bl_label = "07   Render"
    bl_parent_id = "RA_PT_main"

    def draw_header_preset(self, context):
        self.layout.label(text="Manual")

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        prefs = get_prefs(context)
        if prefs is None:
            return

        running = render_job_running()
        ui_action(layout, RA_OT_render.bl_idname,
                  f"Render Current Frame  ·  {scene.frame_current}",
                  enabled=not running).mode = 'CURRENT'
        ui_action(layout, RA_OT_render.bl_idname,
                  f"Render Frame Range  ·  {scene.frame_start}–{scene.frame_end}",
                  icon='RENDER_ANIMATION', enabled=not running, big=True).mode = 'RANGE'

        if _JOB.get("active"):
            box = layout.box()
            total = len(_JOB.get("plan", {})) or 1
            done = len(_JOB.get("written", []))
            box.progress(factor=min(1.0, done / total), type='BAR',
                         text=f"{done} of {total} saved")
            ui_note(box, "Rendering in the render window. Esc there cancels.")
        elif running:
            ui_note(layout, "A render is running.")
        else:
            ui_note(layout, "Ctrl+F12 renders the range with the same names. "
                            "Blender stays responsive.")
        layout.prop(prefs, "auto_naming")


# =============================================================================
# 15. REGISTRATION
# =============================================================================

classes = (
    RA_EmptyPair,
    RA_FinishEntry,
    RA_ImportedModel,
    RA_AddonPreferences,
    RA_UL_empty_pairs,
    RA_UL_finish_map,
    RA_OT_list_action,
    RA_OT_load_defaults,
    RA_OT_open_preferences,
    RA_OT_open_scene_file,
    RA_OT_import_model,
    RA_OT_refresh_models,
    RA_OT_remove_model_entry,
    RA_OT_save_scene,
    RA_OT_render,
    RA_PT_main,
    RA_PT_source,
    RA_PT_model,
    RA_PT_finish,
    RA_PT_output,
    RA_PT_cameras,
    RA_PT_save,
    RA_PT_render,
)

_init_attempts = 0
_addon_keymaps = []


def _init_default_tables():
    """Fill the default tables once. Runs from a timer because the add-on
    preferences do not exist yet while register() is running."""
    global _init_attempts
    _init_attempts += 1
    try:
        prefs = get_prefs(bpy.context)
    except Exception:
        prefs = None
    if prefs is None:
        return 0.5 if _init_attempts < 20 else None
    if not prefs.defaults_initialized:
        if len(prefs.empty_pairs) == 0:
            fill_default_pairs(prefs)
        if len(prefs.finish_map) == 0:
            fill_default_finish_map(prefs)
        prefs.defaults_initialized = True
        mark_prefs_dirty()
    if migrate_finish_map(prefs):
        mark_prefs_dirty()
    return None


def register_keymaps():
    """Ctrl+F12 -> add-on frame range render (add-on keymaps take priority
    over Blender's default Ctrl+F12; unprepared scenes pass the key on)."""
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is None:  # Background mode.
        return
    keymap = keyconfig.keymaps.new(name="Screen", space_type='EMPTY')
    item = keymap.keymap_items.new(RA_OT_render.bl_idname, 'F12', 'PRESS', ctrl=True)
    item.properties.mode = 'RANGE'
    item.properties.from_shortcut = True
    _addon_keymaps.append((keymap, item))


def unregister_keymaps():
    for keymap, item in _addon_keymaps:
        try:
            keymap.keymap_items.remove(item)
        except Exception:
            pass
    _addon_keymaps.clear()


_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()

    # Per-file state, saved with the .blend file.
    bpy.types.Scene.ra_collection = EnumProperty(
        name="Collection",
        description="Collection of this scene that receives the imported model "
                    "with its full hierarchy (the '_T' empty can be anywhere in the scene)",
        items=collection_items,
    )
    bpy.types.Scene.ra_model_name = StringProperty(
        name="Model Name",
        description="Name used for '{name}_Szene.blend' ('Set_' is added in front when "
                    "more than one model is imported). Set to the last imported model",
    )
    bpy.types.Scene.ra_per_camera_models = BoolProperty(
        name="Model per Camera",
        description="Choose which imported model each camera renders (file name and "
                    "finish). Off: every camera uses the imported model's name",
        default=False,
    )
    bpy.types.Scene.ra_imported_models = CollectionProperty(
        name="Imported Models",
        type=RA_ImportedModel,
    )
    bpy.types.Object.ra_render_model = StringProperty(
        name="Render Model",
        description="Imported model rendered by this camera. Its name is used in the "
                    "output file name and its finish material gives the finish suffix",
        update=_on_render_model,
    )
    bpy.types.Object.ra_render_name = StringProperty(
        name="Set Name",
        description="Optional name for a camera that shows several products. It "
                    "replaces the model name in the output file name; the finish "
                    "still comes from the chosen model. Empty: the model name",
    )
    bpy.types.Scene.ra_imported_root = PointerProperty(
        name="Imported Root",
        description="Root '_B' empty of the last imported model",
        type=bpy.types.Object,
    )
    bpy.types.Scene.ra_source_scene_path = StringProperty(
        name="Source Scene Path",
        description="Path of the scene file the model was imported into "
                    "(protected from being overwritten)",
        subtype='FILE_PATH',
    )

    # Runtime state (not saved): last status message.
    bpy.types.WindowManager.ra_status = StringProperty()
    bpy.types.WindowManager.ra_status_is_error = BoolProperty(default=False)

    # Render handlers (automatic names) and the job watcher timer.
    for name, func in RENDER_HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if func not in handlers:
            handlers.append(func)
    if not bpy.app.timers.is_registered(_job_watcher):
        bpy.app.timers.register(_job_watcher, first_interval=0.5, persistent=True)

    register_keymaps()

    global _init_attempts
    _init_attempts = 0
    bpy.app.timers.register(_init_default_tables, first_interval=0.1)


def unregister():
    unregister_keymaps()

    for timer in (_init_default_tables, _job_watcher):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    for name, func in RENDER_HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if func in handlers:
            handlers.remove(func)
    if _JOB.get("active"):
        _JOB["done"] = True
        finalize_job()

    for attr in ("ra_status", "ra_status_is_error"):
        if hasattr(bpy.types.WindowManager, attr):
            delattr(bpy.types.WindowManager, attr)
    for attr in ("ra_collection", "ra_model_name", "ra_imported_root", "ra_per_camera_models",
                 "ra_source_scene_path", "ra_imported_models"):
        if hasattr(bpy.types.Scene, attr):
            delattr(bpy.types.Scene, attr)
    for attr in ("ra_render_model", "ra_render_name"):
        if hasattr(bpy.types.Object, attr):
            delattr(bpy.types.Object, attr)

    _unregister_classes()
