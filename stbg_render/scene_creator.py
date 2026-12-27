# SPDX-License-Identifier: GPL-3.0-or-later
"""Create tab: scene files in batches, from one base scene.

Two modes:

  * One model per scene - a base scene and a folder of model files. Every
    model is imported into its own copy of the base scene (02 Import), every
    camera is fitted to it (Camera Fit) and the scene is saved as
    "{model}_Szene.blend" (08 Save). One scene per model file.
  * Groups of models - a base scene and a list of groups. Each group holds two
    or more model files and becomes "Set_{name}_Szene.blend". For every
    camera you choose before creating: the whole group or one model, and the
    framing (Fit, Width, Not Moved). The model chosen for a camera gives its
    file name and finish; a camera that shows the whole group gets the group
    name as set name.

Each scene is made in a background Blender (scene_worker.py), one after the
other, so this Blender stays free and the base scene is never changed. The
cameras and collections of the base scene are read the same way.

The settings and lists live in the add-on preferences, like the Batch list.
"""

import atexit
import fnmatch
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, IntProperty,
                       StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import batch_render
from . import render_automation as ra
from .camera_fit import FIT_MODES
from .common import (SidebarPanel, STBG_OT_open_folder, draw_wrapped, edit_list,
                     get_prefs, list_buttons, mark_prefs_dirty, prefs_group, redraw,
                     ui_action, ui_field, ui_note)

PREFS_KEY = "creator"
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scene_worker.py")
RESULT_TAG = "STBG_RESULT:"
STATUS_ICONS = batch_render.STATUS_ICONS
SET_PREFIX = ra.SET_PREFIX

# Runtime state (not saved): the running creation and the base scene read.
_RUN = {"active": False}
_READ = {"proc": None}


# =============================================================================
# DATA
# =============================================================================

class STBG_CreatorName(PropertyGroup):
    """A camera or collection name of the base scene."""


class STBG_CreatorFile(PropertyGroup):
    filepath: StringProperty(name="File", subtype='FILE_PATH')
    use: BoolProperty(name="Create", description="Create a scene for this model",
                      default=True, update=mark_prefs_dirty)
    status: EnumProperty(items=[(k, k.title(), "") for k in STATUS_ICONS], default='NONE')
    message: StringProperty()


class STBG_CreatorModel(PropertyGroup):
    """A model file of a group. 'name' is the file name without .blend."""
    filepath: StringProperty(name="File", subtype='FILE_PATH')


class STBG_CreatorCamera(PropertyGroup):
    """How one camera of the base scene is set up in a group's scene.
    'name' is the camera name."""
    group: BoolProperty(
        name="Whole Group",
        description="The camera frames every model of the group together. Off: "
                    "only the chosen model",
        default=True, update=mark_prefs_dirty)
    model: StringProperty(
        name="Model",
        description="The model this camera looks at (when Whole Group is off). It "
                    "always gives the file name block and the finish of its renders",
        update=mark_prefs_dirty)
    mode: EnumProperty(name="Fit", items=FIT_MODES, default='FIT',
                       update=mark_prefs_dirty)


class STBG_CreatorGroup(PropertyGroup):
    """A group of models: one scene. 'name' is the set name."""
    models: CollectionProperty(type=STBG_CreatorModel)
    model_index: IntProperty(default=0)
    cameras: CollectionProperty(type=STBG_CreatorCamera)
    use: BoolProperty(name="Create", default=True, update=mark_prefs_dirty)
    status: EnumProperty(items=[(k, k.title(), "") for k in STATUS_ICONS], default='NONE')
    message: StringProperty()


def _base_update(self, context):
    mark_prefs_dirty(self, context)
    if self.base_scene and os.path.isfile(ra.abs_dir(self.base_scene)):
        start_read(context)


