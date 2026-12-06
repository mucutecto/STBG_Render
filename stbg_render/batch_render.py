# SPDX-License-Identifier: GPL-3.0-or-later
"""Batch Render (tab "Batch").

Renders a list of .blend files one after another, each in its own background
Blender process (batch_worker.py), so this Blender stays usable. Files
prepared with Render Automation are saved with its output folder and naming
structure; other files follow the chosen fallback.

The list and its options are stored in the add-on preferences (they survive
opening other files).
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
                       PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import render_automation as ra

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batch_worker.py")
RESULT_TAG = "STBG_RESULT:"

STATUS_ICONS = {
    'NONE': 'BLANK1', 'QUEUED': 'TIME', 'RUNNING': 'RENDER_STILL', 'DONE': 'CHECKMARK',
    'WARNING': 'ERROR', 'ERROR': 'CANCEL', 'SKIPPED': 'FORWARD', 'CANCELLED': 'X',
}

# Runtime state of the running batch (not saved).
_RUN = {"active": False}


# =============================================================================
# Data
# =============================================================================

class STBG_BatchItem(PropertyGroup):
    filepath: StringProperty(name="File", subtype='FILE_PATH')
    use: BoolProperty(name="Render", description="Include this file in the batch",
                      default=True)
    status: EnumProperty(items=[(k, k.title(), "") for k in STATUS_ICONS], default='NONE')
    message: StringProperty()


class STBG_BatchSettings(PropertyGroup):
    folder: StringProperty(
        name="Folder", subtype='DIR_PATH',
        description="Folder whose .blend files are added with 'Add Folder'")
    pattern: StringProperty(
        name="Pattern", default="*_Szene.blend",
        description="Only files matching this pattern are added from the folder "
                    "('*_Szene.blend' = scenes saved by Render Automation, '*.blend' = all)")
    frames: EnumProperty(
        name="Frames",
        items=(('RANGE', "Frame Range", "Render the frame range saved in each file"),
               ('CURRENT', "Current Frame", "Render the current frame saved in each file")),
        default='RANGE')
    fallback: EnumProperty(
        name="Files Without Model",
        description="What happens with files that have no Render Automation model",
        items=(('SKIP', "Skip", "Do not render them"),
               ('OUTPUT_FOLDER', "Output Folder",
                "Render to the Render Automation output folder as {file}_{camera}_{frame}"),
               ('FILE_SETTINGS', "File Output Settings",
                "Render with the output path and format saved in the file")),
        default='OUTPUT_FOLDER')
    items: CollectionProperty(type=STBG_BatchItem)
    index: IntProperty(default=0)


def get_batch(context=None):
    prefs = ra.get_prefs(context)
    return getattr(prefs, "batch", None) if prefs else None


def batch_running():
    return _RUN.get("active", False)


# =============================================================================
# Process control
# =============================================================================

def _ra_settings(prefs):
    return {
        "output_folder": ra.abs_dir(prefs.output_folder),
        "name_prefix": prefs.name_prefix,
        "name_suffix": prefs.name_suffix,
        "overwrite": prefs.overwrite,
        "finish_material": prefs.finish_material,
        "index_source": prefs.index_source,
        "finish_map": [(e.index, e.suffix) for e in prefs.finish_map],
        # Export presets of this session (Export tab), or None.
        "export": (ra.AFTER_WRITE["snapshot"](prefs)
                   if ra.AFTER_WRITE.get("snapshot") else None),
    }


def _item_by_path(batch, path):
    for item in batch.items:
        if item.filepath == path:
            return item
    return None


def _start_next():
    """Start the next queued file. Returns False when the queue is empty."""
    batch = get_batch()
    queue = _RUN["queue"]
    while queue:
        path = queue.pop(0)
        item = _item_by_path(batch, path) if batch else None
        if not os.path.isfile(path):
            if item:
                item.status, item.message = 'ERROR', "File not found."
            _RUN["failed"] += 1
            continue
        stem = os.path.splitext(os.path.basename(path))[0]
        log_path = os.path.join(_RUN["tmp"], "%02d_%s.log" % (_RUN["count"], stem))
        _RUN["count"] += 1
        log = open(log_path, "w", encoding="utf-8", errors="replace")
        cmd = [bpy.app.binary_path, "-b", path, "--python", WORKER, "--", _RUN["job"]]
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, creationflags=flags)
        except OSError as exc:
            log.close()
            if item:
                item.status, item.message = 'ERROR', "Could not start Blender: %s" % exc
            _RUN["failed"] += 1
            continue
        _RUN.update(proc=proc, log=log, log_path=log_path, path=path,
                    file_started=time.time())
        if item:
            item.status, item.message = 'RUNNING', "Starting..."
        return True
    return False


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


def _progress_line(log_path):
    """Last 'Fra:' line of the log, shortened, to show what is rendering."""
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(tail):
        if line.startswith("Fra:"):
            parts = [p.strip() for p in line.split("|")]
            return " | ".join([parts[0].split()[0]] + parts[-1:])[:60]
    return ""


def _finish_current(cancelled=False):
    proc, path = _RUN.get("proc"), _RUN.get("path")
    if proc is None:
        return
    _RUN["log"].close()
    batch = get_batch()
    item = _item_by_path(batch, path) if batch else None
    result = None if cancelled else _read_result(_RUN["log_path"])
    elapsed = time.time() - _RUN["file_started"]

    if cancelled:
        status, message = 'CANCELLED', "Cancelled."
    elif result is None:
        status = 'ERROR'
        message = "Blender stopped (exit code %s). Log: %s" % (proc.returncode,
                                                                _RUN["log_path"])
    else:
        written, errors = result["written"], result["errors"]
        _RUN["written"] += len(written)
        if result["kind"] == 'SKIPPED':
            status, message = 'SKIPPED', result["message"]
        else:
            how = {"RA": "Render Automation names", "FOLDER": "output folder",
                   "FILE": "file output settings"}.get(result["kind"], "")
            message = "%d file(s) saved (%s) in %ds." % (len(written), how, elapsed)
            if written:
                message += " Last: %s" % os.path.basename(written[-1])
            if errors:
                message += " Problems: " + " | ".join(errors)
            status = 'DONE' if not errors else ('WARNING' if written else 'ERROR')
    if status == 'ERROR':
        _RUN["failed"] += 1
    if item:
        item.status, item.message = status, message
    print("STBG_Render batch: %s -> %s %s" % (os.path.basename(path), status, message))
    _RUN.update(proc=None, log=None, path=None)


def _end_batch(context=None, cancelled=False):
    _RUN["active"] = False
    total = _RUN.get("total", 0)
    message = "Batch %s: %d file(s), %d render(s) saved, %d failed." % (
        "cancelled" if cancelled else "finished", total, _RUN.get("written", 0),
        _RUN.get("failed", 0))
    try:
        ra.set_status(context or bpy.context, message, is_error=_RUN.get("failed", 0) > 0)
    except Exception:
        pass
    print("STBG_Render:", message)


def _redraw():
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    except Exception:
        pass


def _tick():
    """Timer: watch the running process and start the next file."""
    try:
        if not _RUN.get("active"):
            return None
        proc = _RUN.get("proc")
        if proc is not None and proc.poll() is None:
            batch = get_batch()
            item = _item_by_path(batch, _RUN["path"]) if batch else None
            if item:
                line = _progress_line(_RUN["log_path"])
                item.message = "%ds  %s" % (time.time() - _RUN["file_started"], line)
            _redraw()
            return 1.0
        _finish_current()
        if not _start_next():
            _end_batch()
            _redraw()
            return None
        _redraw()
        return 1.0
    except Exception as exc:  # A timer must never raise.
        print("STBG_Render batch timer error:", exc)
        return 1.0


def cancel_batch(context=None):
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
    batch = get_batch(context)
    for path in _RUN.get("queue", []):
        item = _item_by_path(batch, path) if batch else None
        if item:
            item.status, item.message = 'CANCELLED', "Not rendered."
    _RUN["queue"] = []
    _end_batch(context, cancelled=True)
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)


def _kill_on_exit():
    proc = _RUN.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()


# =============================================================================
# Operators
# =============================================================================

def _add_path(batch, path):
    path = os.path.normpath(path)
    if any(ra.same_path(item.filepath, path) for item in batch.items):
        return False
    item = batch.items.add()
    item.filepath = path
    batch.index = len(batch.items) - 1
    return True


class STBG_OT_batch_add_folder(Operator):
    """Add the .blend files of the folder that match the pattern"""
    bl_idname = "stbg_render.batch_add_folder"
    bl_label = "Add Folder"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        batch = get_batch(context)
        folder = ra.abs_dir(batch.folder)
        if not folder or not os.path.isdir(folder):
            self.report({'ERROR'}, "Choose an existing folder first.")
            return {'CANCELLED'}
        names = [n for n in ra.list_blend_files(folder)
                 if fnmatch.fnmatch(n.lower(), (batch.pattern or "*.blend").lower())]
        added = sum(_add_path(batch, os.path.join(folder, n)) for n in names)
        ra.mark_prefs_dirty(context=context)
        self.report({'INFO'}, "%d file(s) added (%d matching)." % (added, len(names)))
        return {'FINISHED'}


class STBG_OT_batch_add_files(Operator):
    """Choose .blend files to add to the batch"""
    bl_idname = "stbg_render.batch_add_files"
    bl_label = "Add Files"
    bl_options = {'INTERNAL'}

    directory: StringProperty(subtype='DIR_PATH')
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    filter_glob: StringProperty(default="*.blend", options={'HIDDEN'})

    def invoke(self, context, event):
        batch = get_batch(context)
        if batch and ra.abs_dir(batch.folder):
            self.directory = ra.abs_dir(batch.folder) + os.sep
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        batch = get_batch(context)
        added = 0
        for f in self.files:
            if f.name.lower().endswith(".blend"):
                added += _add_path(batch, os.path.join(self.directory, f.name))
        ra.mark_prefs_dirty(context=context)
        self.report({'INFO'}, "%d file(s) added." % added)
        return {'FINISHED'}


class STBG_OT_batch_list_action(Operator):
    """Edit the batch list"""
    bl_idname = "stbg_render.batch_list_action"
    bl_label = "Batch List"
    bl_options = {'INTERNAL'}

    action: EnumProperty(items=(('REMOVE', "Remove", "Remove the selected file"),
                                ('UP', "Up", "Move up"), ('DOWN', "Down", "Move down"),
                                ('CLEAR', "Clear", "Remove all files"),
                                ('RESET', "Reset", "Clear the status of all files")))

    @classmethod
    def poll(cls, context):
        return not batch_running()

    def execute(self, context):
        batch = get_batch(context)
        items, i = batch.items, batch.index
        if self.action == 'CLEAR':
            items.clear()
            batch.index = 0
        elif self.action == 'RESET':
            for item in items:
                item.status, item.message = 'NONE', ""
        elif 0 <= i < len(items):
            if self.action == 'REMOVE':
                items.remove(i)
                batch.index = min(i, len(items) - 1)
            elif self.action == 'UP' and i > 0:
                items.move(i, i - 1)
                batch.index = i - 1
            elif self.action == 'DOWN' and i < len(items) - 1:
                items.move(i, i + 1)
                batch.index = i + 1
        ra.mark_prefs_dirty(context=context)
        return {'FINISHED'}


class STBG_OT_batch_start(Operator):
    """Render the checked files one after another in the background. Files prepared with Render Automation get its output folder and file names"""
    bl_idname = "stbg_render.batch_start"
    bl_label = "Start Batch Render"

    @classmethod
    def poll(cls, context):
        batch = get_batch(context)
        return (batch is not None and not batch_running()
                and any(item.use for item in batch.items))

    def execute(self, context):
        prefs = ra.get_prefs(context)
        batch = prefs.batch
        settings = _ra_settings(prefs)
        if not settings["output_folder"] and batch.fallback != 'FILE_SETTINGS':
            return ra.fail(self, context, "Set the output folder in the Render tab "
                                          "(04 Output) first.")
        paths = [item.filepath for item in batch.items if item.use]
        current = bpy.data.filepath
        if current and bpy.data.is_dirty and any(ra.same_path(p, current) for p in paths):
            self.report({'WARNING'}, "The open file has unsaved changes: the batch "
                                     "renders the version saved on disk.")
        for item in batch.items:
            item.status = 'QUEUED' if item.use else 'NONE'
            item.message = ""

        tmp = os.path.join(tempfile.gettempdir(), "stbg_render_batch",
                           datetime.now().strftime("%Y%m%d_%H%M%S"))
        os.makedirs(tmp, exist_ok=True)
        job_path = os.path.join(tmp, "job.json")
        with open(job_path, "w", encoding="utf-8") as fh:
            json.dump({"addon_id": ra.ADDON_ID, "settings": settings,
                       "frames": batch.frames, "fallback": batch.fallback}, fh, indent=1)

        _RUN.clear()
        _RUN.update(active=True, queue=list(paths), total=len(paths), count=0,
                    written=0, failed=0, tmp=tmp, job=job_path, proc=None)
        if not _start_next():
            _end_batch(context)
            return ra.fail(self, context, "No file could be started.")
        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=1.0, persistent=True)
        ra.set_status(context, "Batch render started: %d file(s). Logs: %s" % (len(paths), tmp))
        return {'FINISHED'}


class STBG_OT_batch_cancel(Operator):
    """Stop the running file and cancel the rest of the batch"""
    bl_idname = "stbg_render.batch_cancel"
    bl_label = "Cancel Batch"

    @classmethod
    def poll(cls, context):
        return batch_running()

    def execute(self, context):
        cancel_batch(context)
        return {'FINISHED'}


class STBG_OT_open_folder(Operator):
    """Open a folder in the file explorer"""
    bl_idname = "stbg_render.open_folder"
    bl_label = "Open Folder"
    bl_options = {'INTERNAL'}

    path: StringProperty()

    def execute(self, context):
        if not self.path or not os.path.isdir(self.path):
            self.report({'ERROR'}, "The folder does not exist: %s" % self.path)
            return {'CANCELLED'}
        bpy.ops.wm.path_open(filepath=self.path)
        return {'FINISHED'}


# =============================================================================
# UI
# =============================================================================

class STBG_UL_batch(UIList):
    bl_idname = "STBG_UL_batch"

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        row = layout.row(align=True)
        row.prop(item, "use", text="")
        row.label(text=os.path.basename(item.filepath) or "(no file)",
                  icon=STATUS_ICONS.get(item.status, 'BLANK1'))


class STBG_PT_batch(Panel):
    bl_idname = "STBG_PT_batch"
    bl_label = "Batch Render"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "STBG_Render"   # replaced by the package __init__

    def draw(self, context):
        layout = self.layout
        prefs = ra.get_prefs(context)
        batch = getattr(prefs, "batch", None)
        if batch is None:
            layout.label(text="Add-on preferences are not available.", icon='ERROR')
            return
        running = batch_running()

        # ---- Files ------------------------------------------------------------
        col = layout.column()
        col.enabled = not running
        ra.ui_field(col, batch, "folder", "Folder")
        row = col.row(align=True)
        row.prop(batch, "pattern", text="")
        row.operator(STBG_OT_batch_add_folder.bl_idname, text="Add Folder",
                     icon='FILE_FOLDER')
        col.operator(STBG_OT_batch_add_files.bl_idname, text="Add Files...",
                     icon='FILE_BLEND')

        row = layout.row()
        row.template_list(STBG_UL_batch.bl_idname, "", batch, "items", batch, "index",
                          rows=5)
        side = row.column(align=True)
        for action, icon in (('REMOVE', 'REMOVE'), ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN')):
            side.operator(STBG_OT_batch_list_action.bl_idname, text="",
                          icon=icon).action = action
        side.separator()
        side.operator(STBG_OT_batch_list_action.bl_idname, text="",
                      icon='TRASH').action = 'CLEAR'
        side.operator(STBG_OT_batch_list_action.bl_idname, text="",
                      icon='LOOP_BACK').action = 'RESET'

        if 0 <= batch.index < len(batch.items):
            item = batch.items[batch.index]
            box = layout.box()
            ra.draw_wrapped(box, item.filepath, width=46)
            if item.message:
                ra.draw_wrapped(box, item.message,
                                icon=STATUS_ICONS.get(item.status, 'NONE'), width=46)

        # ---- Options ----------------------------------------------------------
        col = layout.column()
        col.enabled = not running
        col.row().prop(batch, "frames", expand=True)
        ra.ui_field(col, batch, "fallback", "Files without Render Automation model")

        out_dir = ra.abs_dir(prefs.output_folder)
        box = layout.box()
        box.label(text="Output (Render tab > 04 Output)")
        if out_dir:
            row = box.row(align=True)
            row.label(text=out_dir)
            row.operator(STBG_OT_open_folder.bl_idname, text="",
                         icon='FILE_FOLDER').path = out_dir
            ra.ui_note(box, "Files with a model: {model}{finish}_{YYMM}%s{camera}%s"
                       % (prefs.name_prefix, prefs.name_suffix))
        else:
            ra.ui_note(box, "No output folder set.", icon='ERROR')

        # ---- Run --------------------------------------------------------------
        if running:
            total = _RUN.get("total", 0) or 1
            done = total - len(_RUN.get("queue", [])) - (1 if _RUN.get("proc") else 0)
            layout.progress(factor=done / total, type='BAR',
                            text="File %d of %d" % (min(done + 1, total), total))
            ra.ui_action(layout, STBG_OT_batch_cancel.bl_idname, "Cancel Batch",
                         icon='CANCEL')
        else:
            count = sum(1 for item in batch.items if item.use)
            ra.ui_action(layout, STBG_OT_batch_start.bl_idname,
                         "Render %d File(s)" % count, icon='RENDER_ANIMATION',
                         enabled=count > 0, big=True)
            ra.ui_note(layout, "Each file renders in a background Blender. "
                               "You can keep working meanwhile.")


property_classes = (STBG_BatchItem, STBG_BatchSettings)
classes = (STBG_OT_batch_add_folder, STBG_OT_batch_add_files, STBG_OT_batch_list_action,
           STBG_OT_batch_start, STBG_OT_batch_cancel, STBG_OT_open_folder,
           STBG_UL_batch, STBG_PT_batch)


def register_properties():
    """Before Render Automation registers: its preferences hold the batch."""
    for cls in property_classes:
        bpy.utils.register_class(cls)
    ra.RA_AddonPreferences.__annotations__["batch"] = PointerProperty(type=STBG_BatchSettings)


def unregister_properties():
    for cls in reversed(property_classes):
        bpy.utils.unregister_class(cls)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    atexit.register(_kill_on_exit)


def unregister():
    cancel_batch()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    atexit.unregister(_kill_on_exit)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
