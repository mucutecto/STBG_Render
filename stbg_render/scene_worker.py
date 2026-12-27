# SPDX-License-Identifier: GPL-3.0-or-later
"""STBG scene worker (tab "Create").

Runs inside a background Blender started by the Create tab:

    blender -b <base scene.blend> --python scene_worker.py -- <job.json>

It is NOT imported by the add-on. It prints one line "STBG_RESULT:{json}"
that the add-on reads from the log.

  action "read":   the cameras and collections of the base scene.
  action "create": import the models of one scene (02 Import), set up and fit
                   the cameras (Camera Fit), save "[Set_]{name}_Szene.blend"
                   (08 Save, with the Global Parameters). The base scene file
                   itself is never written.
"""

import json
import os
import re
import sys
import traceback

import bpy

RESULT_TAG = "STBG_RESULT:"


def emit(**result):
    print(RESULT_TAG + json.dumps(result), flush=True)


def job_args():
    argv = sys.argv
    with open(argv[argv.index("--") + 1], encoding="utf-8") as fh:
        return json.load(fh)


def natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def read_base():
    scene = bpy.context.scene
    cameras = sorted((o.name for o in scene.objects if o.type == 'CAMERA'), key=natural_key)
    collections = sorted({c.name for c in scene.collection.children_recursive},
                         key=str.lower)
    emit(kind='READ', cameras=cameras, collections=collections, scene=scene.name)


def load_addon(addon_id):
    import addon_utils
    prefs = bpy.context.preferences
    prefs.use_preferences_save = False   # never touch the user's preferences
    if addon_id not in prefs.addons.keys():
        addon_utils.enable(addon_id, default_set=True)
    ra = sys.modules.get(addon_id + ".render_automation")
    cf = sys.modules.get(addon_id + ".camera_fit")
    addon = prefs.addons.get(addon_id)
    if ra is None or cf is None or addon is None:
        raise RuntimeError("The add-on '%s' could not be loaded in the background "
                           "Blender." % addon_id)
    return ra, cf, addon.preferences


def set_values(group, values):
    for key, value in (values or {}).items():
        try:
            setattr(group, key, value)
        except (AttributeError, TypeError, ValueError):
            pass


def apply_settings(prefs, settings):
    """The settings of the session that started the job."""
    prefs.source_mode = 'OPEN'
    for key in ("reuse_materials", "match_rotation", "save_folder", "output_folder"):
        setattr(prefs, key, settings[key])
    prefs.empty_pairs.clear()
    for b_name, t_name in settings["empty_pairs"]:
        item = prefs.empty_pairs.add()
        item.b_name, item.t_name = b_name, t_name
    for key, values in settings.get("groups", {}).items():
        group = getattr(prefs, key, None)
        if group is not None:
            set_values(group, values)
    if "use_stbg_settings" in settings:
        prefs.use_stbg_settings = settings["use_stbg_settings"]


def import_model(ra, prefs, path):
    prefs.model_folder = os.path.dirname(path)
    prefs.model_file = os.path.basename(path)
    try:
        result = bpy.ops.render_automation.import_model()
    except RuntimeError as exc:
        return str(exc).replace("Error: ", "").strip()
    if 'FINISHED' not in result:
        return bpy.context.window_manager.ra_status or "The model was not imported."
    return None


def overlapping(scene):
    """Models that ended at the same place (same '_T' empty)."""
    seen, notes = {}, []
    for entry in scene.ra_imported_models:
        if entry.root is None:
            continue
        key = tuple(round(v, 4) for v in entry.root.matrix_world.translation)
        if key in seen:
            notes.append("'%s' and '%s' are at the same place (same '_T' empty)."
                         % (seen[key], entry.name))
        seen[key] = entry.name
    return notes


def create(job):
    ra, cf, prefs = load_addon(job["addon_id"])
    apply_settings(prefs, job["settings"])
    # Cameras are fitted below, once every model is in the scene.
    prefs.camera_fit.auto_fit = False
    context = bpy.context
    scene = context.scene
    names = {c.name for c in scene.collection.children_recursive}
    if job["collection"] not in names:
        raise RuntimeError("The base scene has no collection '%s'." % job["collection"])
    scene.ra_collection = job["collection"]

    # A base scene may remember models whose objects are gone: forget them,
    # they would count as imported models ('Set_' names, camera choices).
    notes = []
    models = scene.ra_imported_models
    for i in reversed(range(len(models))):
        root = models[i].root
        if root is None or scene.objects.get(root.name) is None:
            models.remove(i)
    if len(models):
        notes.append("The base scene already holds the model(s) %s."
                     % ", ".join(m.name for m in models))

    stems = []
    for path in job["models"]:
        error = import_model(ra, prefs, path)
        if error:
            raise RuntimeError("%s: %s" % (os.path.basename(path), error))
        stems.append(os.path.splitext(os.path.basename(path))[0])
    notes += overlapping(scene)

    cameras = cf.scene_cameras(scene)
    if job["mode"] == 'MONO':
        # Every camera renders the one model; each keeps its fit mode.
        scene.ra_per_camera_models = False
        for cam in cameras:
            cam.stbg_fit_group = False
            cam.ra_render_model = ""
            cam.ra_render_name = ""
        name = stems[0]
    else:
        scene.ra_per_camera_models = True
        set_name = job.get("set_name", "").strip()
        rows = {row["camera"]: row for row in job["cameras"]}
        for cam in cameras:
            row = rows.get(cam.name)
            if row is None:
                notes.append("Camera '%s' is new in the base scene: it renders '%s'."
                             % (cam.name, stems[0]))
                row = {"group": True, "model": "", "mode": 'FIT'}
            model = row["model"] if row["model"] in stems else stems[0]
            cam.ra_render_model = model
            cam.stbg_fit_group = bool(row["group"])
            cam.stbg_fit_mode = row["mode"]
            # A camera that shows the whole group gets the set name in its
            # file names (the finish still comes from its model).
            cam.ra_render_name = set_name if row["group"] else ""
        name = set_name or stems[-1]

    fitted, errors = cf.fit_cameras(context, cameras)
    scene.ra_model_name = name

    path, err = ra.scene_save_target(context, prefs)
    if err:
        raise RuntimeError(err)
    if os.path.exists(path) and not job["overwrite"]:
        emit(kind='SKIPPED', path=path, errors=[],
             message="Exists already (Overwrite is off): %s" % os.path.basename(path))
        return
    result = bpy.ops.render_automation.save_scene(confirmed_overwrite=True)
    if 'FINISHED' not in result:
        raise RuntimeError(context.window_manager.ra_status or "The scene was not saved.")
    emit(kind='DONE', path=path, errors=errors + notes,
         message="%s: %d model(s), %d camera(s) fitted." % (
             os.path.basename(path), len(stems), fitted))


def main():
    job = job_args()
    if job["action"] == "read":
        read_base()
    else:
        create(job)


try:
    main()
except Exception as exc:  # Always report something the add-on can read.
    traceback.print_exc()
    emit(kind='ERROR', path="", errors=[str(exc)], message=str(exc))