class STBG_CreatorSettings(PropertyGroup):
    mode: EnumProperty(
        name="Mode",
        items=(('MONO', "One Model per Scene",
                "Every model file of a folder becomes its own scene", 'MESH_CUBE', 0),
               ('MULTI', "Groups of Models",
                "Every group of two or more models becomes one 'Set_' scene; you choose "
                "what each camera frames", 'GROUP', 1)),
        default='MONO', update=mark_prefs_dirty)
    base_scene: StringProperty(
        name="Base Scene", subtype='FILE_PATH',
        description="Scene .blend file every new scene starts from (it is never changed)",
        update=_base_update)
    base_read: StringProperty(options={'HIDDEN'})
    base_cameras: CollectionProperty(type=STBG_CreatorName)
    base_collections: CollectionProperty(type=STBG_CreatorName)
    collection: StringProperty(
        name="Collection",
        description="Collection of the base scene that receives the models",
        update=mark_prefs_dirty)
    models_folder: StringProperty(
        name="Models Folder", subtype='DIR_PATH',
        description="Folder with the model .blend files (one scene per file)",
        update=mark_prefs_dirty)
    pattern: StringProperty(name="Pattern", default="*.blend", update=mark_prefs_dirty,
                            description="Only files matching this pattern are added")
    files: CollectionProperty(type=STBG_CreatorFile)
    files_index: IntProperty(default=0)
    groups: CollectionProperty(type=STBG_CreatorGroup)
    groups_index: IntProperty(default=0)
    overwrite: BoolProperty(
        name="Overwrite Existing Scenes",
        description="Off: a scene file that exists already is skipped", default=False,
        update=mark_prefs_dirty)
    add_to_batch: BoolProperty(
        name="Add to Batch",
        description="Add every new scene to the list of Batch > 01 Scenes", default=True,
        update=mark_prefs_dirty)


def get_settings(context=None):
    return prefs_group(PREFS_KEY, context)


def creator_running():
    return _RUN.get("active", False)


def reading():
    proc = _READ.get("proc")
    return proc is not None and proc.poll() is None


def active_group(s):
    return s.groups[s.groups_index] if 0 <= s.groups_index < len(s.groups) else None


def sync_cameras(s, group):
    """One camera row per camera of the base scene, in its order; rows of
    cameras that are gone are removed, settings of the others are kept."""
    names = [c.name for c in s.base_cameras]
    for i in reversed(range(len(group.cameras))):
        if group.cameras[i].name not in names:
            group.cameras.remove(i)
    for position, name in enumerate(names):
        index = group.cameras.find(name)
        if index < 0:
            row = group.cameras.add()
            row.name = name
            index = len(group.cameras) - 1
        if index != position:
            group.cameras.move(index, position)
    stems = [m.name for m in group.models]
    for row in group.cameras:
        if row.model not in stems:
            row.model = stems[0] if stems else ""


# =============================================================================
# CHECKS AND JOBS
# =============================================================================

def save_folder(prefs):
    return ra.abs_dir(prefs.save_folder) or ra.abs_dir(prefs.output_folder)


def target_name(s, group):
    """'Set_{name}_Szene.blend' of a group (as 08 Save names it)."""
    name = group.name.strip() or (group.models[-1].name if group.models else "")
    if not name.startswith(SET_PREFIX):
        name = SET_PREFIX + name
    return name + "_Szene.blend"


def problems(context, s):
    """What must be fixed before creating, or []."""
    prefs = get_prefs(context)
    out = []
    base = ra.abs_dir(s.base_scene)
    if not base or not os.path.isfile(base):
        out.append("Choose the base scene file.")
    elif not ra.same_path(s.base_read, base):
        out.append("Read the base scene (cameras and collections).")
    elif not s.collection or s.base_collections.get(s.collection) is None:
        out.append("Choose the collection that receives the models.")
    if not save_folder(prefs):
        out.append("Set the save folder (below) or the output folder (Prepare > 07).")
    if s.mode == 'MONO':
        if not any(f.use for f in s.files):
            out.append("Add the model files (Scan Folder).")
    else:
        groups = [g for g in s.groups if g.use]
        if not groups:
            out.append("Add a group of models.")
        for i, group in enumerate(s.groups, start=1):
            if not group.use:
                continue
            label = group.name.strip() or f"Group {i}"
            if len(group.models) < 2:
                out.append(f"{label}: add two or more models.")
            stems = [m.name for m in group.models]
            if len(set(stems)) != len(stems):
                out.append(f"{label}: a model is in the group twice.")
            if len(group.cameras) != len(s.base_cameras):
                out.append(f"{label}: read the base scene again to list its cameras.")
    return out


