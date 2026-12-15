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
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, IntProperty,
                       StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import render_automation as ra
from .common import (SidebarPanel, STBG_OT_open_folder, draw_wrapped, edit_list,
                     list_buttons, mark_prefs_dirty, prefs_group, redraw, ui_action,
                     ui_field, ui_note)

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


PREFS_KEY = "batch"


def get_batch(context=None):
    return prefs_group(PREFS_KEY, context)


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
                    file_started=time.time(), file=_new_file_progress())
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


PLAN_TAG = "STBG_PLAN:"
FRAME_TAG = "STBG_FRAME:"
STATS_TAG = "STBG_STATS:"
_SAMPLE = re.compile(r"Sample (\d+)\s*/\s*(\d+)|Rendering (\d+)\s*/\s*(\d+) samples")
_REMAINING = re.compile(r"Remaining:\s*([0-9:.]+)")


def _seconds(text):
    """'01:02.5' or '1:01:02.5' -> seconds."""
    try:
        total = 0.0
        for part in text.split(":"):
            total = total * 60 + float(part)
        return total
    except ValueError:
        return None


def clock(seconds):
    """Seconds as h:mm:ss (or m:ss under an hour)."""
    seconds = max(0, int(round(seconds or 0)))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def _new_file_progress():
    return {"frames": 0, "done": 0, "frame": None, "frame_started": None,
            "samples": None, "remaining": None, "pos": 0, "rest": ""}


def _read_progress():
    """Read what the worker wrote since the last call and update _RUN['file']."""
    fp = _RUN.get("file")
    log_path = _RUN.get("log_path")
    if fp is None or not log_path:
        return
    try:
        with open(log_path, "rb") as fh:
            fh.seek(fp["pos"])
            data = fh.read()
            fp["pos"] = fh.tell()
    except OSError:
        return
    text = fp["rest"] + data.decode("utf-8", "replace")
    lines = re.split(r"[\r\n]", text)
    fp["rest"] = lines.pop()  # incomplete last line
    for line in lines:
        if line.startswith(PLAN_TAG):
            try:
                fp["frames"] = int(json.loads(line[len(PLAN_TAG):]).get("frames", 0))
            except ValueError:
                pass
        elif line.startswith(FRAME_TAG):
            try:
                info = json.loads(line[len(FRAME_TAG):])
            except ValueError:
                continue
            if info.get("event") == "start":
                fp.update(frame=info.get("frame"), frame_started=time.time(),
                          samples=None, remaining=None)
            elif info.get("event") == "done":
                fp["done"] += 1
                _RUN["frame_times"].append(float(info.get("seconds", 0.0)))
                fp.update(frame_started=None, samples=None, remaining=None)
        elif line.startswith(STATS_TAG) or line.startswith("Fra:"):
            match = _SAMPLE.search(line)
            if match:
                a, b = (match.group(1), match.group(2)) if match.group(1) else \
                    (match.group(3), match.group(4))
                if int(b) > 0:
                    fp["samples"] = (int(a), int(b))
            match = _REMAINING.search(line)
            if match:
                fp["remaining"] = _seconds(match.group(1))


