# SPDX-License-Identifier: GPL-3.0-or-later
"""Reset button of the tab bar: the settings changed while working in the
sidebar go back to their defaults, optionally also the add-on data of the
open scene. The settings of the preferences page (finish mapping, empty
pairs, file names, folders) are kept: they change only there."""

import bpy
from bpy.props import BoolProperty
from bpy.types import Operator

from . import batch_render, export_presets, gmrep, master_switch
from . import render_automation as ra
from .common import get_prefs, mark_prefs_dirty, reset_group


def reset_preferences(prefs, context):
    """Sidebar settings (source, import options, batch list, export presets,
    global parameters, settings switch) as after a fresh install. The
    preferences page is kept (ra.PREFERENCES_PAGE_KEYS)."""
    reset_group(prefs, keep=("bl_idname",) + ra.PREFERENCES_PAGE_KEYS)
    export_presets.add_default_preset(prefs.export)
    prefs.export.active_preset = 0
    try:
        # Settings switch back on: Ctrl+F12 with automatic names, green lines.
        master_switch.apply_state(context, True, scene=False)
    except Exception as exc:  # noqa: BLE001 - only cosmetic
        print("STBG_Render: overlay colour:", exc)
    mark_prefs_dirty(None, context)


def clear_scene(scene):
    """Forget the add-on data stored in the scene (also the GMRep file and
    material lists). Objects, materials, keyframes and the hose mesh stay as
    they are."""
    scene.ra_imported_models.clear()
    scene.ra_imported_root = None
    for key in ("ra_model_name", "ra_per_camera_models", "ra_source_scene_path",
                "ra_collection"):
        scene.property_unset(key)
    for obj in scene.objects:
        if "ra_model" in obj:
            del obj["ra_model"]   # Otherwise 'Refresh' would list it again.
        if obj.type == 'CAMERA':
            obj.ra_render_model = ""
            obj.ra_render_name = ""
    for key in ("stbg_mpa", "parabola_tube", "stbg_gmrep"):
        group = getattr(scene, key, None)
        if group is not None:
            reset_group(group)


class STBG_OT_reset_addon(Operator):
    """Reset STBG_Render: the sidebar settings back to their defaults (batch list, export presets, global parameters). Finish mapping, empty pairs, names and folders in the Preferences are kept"""
    bl_idname = "stbg_render.reset_addon"
    bl_label = "Reset STBG_Render"
    bl_options = {'REGISTER'}

    scene_data: BoolProperty(
        name="Also clear this scene's add-on data",
        description="Imported-model list, model name, camera models, index ranges, hose "
                    "settings and the GMRep file list of the open scene. Objects, materials "
                    "and keyframes stay",
        default=False)

    @classmethod
    def poll(cls, context):
        if ra.render_job_running() or batch_render.batch_running():
            cls.poll_message_set("Wait until the render or batch has finished")
            return False
        if gmrep.gmrep_running(context):
            cls.poll_message_set("Wait until GMRep has finished replacing materials")
            return False
        if export_presets.crops_running():
            cls.poll_message_set("Wait until the export crops are written")
            return False
        return True

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=520)

    def draw(self, context):
        layout = self.layout
        layout.label(text="The sidebar settings go back to their defaults:", icon='ERROR')
        col = layout.column(align=True)
        col.label(text="source and import options, batch list, export presets,")
        col.label(text="global parameters and the settings switch.")
        layout.label(text="Kept: finish mapping, empty pairs, names and folders "
                          "(Preferences).", icon='CHECKMARK')
        layout.prop(self, "scene_data")
        layout.label(text="This cannot be undone.")

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            self.report({'ERROR'}, "STBG_Render preferences are not available")
            return {'CANCELLED'}
        reset_preferences(prefs, context)
        message = ("STBG_Render reset: the sidebar settings are back to their defaults; "
                   "the preferences (finish mapping, pairs, names, folders) are kept.")
        if self.scene_data:
            clear_scene(context.scene)
            message += f" Add-on data of scene '{context.scene.name}' cleared."
        ra.set_status(context, message)
        self.report({'INFO'}, message)
        return {'FINISHED'}


classes = (STBG_OT_reset_addon,)