def _group_values(group):
    """Plain values of a settings group (no lists), for the worker."""
    values = {}
    for prop in group.bl_rna.properties:
        key = prop.identifier
        if key in ("rna_type", "name") or prop.type in ('COLLECTION', 'POINTER'):
            continue
        value = getattr(group, key)
        if prop.type in ('FLOAT', 'INT', 'BOOLEAN') and getattr(prop, "is_array", False):
            value = list(value)
        values[key] = value
    return values


def _settings(prefs):
    return {
        "reuse_materials": prefs.reuse_materials,
        "match_rotation": prefs.match_rotation,
        "save_folder": ra.abs_dir(prefs.save_folder),
        "output_folder": ra.abs_dir(prefs.output_folder),
        "empty_pairs": [(p.b_name, p.t_name) for p in prefs.empty_pairs],
        "use_stbg_settings": getattr(prefs, "use_stbg_settings", True),
        "groups": {key: _group_values(getattr(prefs, key))
                   for key in ("global_params", "camera_fit") if hasattr(prefs, key)},
    }


def build_jobs(context, s):
    """[(kind, key, label, job dict)] in the order they are created."""
    prefs = get_prefs(context)
    common = {"action": "create", "addon_id": ra.ADDON_ID, "settings": _settings(prefs),
              "collection": s.collection, "overwrite": s.overwrite}
    jobs = []
    if s.mode == 'MONO':
        for f in s.files:
            if f.use:
                job = dict(common, mode='MONO', models=[f.filepath], cameras=[],
                           set_name="")
                jobs.append(('FILE', f.filepath, os.path.basename(f.filepath), job))
    else:
        for i, group in enumerate(s.groups):
            if not group.use:
                continue
            cameras = [{"camera": c.name, "group": c.group, "model": c.model,
                        "mode": c.mode} for c in group.cameras]
            job = dict(common, mode='MULTI', models=[m.filepath for m in group.models],
                       cameras=cameras, set_name=group.name.strip())
            jobs.append(('GROUP', i, target_name(s, group), job))
    return jobs


def _item(s, kind, key):
    if kind == 'FILE':
        return next((f for f in s.files if f.filepath == key), None)
    return s.groups[key] if 0 <= key < len(s.groups) else None


# =============================================================================
# BACKGROUND PROCESSES
# =============================================================================

def _popen(base, job_path, log_path):
    log = open(log_path, "w", encoding="utf-8", errors="replace")
    cmd = [bpy.app.binary_path, "-b", base, "--python", WORKER, "--", job_path]
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=flags)
    except OSError:
        log.close()
        raise
    return proc, log


def _read_result(log_path):
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if line.startswith(RESULT_TAG):
            try:
                return json.loads(line[len(RESULT_TAG):])
            except ValueError:
                return None
    return None


def _tmp_dir(kind):
    path = os.path.join(tempfile.gettempdir(), "stbg_scene_creator",
                        datetime.now().strftime("%Y%m%d_%H%M%S_") + kind)
    os.makedirs(path, exist_ok=True)
    return path


# --- Read the base scene ------------------------------------------------------

