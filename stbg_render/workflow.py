# SPDX-License-Identifier: GPL-3.0-or-later
"""The work order of the sidebar (1.7).

Prepare (one scene file, top to bottom):
    01 Scene · 02 Import · 03 Materials · 04 Finish · 05 Cameras · 06 Hose
    07 Output · 08 Save, then Save & close (empty file for the batch).
Batch (empty file):
    01 Scenes · 02 Images · 03 Frames · 04 Materials in files · Render.
Settings: Global Parameters, preferences, Reset.

The steps are the panels of the tools, re-parented and renamed by the
package __init__ (PREPARE_STEPS, BATCH_STEPS). This module adds the panels
that are new (03 Materials in this file, 04 Finish group, Settings), the
value + tick shown at the right of every step header, and Save & close.
"""

import os

import bpy
from bpy.props import BoolProperty
from bpy.types import Operator, Panel

from . import gmrep
from . import render_automation as ra
from .common import SidebarPanel, get_prefs, ui_action, ui_note


# =============================================================================
# Step header: value on the right, tick when done
# =============================================================================

def _short(text, size=26):
    return text if len(text) <= size else "…" + text[-(size - 1):]


def v_scene(context):
    path = bpy.data.filepath
    return (os.path.basename(path) if path else "not saved"), bool(path)


def v_import(context):
    n = len(context.scene.ra_imported_models)
    return ("%d model%s" % (n, "" if n == 1 else "s")) if n else "none", n > 0


def v_materials(context):
    s = getattr(context.scene, "stbg_gmrep", None)
    if s is None:
        return "", False
    todo = sum(1 for m in s.local_materials if m.replacement and m.replacement != m.name)
    if todo:
        return "%d to replace" % todo, False
    if s.local_replaced:
        return "%d replaced" % s.local_replaced, True
    return "", False


def v_finish(context):
    mpa = getattr(context.scene, "stbg_mpa", None)
    if mpa is None:
        return "", False
    keyed = any(m.material and m.material.animation_data and
                m.material.animation_data.action for m in mpa.materials)
    n = len(mpa.ranges)
    text = ("%d range%s" % (n, "" if n == 1 else "s")) if n else ""
    return text, keyed


def v_cameras(context):
    scene = context.scene
    cams = [o for o in scene.objects if o.type == 'CAMERA']
    models = scene.ra_imported_models
    if not cams:
        return "no camera", False
    if scene.ra_per_camera_models:
        ok = bool(models) and all(
            (c.ra_render_model.strip() and models.get(c.ra_render_model.strip())) or
            (not c.ra_render_model.strip() and len(models) == 1) for c in cams)
    else:
        ok = len(models) == 1
    return "%d camera%s" % (len(cams), "" if len(cams) == 1 else "s"), ok


def v_hose(context):
    from .parabola_tube_generator import core
    obj = (bpy.data.objects.get(core.TUBE_NAME) or
           bpy.data.objects.get(core.TUBE_NAME + "_static"))
    if obj is None or obj.name not in context.scene.objects:
        return "", False
    mat = obj.active_material
    return (mat.name if mat else "no material"), True


def v_output(context):
    prefs = get_prefs(context)
    folder = ra.abs_dir(prefs.output_folder) if prefs else ""
    if not folder:
        return "not set", False
    return _short(os.path.basename(os.path.normpath(folder)) or folder), os.path.isdir(folder)


def v_save(context):
    path = bpy.data.filepath
    done = path.lower().endswith("_szene.blend") and not bpy.data.is_dirty
    return (_short(os.path.splitext(os.path.basename(path))[0]) if done else ""), done


def v_batch_scenes(context):
    batch = getattr(get_prefs(context), "batch", None)
    n = sum(1 for i in batch.items if i.use) if batch else 0
    return ("%d file%s" % (n, "" if n == 1 else "s")) if n else "none", False


def v_images(context):
    s = getattr(get_prefs(context), "export", None)
    if s is None or not s.enabled:
        return "off", False
    if 0 <= s.active_preset < len(s.presets):
        preset = s.presets[s.active_preset]
        return "%s · %d" % (preset.name, len(preset.outputs)), False
    return "", False


def v_frames(context):
    batch = getattr(get_prefs(context), "batch", None)
    if batch is None:
        return "", False
    return batch.bl_rna.properties["frames"].enum_items[batch.frames].name, False


def v_gmrep_files(context):
    s = getattr(context.scene, "stbg_gmrep", None)
    n = gmrep.mapped_count(s) if s else 0
    return ("%d mapped" % n) if n else "", False


def header_value(func):
    """draw_header_preset that shows the step value and a tick."""
    def draw_header_preset(self, context):
        try:
            text, done = func(context)
        except Exception:  # noqa: BLE001 - a header must never fail
            text, done = "", False
        row = self.layout.row(align=True)
        if text:
            sub = row.row(align=True)
            sub.active = False
            sub.label(text=text)
        row.label(text="", icon='CHECKMARK' if done else 'BLANK1')
    return draw_header_preset


# =============================================================================
# 03 Materials (this file) and 04 Finish
# =============================================================================