def progress():
    """Numbers for the progress display of the running batch, or None."""
    if not _RUN.get("active"):
        return None
    now = time.time()
    fp = _RUN.get("file") or _new_file_progress()
    times = _RUN.get("frame_times", [])
    average = sum(times) / len(times) if times else None

    # Share of the frame that is rendering now.
    part = 0.0
    if fp["frame_started"] is not None:
        if fp["samples"]:
            part = fp["samples"][0] / fp["samples"][1]
        elif average:
            part = min(0.95, (now - fp["frame_started"]) / average)
    file_frames = max(fp["frames"], fp["done"])

    # Frames still to come: this file, plus queued files estimated with the
    # average number of frames per file seen so far.
    counts = _RUN.get("file_frames", []) + ([file_frames] if file_frames else [])
    per_file = sum(counts) / len(counts) if counts else None
    queued = len(_RUN.get("queue", []))
    frames_done = _RUN.get("frames_done", 0) + fp["done"]
    # Until the worker has said how many frames this file has, count the
    # average of the files before it.
    this_file = file_frames or per_file or 0
    total_frames = (_RUN.get("frames_done", 0) + this_file
                    + (queued * per_file if per_file else 0))
    exact = queued == 0 and bool(file_frames)

    remaining = None
    if average is not None or fp["remaining"] is not None:
        left_in_frame = 0.0
        if fp["frame_started"] is not None:
            if fp["remaining"] is not None:
                left_in_frame = fp["remaining"]
            elif average:
                left_in_frame = max(0.0, average - (now - fp["frame_started"]))
        frame_time = average or ((now - fp["frame_started"]) + left_in_frame
                                 if fp["frame_started"] else 0.0)
        frames_after = max(0, this_file - fp["done"]
                           - (1 if fp["frame_started"] is not None else 0))
        later = queued * (per_file or 1) * frame_time
        overhead = _RUN.get("overhead", [])
        later += queued * (sum(overhead) / len(overhead) if overhead else 0.0)
        remaining = left_in_frame + frames_after * frame_time + later

    total = _RUN.get("total", 0) or 1
    file_index = total - queued
    return {
        "file_index": min(file_index, total), "files": total,
        "file_name": os.path.basename(_RUN.get("path") or ""),
        "file_frames": file_frames, "file_done": fp["done"],
        "frame": fp["frame"], "frame_running": fp["frame_started"] is not None,
        "frame_elapsed": (now - fp["frame_started"]) if fp["frame_started"] else 0.0,
        "samples": fp["samples"], "part": part,
        "frames_done": frames_done, "total_frames": total_frames, "exact": exact,
        "factor": min(1.0, (frames_done + part) / total_frames) if total_frames else 0.0,
        "elapsed": now - _RUN.get("started", now),
        "remaining": remaining, "average": average,
        "last": times[-1] if times else None,
    }


def _finish_current(cancelled=False):
    proc, path = _RUN.get("proc"), _RUN.get("path")
    if proc is None:
        return
    _RUN["log"].close()
    _read_progress()
    fp = _RUN.get("file") or _new_file_progress()
    _RUN["frames_done"] = _RUN.get("frames_done", 0) + fp["done"]
    if fp["done"]:
        _RUN["file_frames"].append(max(fp["frames"], fp["done"]))
        frames_time = sum(_RUN["frame_times"][-fp["done"]:])
        _RUN["overhead"].append(max(0.0, time.time() - _RUN["file_started"] - frames_time))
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
    _RUN.update(proc=None, log=None, path=None, file=None)


def _end_batch(context=None, cancelled=False):
    _RUN["active"] = False
    total = _RUN.get("total", 0)
    message = "Batch %s: %d file(s), %d render(s) saved, %d failed, in %s." % (
        "cancelled" if cancelled else "finished", total, _RUN.get("written", 0),
        _RUN.get("failed", 0), clock(time.time() - _RUN.get("started", time.time())))
    try:
        ra.set_status(context or bpy.context, message, is_error=_RUN.get("failed", 0) > 0)
    except Exception:
        pass
    print("STBG_Render:", message)