def start_read(context=None):
    s = get_settings(context)
    if s is None or reading():
        return False
    base = ra.abs_dir(s.base_scene)
    if not os.path.isfile(base):
        return False
    tmp = _tmp_dir("read")
    job_path = os.path.join(tmp, "read.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        json.dump({"action": "read"}, fh)
    log_path = os.path.join(tmp, "read.log")
    try:
        proc, log = _popen(base, job_path, log_path)
    except OSError as exc:
        ra.set_status(context or bpy.context, f"Could not start Blender: {exc}", True)
        return False
    _READ.update(proc=proc, log=log, log_path=log_path, base=base, started=time.time())
    if not bpy.app.timers.is_registered(_read_tick):
        bpy.app.timers.register(_read_tick, first_interval=0.5, persistent=True)
    redraw('VIEW_3D')
    return True


def _read_tick():
    try:
        proc = _READ.get("proc")
        if proc is None:
            return None
        if proc.poll() is None:
            redraw('VIEW_3D')
            return 0.5
        _READ["log"].close()
        result = _read_result(_READ["log_path"])
        _READ["proc"] = None
        s = get_settings()
        if s is None:
            return None
        context = bpy.context
        if not result or result.get("kind") != 'READ':
            ra.set_status(context, "The base scene could not be read. Log: %s"
                          % _READ["log_path"], True)
            redraw('VIEW_3D')
            return None
        s.base_cameras.clear()
        for name in result["cameras"]:
            s.base_cameras.add().name = name
        s.base_collections.clear()
        for name in result["collections"]:
            s.base_collections.add().name = name
        if s.base_collections.get(s.collection) is None:
            # Keep the choice of Prepare if the base scene has it.
            prepared = s.base_collections.get("Products") or (
                s.base_collections[0] if len(s.base_collections) else None)
            s.collection = prepared.name if prepared else ""
        s.base_read = _READ["base"]
        for group in s.groups:
            sync_cameras(s, group)
        mark_prefs_dirty()
        ra.set_status(context, "Base scene read: %d camera(s), %d collection(s)."
                      % (len(s.base_cameras), len(s.base_collections)))
        redraw('VIEW_3D')
    except Exception as exc:  # noqa: BLE001 - a timer must never raise
        print("STBG scene creator (read):", exc)
    return None


# --- Create the scenes --------------------------------------------------------

def _start_next():
    s = get_settings()
    while _RUN["queue"]:
        kind, key, label, job = _RUN["queue"].pop(0)
        item = _item(s, kind, key) if s else None
        _RUN["count"] += 1
        stem = "%02d" % _RUN["count"]
        job_path = os.path.join(_RUN["tmp"], stem + ".json")
        with open(job_path, "w", encoding="utf-8") as fh:
            json.dump(job, fh, indent=1)
        log_path = os.path.join(_RUN["tmp"], stem + ".log")
        try:
            proc, log = _popen(_RUN["base"], job_path, log_path)
        except OSError as exc:
            if item:
                item.status, item.message = 'ERROR', "Could not start Blender: %s" % exc
            _RUN["failed"] += 1
            continue
        _RUN.update(proc=proc, log=log, log_path=log_path, kind=kind, key=key,
                    label=label, file_started=time.time())
        if item:
            item.status, item.message = 'RUNNING', "Creating..."
        return True
    return False


def _finish_current(cancelled=False):
    proc = _RUN.get("proc")
    if proc is None:
        return
    _RUN["log"].close()
    s = get_settings()
    item = _item(s, _RUN["kind"], _RUN["key"]) if s else None
    result = None if cancelled else _read_result(_RUN["log_path"])
    seconds = time.time() - _RUN["file_started"]
    if cancelled:
        status, message = 'CANCELLED', "Cancelled."
    elif result is None:
        status = 'ERROR'
        message = "Blender stopped (exit code %s). Log: %s" % (proc.returncode,
                                                                _RUN["log_path"])
    else:
        message = result.get("message", "")
        errors = result.get("errors", [])
        if result["kind"] == 'DONE':
            _RUN["created"].append(result["path"])
            status = 'WARNING' if errors else 'DONE'
            message += " (%ds)" % seconds
            if errors:
                message += " Problems: " + " | ".join(errors)
            prefs = get_prefs()
            if s is not None and s.add_to_batch and prefs is not None:
                batch_render._add_path(prefs.batch, result["path"])
        elif result["kind"] == 'SKIPPED':
            status = 'SKIPPED'
        else:
            status = 'ERROR'
            message = " | ".join(errors) or message
    if status == 'ERROR':
        _RUN["failed"] += 1
    if item:
        item.status, item.message = status, message
    print("STBG scene creator: %s -> %s %s" % (_RUN["label"], status, message))
    _RUN.update(proc=None, log=None)


def _end(cancelled=False):
    _RUN["active"] = False
    message = "Create %s: %d scene(s) saved, %d failed, in %s." % (
        "cancelled" if cancelled else "finished", len(_RUN.get("created", [])),
        _RUN.get("failed", 0), batch_render.clock(time.time() - _RUN.get("started",
                                                                          time.time())))
    try:
        ra.set_status(bpy.context, message, is_error=_RUN.get("failed", 0) > 0)
    except Exception:  # noqa: BLE001
        pass
    mark_prefs_dirty()
    print("STBG:", message)


def _tick():
    try:
        if not _RUN.get("active"):
            return None
        proc = _RUN.get("proc")
        if proc is not None and proc.poll() is None:
            s = get_settings()
            item = _item(s, _RUN["kind"], _RUN["key"]) if s else None
            if item:
                item.message = "Creating for %s" % batch_render.clock(
                    time.time() - _RUN["file_started"])
            redraw('VIEW_3D')
            return 1.0
        _finish_current()
        if not _start_next():
            _end()
            redraw('VIEW_3D')
            return None
        redraw('VIEW_3D')
        return 1.0
    except Exception as exc:  # noqa: BLE001 - a timer must never raise
        print("STBG scene creator timer error:", exc)
        return 1.0


def cancel(context=None):
    if not _RUN.get("active"):
        return
    proc = _RUN.get("proc")
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    _finish_current(cancelled=True)
    s = get_settings(context)
    for kind, key, _label, _job in _RUN.get("queue", []):
        item = _item(s, kind, key) if s else None
        if item:
            item.status, item.message = 'CANCELLED', "Not created."
    _RUN["queue"] = []
    _end(cancelled=True)
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)