class STBG_PT_prep_materials(SidebarPanel, Panel):
    bl_idname = "STBG_PT_prep_materials"
    bl_label = "03   Materials"
    bl_parent_id = "RA_PT_main"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 3
    draw_header_preset = header_value(v_materials)

    def draw(self, context):
        layout = self.layout
        s = getattr(context.scene, "stbg_gmrep", None)
        if s is None:
            layout.label(text="GMRep could not be loaded.", icon='ERROR')
            return
        row = layout.row(align=True)
        row.prop(s, "library_path", text="")
        row.operator("stbg_render.gmrep_reload_library", text="", icon='FILE_REFRESH')
        if not s.library_path:
            ui_note(layout, "Pick the library file with the Steinberg materials.")

        row = layout.row()
        row.template_list("STBG_UL_gmrep_local", "", s, "local_materials", s,
                          "local_index", rows=4)
        row.column().operator("stbg_render.gmrep_scan_local", text="",
                              icon='FILE_REFRESH')
        if not s.local_materials:
            ui_action(layout, "stbg_render.gmrep_scan_local",
                      "Read Materials of This File", icon='MATERIAL')
            return
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator("stbg_render.gmrep_match_local", text="Auto-Match", icon='AUTO')
        row.operator("stbg_render.gmrep_replace_local", text="Replace", icon='PLAY')
        layout.prop(s, "import_mode", expand=True)
        ui_note(layout, "Only this file; Ctrl+Z undoes it. Many files: "
                        "Batch > 04 Materials in files.")


class STBG_PT_prep_finish(SidebarPanel, Panel):
    bl_idname = "STBG_PT_prep_finish"
    bl_label = "04   Finish"
    bl_parent_id = "RA_PT_main"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 4
    draw_header_preset = header_value(v_finish)

    def draw(self, context):
        # Finish check of the frame shown in the timeline (Render Automation),
        # then the Pass Index animation and UV rotation as sub-panels.
        ra.RA_PT_finish.draw(self, context)


# =============================================================================
# Save & close
# =============================================================================

def _show_batch_tab():
    try:
        bpy.context.window_manager.stbg_active_tab = 'BATCH'
    except Exception:  # noqa: BLE001 - only cosmetic
        pass
    return None


class STBG_OT_save_and_close(Operator):
    """Save the scene as '{model}_Szene.blend' (08 Save), then close it and start an empty file for the batch render"""
    bl_idname = "stbg_render.save_and_close"
    bl_label = "Save & Close"

    confirmed_overwrite: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        path, err = ra.scene_save_target(context, get_prefs(context))
        if err:
            self.report({'ERROR'}, err)
            return {'CANCELLED'}
        if os.path.exists(path):
            self.confirmed_overwrite = True
            return context.window_manager.invoke_props_dialog(self, width=460)
        return self.execute(context)

    def draw(self, context):
        path, _err = ra.scene_save_target(context, get_prefs(context))
        self.layout.label(text="This file already exists:", icon='ERROR')
        self.layout.label(text=os.path.basename(path or ""))
        self.layout.label(text="Click OK to overwrite it and close.")

    def execute(self, context):
        result = bpy.ops.render_automation.save_scene(
            'EXEC_DEFAULT', confirmed_overwrite=self.confirmed_overwrite)
        if 'FINISHED' not in result or bpy.data.is_dirty:
            return {'CANCELLED'}
        saved = bpy.data.filepath
        # Empty file, same window layout: ready for Batch.
        bpy.ops.wm.read_homefile(use_empty=True, load_ui=False)
        bpy.app.timers.register(_show_batch_tab, first_interval=0.1)
        self.report({'INFO'}, "Saved and closed: %s" % os.path.basename(saved))
        return {'FINISHED'}


class STBG_PT_prep_close(SidebarPanel, Panel):
    """The main button of Prepare, under 08 Save."""
    bl_idname = "STBG_PT_prep_close"
    bl_label = "Save & Close"
    bl_parent_id = "RA_PT_main"
    bl_options = {'HIDE_HEADER'}
    bl_order = 9

    def draw(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            return
        _path, err = ra.scene_save_target(context, prefs)
        ui_action(self.layout, STBG_OT_save_and_close.bl_idname, "Save & Close",
                  icon='FILE_TICK', enabled=err is None, big=True)


# =============================================================================
# Settings tab
# =============================================================================

class STBG_PT_settings_addon(SidebarPanel, Panel):
    bl_idname = "STBG_PT_settings_addon"
    bl_label = "Preferences"
    bl_order = 2

    def draw(self, context):
        layout = self.layout
        ui_note(layout, "Finish mapping, empty pairs, file names and folders are "
                        "saved in the add-on preferences.")
        ui_action(layout, ra.RA_OT_open_preferences.bl_idname,
                  "Open Preferences", icon='PREFERENCES')
        from . import reset
        ui_action(layout, reset.STBG_OT_reset_addon.bl_idname, "Reset STBG_Render",
                  icon='LOOP_BACK')


# Value + tick of the step panels of other modules (class name -> function),
# set by the package __init__ before registration.
STEP_VALUES = {
    "RA_PT_source": v_scene,
    "RA_PT_model": v_import,
    "RA_PT_cameras": v_cameras,
    "PTG_PT_main": v_hose,
    "RA_PT_output": v_output,
    "RA_PT_save": v_save,
    "STBG_PT_batch_scenes": v_batch_scenes,
    "STBG_PT_export": v_images,
    "STBG_PT_batch_frames": v_frames,
    "STBG_PT_gmrep_main": v_gmrep_files,
}

panels = (STBG_PT_prep_materials, STBG_PT_prep_finish, STBG_PT_prep_close)
settings_panels = (STBG_PT_settings_addon,)
classes = (STBG_OT_save_and_close,) + panels + settings_panels

_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()


def unregister():
    _unregister_classes()