def _tick():
    """Timer: watch the running process and start the next file."""
    try:
        if not _RUN.get("active"):
            return None
        proc = _RUN.get("proc")
        if proc is not None and proc.poll() is None:
            batch = get_batch()
            item = _item_by_path(batch, _RUN["path"]) if batch else None
            _read_progress()
            if item:
                info = progress()
                text = "Rendering for %s" % clock(time.time() - _RUN["file_started"])
                if info and info["frame"] is not None:
                    text += "  ·  frame %s (%d of %d)" % (
                        info["frame"], info["file_done"] + 1, info["file_frames"] or 1)
                item.message = text
            redraw('VIEW_3D')
            return 1.0
        _finish_current()
        if not _start_next():
            _end_batch()
            redraw('VIEW_3D')
            return None
        redraw('VIEW_3D')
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
        mark_prefs_dirty(context=context)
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
        mark_prefs_dirty(context=context)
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
        if self.action == 'RESET':
            for item in batch.items:
                item.status, item.message = 'NONE', ""
        else:
            edit_list(batch, "items", "index", self.action)
        mark_prefs_dirty(context=context)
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
            return ra.fail(self, context, "Set the output folder in Prepare > "
                                          "07 Output first.")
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
                    written=0, failed=0, tmp=tmp, job=job_path, proc=None,
                    started=time.time(), frames_done=0, frame_times=[],
                    file_frames=[], overhead=[], file=None)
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


class STBG_PT_batch(SidebarPanel, Panel):
    bl_idname = "STBG_PT_batch"
    bl_label = "Batch · empty file"

    def draw(self, context):
        layout = self.layout
        batch = get_batch(context)
        if batch is None:
            layout.label(text="Add-on preferences are not available.", icon='ERROR')
            return
        count = sum(1 for item in batch.items if item.use)
        state = "Rendering" if batch_running() else "Ready"
        layout.label(text="%s  ·  %d scene(s)" % (state, count),
                     icon='RENDER_ANIMATION' if batch_running() else 'DOT')
        if batch_running():
            # Progress at the top, so it is visible without scrolling.
            draw_progress(layout, progress())
            ui_action(layout, STBG_OT_batch_cancel.bl_idname, "Cancel Batch",
                      icon='CANCEL')
            return
        if bpy.data.is_dirty or bpy.data.filepath:
            ui_note(layout, "Tip: render from an empty file (File > New), so "
                            "Blender has its memory for the background renders.")


class STBG_PT_batch_scenes(SidebarPanel, Panel):
    bl_idname = "STBG_PT_batch_scenes"
    bl_label = "01   Scenes"
    bl_parent_id = "STBG_PT_batch"
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        batch = get_batch(context)
        if batch is None:
            return
        col = layout.column()
        col.enabled = not batch_running()
        ui_field(col, batch, "folder", "Folder")
        row = col.row(align=True)
        row.prop(batch, "pattern", text="")
        row.operator(STBG_OT_batch_add_folder.bl_idname, text="Add Folder",
                     icon='FILE_FOLDER')
        col.operator(STBG_OT_batch_add_files.bl_idname, text="Add Files...",
                     icon='FILE_BLEND')

        row = layout.row()
        row.template_list(STBG_UL_batch.bl_idname, "", batch, "items", batch, "index",
                          rows=5)
        list_buttons(row, STBG_OT_batch_list_action.bl_idname,
                     (('REMOVE', 'REMOVE'), ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN'), None,
                      ('CLEAR', 'TRASH'), ('RESET', 'LOOP_BACK')))

        if 0 <= batch.index < len(batch.items):
            item = batch.items[batch.index]
            box = layout.box()
            draw_wrapped(box, item.filepath, width=46)
            if item.message:
                draw_wrapped(box, item.message,
                                icon=STATUS_ICONS.get(item.status, 'NONE'), width=46)


class STBG_PT_batch_frames(SidebarPanel, Panel):
    bl_idname = "STBG_PT_batch_frames"
    bl_label = "03   Frames"
    bl_parent_id = "STBG_PT_batch"
    bl_order = 3

    def draw(self, context):
        layout = self.layout
        prefs = ra.get_prefs(context)
        batch = get_batch(context)
        if batch is None:
            return
        col = layout.column()
        col.enabled = not batch_running()
        col.row().prop(batch, "frames", expand=True)
        ui_field(col, batch, "fallback", "Files without Render Automation model")

        out_dir = ra.abs_dir(prefs.output_folder)
        box = layout.box()
        box.label(text="Output (Prepare > 07 Output)")
        if out_dir:
            row = box.row(align=True)
            row.label(text=out_dir)
            row.operator(STBG_OT_open_folder.bl_idname, text="",
                         icon='FILE_FOLDER').path = out_dir
            ui_note(box, "Files with a model: {model}{finish}_{YYMM}%s{camera}%s"
                       % (prefs.name_prefix, prefs.name_suffix))
        else:
            ui_note(box, "No output folder set.", icon='ERROR')