def _kill_on_exit():
    for state in (_RUN, _READ):
        proc = state.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()


# =============================================================================
# OPERATORS
# =============================================================================

class STBG_OT_creator_read(Operator):
    """Read the cameras and collections of the base scene (in a background Blender)"""
    bl_idname = "stbg_render.creator_read"
    bl_label = "Read Base Scene"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return not reading() and not creator_running()

    def execute(self, context):
        if not start_read(context):
            self.report({'ERROR'}, "Choose an existing base scene file first.")
            return {'CANCELLED'}
        return {'FINISHED'}


class STBG_OT_creator_scan(Operator):
    """Add the model files of the folder that match the pattern"""
    bl_idname = "stbg_render.creator_scan"
    bl_label = "Scan Folder"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        s = get_settings(context)
        folder = ra.abs_dir(s.models_folder)
        if not folder or not os.path.isdir(folder):
            self.report({'ERROR'}, "Choose an existing models folder first.")
            return {'CANCELLED'}
        names = [n for n in ra.list_blend_files(folder)
                 if fnmatch.fnmatch(n.lower(), (s.pattern or "*.blend").lower())]
        known = {os.path.normcase(f.filepath) for f in s.files}
        added = 0
        for name in names:
            path = os.path.normpath(os.path.join(folder, name))
            if os.path.normcase(path) not in known:
                s.files.add().filepath = path
                added += 1
        mark_prefs_dirty(context=context)
        self.report({'INFO'}, "%d model file(s) added (%d in the folder)." % (added,
                                                                              len(names)))
        return {'FINISHED'}


class STBG_OT_creator_list(Operator):
    """Edit the list"""
    bl_idname = "stbg_render.creator_list"
    bl_label = "Create List"
    bl_options = {'INTERNAL'}

    target: EnumProperty(items=(('FILES', "Files", ""), ('GROUPS', "Groups", ""),
                                ('MODELS', "Models", "")))
    action: EnumProperty(items=(('ADD', "Add", "Add a new group"),
                                ('REMOVE', "Remove", "Remove the selected row"),
                                ('UP', "Up", "Move up"), ('DOWN', "Down", "Move down"),
                                ('CLEAR', "Clear", "Remove all rows"),
                                ('RESET', "Reset", "Clear the status of every row")))

    @classmethod
    def poll(cls, context):
        return not creator_running()

    def execute(self, context):
        s = get_settings(context)
        if self.target == 'FILES':
            owner, coll, index = s, "files", "files_index"
        elif self.target == 'GROUPS':
            owner, coll, index = s, "groups", "groups_index"
        else:
            owner = active_group(s)
            if owner is None:
                return {'CANCELLED'}
            coll, index = "models", "model_index"
        if self.action == 'ADD':
            group = s.groups.add()
            s.groups_index = len(s.groups) - 1
            sync_cameras(s, group)
        elif self.action == 'RESET':
            for item in getattr(owner, coll):
                item.status, item.message = 'NONE', ""
        else:
            edit_list(owner, coll, index, self.action)
            if self.target == 'MODELS':
                sync_cameras(s, owner)
        mark_prefs_dirty(context=context)
        return {'FINISHED'}


