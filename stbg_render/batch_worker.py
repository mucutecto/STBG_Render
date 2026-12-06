# SPDX-License-Identifier: GPL-3.0-or-later
"""STBG_Render batch worker.

Runs inside a background Blender started by the Batch tab:

    blender -b <file.blend> --python batch_worker.py -- <job.json>

It is NOT imported by the add-on. It renders the opened file and prints one
line "STBG_RESULT:{json}" that the add-on reads from the log.

* Files prepared with Render Automation (imported models) are rendered with
  Render Automation itself, so the output folder and the file names follow
  exactly the same structure as a manual render.
* Other files follow the chosen fallback (skip, the file's own output
  settings, or the output folder with "{file}_{camera}_{frame}").
"""

import json
import os
import sys
import traceback

import bpy

RESULT_TAG = "STBG_RESULT:"


def emit(**result):
    print(RESULT_TAG + json.dumps(result), flush=True)


def job_args():
    argv = sys.argv
    if "--" not in argv:
        raise RuntimeError("No job file given.")
    with open(argv[argv.index("--") + 1], encoding="utf-8") as fh:
        return json.load(fh)


def load_render_automation(addon_id):
    """Return (module, preferences) of the add-on's Render Automation part."""
    import addon_utils

    prefs = bpy.context.preferences
    # Never write the settings below into the user's preferences.
    prefs.use_preferences_save = False
    if addon_id not in prefs.addons.keys():
        addon_utils.enable(addon_id, default_set=True)
    module = sys.modules.get(addon_id + ".render_automation")
    addon = prefs.addons.get(addon_id)
    if module is None or addon is None:
        raise RuntimeError("The add-on '%s' could not be loaded in the background "
                           "Blender." % addon_id)
    return module, addon.preferences


def apply_settings(ra_prefs, settings):
    """Use the settings of the session that started the batch (they may not
    be saved in the user preferences yet)."""
    for key in ("output_folder", "name_prefix", "name_suffix", "overwrite",
                "finish_material", "index_source"):
        setattr(ra_prefs, key, settings[key])
    ra_prefs.finish_map.clear()
    for index, suffix in settings["finish_map"]:
        entry = ra_prefs.finish_map.add()
        entry.index = index
        entry.suffix = suffix
    ra_prefs.auto_naming = False


def apply_export(ra, settings):
    """Export presets of the session that started the batch."""
    if "export" in settings and hasattr(ra, "AFTER_WRITE"):
        ra.AFTER_WRITE["override"] = settings["export"] or {}


def frames_of(scene, mode):
    if mode == 'RANGE':
        return list(range(scene.frame_start, scene.frame_end + 1, max(1, scene.frame_step)))
    return [scene.frame_current]


def render_with_ra(ra, scene, mode):
    """Render Automation render (same names as the manual render)."""
    errors = []
    try:
        result = bpy.ops.render_automation.render(mode=mode)
        if 'FINISHED' not in result:
            errors.append(bpy.context.window_manager.ra_status
                          or "Render Automation did not render.")
    except RuntimeError as exc:
        errors.append(str(exc).replace("Error: ", "").strip())
    job = ra._JOB
    written = list(job.get("written", [])) if job.get("plan") else []
    errors.extend(job.get("errors", []) if job.get("plan") else [])
    note = job.get("export_note") if job.get("plan") else None
    if note and "Problems" in note:
        errors.append(note)
    return written, errors


def render_file_settings(scene, mode):
    """Plain Blender render with the output settings saved in the file."""
    frames = frames_of(scene, mode)
    if mode == 'RANGE':
        bpy.ops.render.render(animation=True)
    else:
        bpy.ops.render.render(write_still=True)
    written = [scene.render.frame_path(frame=f) for f in frames]
    written = [p for p in written if os.path.isfile(p)]
    errors = [] if written else ["No file found at the file's output path."]
    return written, errors


def render_to_folder(ra, scene, mode, out_dir, overwrite):
    """Render every frame to "{file}_{camera}_{frame}" in the output folder."""
    if not out_dir:
        return [], ["No output folder is set."]
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(bpy.data.filepath))[0]
    ext = scene.render.file_extension
    written, errors = [], []
    for frame in frames_of(scene, mode):
        scene.frame_set(frame)
        camera = ra.camera_for_frame(scene, frame)
        if camera is None:
            errors.append("Frame %d: no camera." % frame)
            continue
        scene.camera = camera
        bpy.ops.render.render()
        path = ra.unique_path(os.path.join(
            out_dir, "%s_%s_%04d%s" % (stem, camera.name, frame, ext)), overwrite)
        try:
            bpy.data.images["Render Result"].save_render(filepath=path, scene=scene)
            written.append(path)
        except (RuntimeError, KeyError) as exc:
            errors.append("Frame %d: %s" % (frame, exc))
    return written, errors


def main():
    job = job_args()
    ra, ra_prefs = load_render_automation(job["addon_id"])
    apply_settings(ra_prefs, job["settings"])
    apply_export(ra, job["settings"])
    scene = bpy.context.scene
    mode = job["frames"]

    if ra.scene_has_models(scene):
        written, errors = render_with_ra(ra, scene, mode)
        kind = 'RA'
    elif job["fallback"] == 'SKIP':
        emit(kind='SKIPPED', written=[], errors=[],
             message="No Render Automation model in this file; skipped.")
        return
    elif job["fallback"] == 'FILE_SETTINGS':
        written, errors = render_file_settings(scene, mode)
        kind = 'FILE'
    else:
        written, errors = render_to_folder(ra, scene, mode,
                                           job["settings"]["output_folder"],
                                           job["settings"]["overwrite"])
        kind = 'FOLDER'
    emit(kind=kind, written=written, errors=errors, message="")


try:
    main()
except Exception as exc:  # Always report something the add-on can read.
    traceback.print_exc()
    emit(kind='ERROR', written=[], errors=[str(exc)], message="")