def draw_progress(layout, info):
    """Total progress, the file and frame rendering now, and the times."""
    if info is None:
        return
    box = layout.box()
    col = box.column(align=True)
    approx = "" if info["exact"] else "≈ "
    col.label(text="Total", icon='RENDER_ANIMATION')
    col.progress(factor=info["factor"], type='BAR',
                 text="%d%%  ·  %d of %s%d frames" % (
                     round(info["factor"] * 100), info["frames_done"], approx,
                     round(info["total_frames"])))

    col = box.column(align=True)
    col.label(text="File %d of %d:  %s" % (info["file_index"], info["files"],
                                          info["file_name"]), icon='FILE_BLEND')
    if info["frame"] is None:
        col.label(text="Opening the file…", icon='TIME')
    else:
        text = "Frame %s  ·  %d of %d" % (info["frame"], info["file_done"] +
                                         (1 if info["frame_running"] else 0),
                                         info["file_frames"] or 1)
        if info["samples"]:
            text += "  ·  sample %d/%d" % info["samples"]
        col.progress(factor=info["part"] if info["frame_running"] else 1.0,
                     type='BAR', text=text)

    grid = box.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
    grid.label(text="Elapsed")
    grid.label(text=clock(info["elapsed"]))
    grid.label(text="Remaining")
    if info["remaining"] is None:
        grid.label(text="after the first frame")
    else:
        grid.label(text=approx + clock(info["remaining"]))
    if info["remaining"] is not None:
        grid.label(text="Done at")
        grid.label(text=approx + datetime.fromtimestamp(
            time.time() + info["remaining"]).strftime("%H:%M"))
    grid.label(text="This frame")
    grid.label(text=clock(info["frame_elapsed"]) if info["frame_running"] else "–")
    if info["average"] is not None:
        grid.label(text="Per frame")
        grid.label(text="%s  (last %s)" % (clock(info["average"]), clock(info["last"])))


class STBG_PT_batch_run(SidebarPanel, Panel):
    bl_idname = "STBG_PT_batch_run"
    bl_label = "Render"
    bl_parent_id = "STBG_PT_batch"
    bl_options = {'HIDE_HEADER'}
    bl_order = 9

    def draw(self, context):
        layout = self.layout
        batch = get_batch(context)
        if batch is None:
            return
        if batch_running():
            ui_action(layout, STBG_OT_batch_cancel.bl_idname, "Cancel Batch",
                         icon='CANCEL', big=True)
        else:
            count = sum(1 for item in batch.items if item.use)
            ui_action(layout, STBG_OT_batch_start.bl_idname,
                         "Render %d Scene(s)" % count, icon='RENDER_ANIMATION',
                         enabled=count > 0, big=True)
            ui_note(layout, "Each file renders in a background Blender. "
                               "You can keep working meanwhile.")


# Settings group stored in the preferences (the last class is the group).
property_classes = (STBG_BatchItem, STBG_BatchSettings)
classes = (STBG_OT_batch_add_folder, STBG_OT_batch_add_files, STBG_OT_batch_list_action,
           STBG_OT_batch_start, STBG_OT_batch_cancel, STBG_UL_batch, STBG_PT_batch,
           STBG_PT_batch_scenes, STBG_PT_batch_frames, STBG_PT_batch_run)
_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()
    atexit.register(_kill_on_exit)


def unregister():
    cancel_batch()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    atexit.unregister(_kill_on_exit)
    _unregister_classes()