class STBG_OT_creator_add_models(Operator):
    """Choose the model files of the selected group (two or more)"""
    bl_idname = "stbg_render.creator_add_models"
    bl_label = "Add Models"
    bl_options = {'INTERNAL'}

    directory: StringProperty(subtype='DIR_PATH')
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    filter_glob: StringProperty(default="*.blend", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active_group(s) is not None and not creator_running()

    def invoke(self, context, event):
        s = get_settings(context)
        folder = ra.abs_dir(s.models_folder) or ra.abs_dir(get_prefs(context).model_folder)
        if folder:
            self.directory = folder + os.sep
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        s = get_settings(context)
        group = active_group(s)
        added = 0
        for f in self.files:
            if not f.name.lower().endswith(".blend"):
                continue
            path = os.path.normpath(os.path.join(self.directory, f.name))
            stem = os.path.splitext(f.name)[0]
            if group.models.get(stem) is not None:
                continue
            model = group.models.add()
            model.name, model.filepath = stem, path
            added += 1
        group.model_index = len(group.models) - 1
        sync_cameras(s, group)
        mark_prefs_dirty(context=context)
        self.report({'INFO'}, "%d model(s) added to the group." % added)
        return {'FINISHED'}


class STBG_OT_creator_start(Operator):
    """Create the scene files one after another in background Blenders"""
    bl_idname = "stbg_render.creator_start"
    bl_label = "Create Scenes"

    @classmethod
    def poll(cls, context):
        return get_settings(context) is not None and not creator_running() \
            and not reading()

    def execute(self, context):
        s = get_settings(context)
        found = problems(context, s)
        if found:
            return ra.fail(self, context, " ".join(found))
        jobs = build_jobs(context, s)
        for kind, key, _label, _job in jobs:
            item = _item(s, kind, key)
            if item:
                item.status, item.message = 'QUEUED', ""
        _RUN.clear()
        _RUN.update(active=True, queue=jobs, total=len(jobs), count=0, created=[],
                    failed=0, tmp=_tmp_dir("create"), base=ra.abs_dir(s.base_scene),
                    proc=None, started=time.time())
        if not _start_next():
            _end()
            return ra.fail(self, context, "No scene could be started.")
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=1.0, persistent=True)
        ra.set_status(context, "Creating %d scene(s). Logs: %s" % (len(jobs), _RUN["tmp"]))
        return {'FINISHED'}


class STBG_OT_creator_cancel(Operator):
    """Stop the scene being created and cancel the rest"""
    bl_idname = "stbg_render.creator_cancel"
    bl_label = "Cancel"

    @classmethod
    def poll(cls, context):
        return creator_running()

    def execute(self, context):
        cancel(context)
        return {'FINISHED'}


# =============================================================================
# UI
# =============================================================================

class STBG_UL_creator_files(UIList):
    bl_idname = "STBG_UL_creator_files"

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        row = layout.row(align=True)
        row.prop(item, "use", text="")
        row.label(text=os.path.basename(item.filepath) or "(no file)",
                  icon=STATUS_ICONS.get(item.status, 'BLANK1'))


class STBG_UL_creator_groups(UIList):
    bl_idname = "STBG_UL_creator_groups"

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        row = layout.row(align=True)
        row.prop(item, "use", text="")
        name = item.name.strip() or "Group %d" % (index + 1)
        row.label(text="%s  ·  %d model(s)" % (name, len(item.models)),
                  icon=STATUS_ICONS.get(item.status, 'BLANK1'))


class STBG_UL_creator_models(UIList):
    bl_idname = "STBG_UL_creator_models"

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        layout.label(text=item.name, icon='FILE_BLEND')


class STBG_PT_creator(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator"
    bl_label = "Create · scene files"

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        if s is None:
            layout.label(text="Add-on preferences are not available.", icon='ERROR')
            return
        col = layout.column()
        col.enabled = not creator_running()
        col.prop(s, "mode", expand=True)
        if s.mode == 'MONO':
            ui_note(layout, "Every model file of a folder becomes its own scene; every "
                            "camera is fitted to it.")
        else:
            ui_note(layout, "Every group of two or more models becomes one 'Set_' "
                            "scene. Choose what each camera frames before creating.")
        if creator_running():
            box = layout.box()
            total = _RUN.get("total", 0) or 1
            done = _RUN.get("count", 0) - (1 if _RUN.get("proc") else 0)
            box.progress(factor=min(1.0, done / total), type='BAR',
                         text="%d of %d scene(s)" % (done, total))
            box.label(text=_RUN.get("label", ""), icon='FILE_BLEND')
            ui_action(layout, STBG_OT_creator_cancel.bl_idname, "Cancel", icon='CANCEL')


class STBG_PT_creator_base(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator_base"
    bl_label = "01   Base Scene"
    bl_parent_id = "STBG_PT_creator"
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        col = layout.column()
        col.enabled = not creator_running()
        ui_field(col, s, "base_scene", "Base scene file")
        row = col.row(align=True)
        if reading():
            row.label(text="Reading the base scene…", icon='TIME')
            return
        row.operator(STBG_OT_creator_read.bl_idname, icon='FILE_REFRESH')
        base = ra.abs_dir(s.base_scene)
        if base and ra.same_path(s.base_read, base):
            col.prop_search(s, "collection", s, "base_collections", text="Collection",
                            icon='OUTLINER_COLLECTION')
            names = ", ".join(c.name for c in s.base_cameras) or "none"
            ui_note(col, "Cameras: %s" % names, icon='CAMERA_DATA')
        elif base:
            ui_note(col, "Read the base scene to list its cameras and collections.",
                    icon='INFO')


class STBG_PT_creator_models(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator_models"
    bl_label = "02   Models"
    bl_parent_id = "STBG_PT_creator"
    bl_order = 2

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and s.mode == 'MONO'

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        col = layout.column()
        col.enabled = not creator_running()
        ui_field(col, s, "models_folder", "Models folder")
        row = col.row(align=True)
        row.prop(s, "pattern", text="")
        row.operator(STBG_OT_creator_scan.bl_idname, icon='FILE_FOLDER')
        row = layout.row()
        row.template_list(STBG_UL_creator_files.bl_idname, "", s, "files", s,
                          "files_index", rows=5)
        list_buttons(row, STBG_OT_creator_list.bl_idname,
                     (('REMOVE', 'REMOVE'), ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN'), None,
                      ('CLEAR', 'TRASH'), ('RESET', 'LOOP_BACK')), target='FILES')
        if 0 <= s.files_index < len(s.files) and s.files[s.files_index].message:
            item = s.files[s.files_index]
            draw_wrapped(layout.box(), item.message,
                         icon=STATUS_ICONS.get(item.status, 'NONE'), width=46)
        ui_note(layout, "Scene name: {model}_Szene.blend. Every camera keeps its "
                        "Camera Fit mode of the base scene (Fit, Width, Not Moved).")


class STBG_PT_creator_groups(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator_groups"
    bl_label = "02   Groups"
    bl_parent_id = "STBG_PT_creator"
    bl_order = 2

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and s.mode == 'MULTI'

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        layout.enabled = not creator_running()
        row = layout.row()
        row.template_list(STBG_UL_creator_groups.bl_idname, "", s, "groups", s,
                          "groups_index", rows=4)
        list_buttons(row, STBG_OT_creator_list.bl_idname,
                     (('ADD', 'ADD'), ('REMOVE', 'REMOVE'), ('UP', 'TRIA_UP'),
                      ('DOWN', 'TRIA_DOWN'), None, ('CLEAR', 'TRASH'),
                      ('RESET', 'LOOP_BACK')), target='GROUPS')
        group = active_group(s)
        if group is None:
            ui_note(layout, "Add a group (+), then its models. Add as many groups as "
                            "you need; they all use the same base scene.")
            return
        if group.message:
            draw_wrapped(layout.box(), group.message,
                         icon=STATUS_ICONS.get(group.status, 'NONE'), width=46)

        box = layout.box()
        ui_field(box, group, "name", "Set name  (empty: the last model)")
        ui_note(box, "Saved as %s" % target_name(s, group))
        row = box.row()
        row.template_list(STBG_UL_creator_models.bl_idname, "", group, "models", group,
                          "model_index", rows=3)
        col = row.column(align=True)
        col.operator(STBG_OT_creator_add_models.bl_idname, text="", icon='ADD')
        list_buttons(col, STBG_OT_creator_list.bl_idname,
                     (('REMOVE', 'REMOVE'), ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN')),
                     target='MODELS')
        if len(group.models) < 2:
            ui_note(box, "Add two or more models.", icon='ERROR')

        box = layout.box()
        box.label(text="Cameras", icon='CAMERA_DATA')
        if not group.cameras:
            ui_note(box, "Read the base scene to list its cameras.")
            return
        col = box.column(align=True)
        for cam in group.cameras:
            row = col.row(align=True)
            split = row.split(factor=0.15, align=True)
            split.label(text=cam.name)
            split = split.split(factor=0.3, align=True)
            split.prop(cam, "group", text="Group", toggle=True)
            split = split.split(factor=0.62, align=True)
            split.prop_search(cam, "model", group, "models", text="")
            split.prop(cam, "mode", text="")
        ui_note(box, "Group: frames all models together. Off: frames the chosen model, "
                     "aimed at its null. Width: only the width fills the Center-Cut. "
                     "The model gives each camera's file name and finish; group "
                     "cameras get the set name.")


class STBG_PT_creator_save(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator_save"
    bl_label = "03   Save"
    bl_parent_id = "STBG_PT_creator"
    bl_order = 3

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        prefs = get_prefs(context)
        col = layout.column()
        col.enabled = not creator_running()
        ui_field(col, prefs, "save_folder", "Folder  (empty: output folder)")
        folder = save_folder(prefs)
        if folder:
            row = col.row(align=True)
            row.label(text=folder)
            row.operator(STBG_OT_open_folder.bl_idname, text="",
                         icon='FILE_FOLDER').path = folder
        col.prop(s, "overwrite")
        col.prop(s, "add_to_batch")


class STBG_PT_creator_run(SidebarPanel, Panel):
    bl_idname = "STBG_PT_creator_run"
    bl_label = "Create"
    bl_parent_id = "STBG_PT_creator"
    bl_options = {'HIDE_HEADER'}
    bl_order = 9

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        if creator_running():
            ui_action(layout, STBG_OT_creator_cancel.bl_idname, "Cancel", icon='CANCEL',
                      big=True)
            return
        if s.mode == 'MONO':
            count = sum(1 for f in s.files if f.use)
        else:
            count = sum(1 for g in s.groups if g.use)
        found = problems(context, s)
        ui_action(layout, STBG_OT_creator_start.bl_idname, "Create %d Scene(s)" % count,
                  icon='DUPLICATE', enabled=not found and not reading(), big=True)
        for text in found:
            ui_note(layout, text, icon='ERROR')
        if not found:
            ui_note(layout, "Each scene is made in a background Blender from the base "
                            "scene, which is never changed. You can keep working.")


# Settings group stored in the preferences (the last class is the group).
property_classes = (STBG_CreatorName, STBG_CreatorFile, STBG_CreatorModel,
                    STBG_CreatorCamera, STBG_CreatorGroup, STBG_CreatorSettings)
classes = (STBG_OT_creator_read, STBG_OT_creator_scan, STBG_OT_creator_list,
           STBG_OT_creator_add_models, STBG_OT_creator_start, STBG_OT_creator_cancel,
           STBG_UL_creator_files, STBG_UL_creator_groups, STBG_UL_creator_models,
           STBG_PT_creator, STBG_PT_creator_base, STBG_PT_creator_models,
           STBG_PT_creator_groups, STBG_PT_creator_save, STBG_PT_creator_run)
_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()
    atexit.register(_kill_on_exit)


def unregister():
    cancel()
    proc = _READ.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()
    for timer in (_tick, _read_tick):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    atexit.unregister(_kill_on_exit)
    _unregister_classes()
