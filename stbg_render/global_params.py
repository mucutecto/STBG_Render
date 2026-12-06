# SPDX-License-Identifier: GPL-3.0-or-later
"""Global Parameters tab: one set of output, colour and camera settings that
every scene file gets.

Applied automatically by Render > Save Scene As (before the file is written)
and on demand with "Apply to This Scene":

  * Output     - resolution 4550 x 4550 px at 100 %, PNG 16 bit, compression
                 15 %, pixel density 300 pixels/inch.
  * Colour     - View ACES 2.0, Look None.
  * Cameras    - every camera shows Safe Areas and Center-Cut Safe Areas with
                 the margins below; the safe-area lines are drawn green
                 (theme colour "View Overlay") and viewport overlays are on.

The values live in the add-on preferences (STBG_Render > Preferences), so
they are the same in every file.
"""

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)
from bpy.types import Operator, Panel, PropertyGroup

from . import render_automation as ra

GREEN = (0.0, 1.0, 0.0)


def _dirty(self, context):
    ra.mark_prefs_dirty(self, context)


def _margin(name, default):
    return FloatProperty(name=name, min=0.0, max=1.0, default=default, precision=3,
                         subtype='FACTOR', update=_dirty)


class STBG_GlobalSettings(PropertyGroup):
    auto_apply: BoolProperty(
        name="Apply When Saving the Scene",
        description="Render > Save Scene As applies these parameters before the "
                    "_Szene file is written",
        default=True, update=_dirty)

    # --- Output ---------------------------------------------------------------
    resolution_x: IntProperty(name="Resolution X", min=4, default=4550,
                              subtype='PIXEL', update=_dirty)
    resolution_y: IntProperty(name="Y", min=4, default=4550,
                              subtype='PIXEL', update=_dirty)
    color_depth: EnumProperty(
        name="Color Depth", items=(('8', "8 bit", ""), ('16', "16 bit", "")),
        default='16', update=_dirty)
    compression: IntProperty(name="Compression", min=0, max=100, default=15,
                             subtype='PERCENTAGE', update=_dirty)
    ppi: FloatProperty(name="Pixel Density", description="Pixels per inch",
                       min=1.0, default=300.0, precision=0, update=_dirty)

    # --- Colour management ----------------------------------------------------
    view_transform: StringProperty(name="View", default="ACES 2.0", update=_dirty)
    look: StringProperty(name="Look", default="None", update=_dirty)

    # --- Safe areas -----------------------------------------------------------
    title_x: _margin("Title Safe Margins X", 0.22)
    title_y: _margin("Y", 0.22)
    action_x: _margin("Action Safe Margins X", 0.44)
    action_y: _margin("Y", 0.0)
    center_title_x: _margin("Center Title Safe Margins X", 0.44)
    center_title_y: _margin("Y", 0.44)
    center_action_x: _margin("Center Action Safe Margins X", 0.0)
    center_action_y: _margin("Y", 0.44)
    line_color: FloatVectorProperty(
        name="Line Color",
        description="Colour of the camera frame and safe-area lines in the viewport "
                    "(theme colour View Overlay, stored in the Preferences)",
        subtype='COLOR', size=3, min=0.0, max=1.0, default=GREEN, update=_dirty)


def get_settings(context=None):
    prefs = ra.get_prefs(context)
    return getattr(prefs, "global_params", None) if prefs else None


def apply_theme_and_overlays(settings, context=None):
    """Green safe-area lines and overlays on in every 3D viewport."""
    context = context or bpy.context
    theme = context.preferences.themes[0].view_3d
    if tuple(round(c, 4) for c in theme.view_overlay) != tuple(
            round(c, 4) for c in settings.line_color):
        theme.view_overlay = settings.line_color
        ra.mark_prefs_dirty(None, context)
    wm = context.window_manager
    for window in getattr(wm, "windows", ()):
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.overlay.show_overlays = True
            area.tag_redraw()


def apply_global(scene, settings, context=None):
    """Write the global parameters into the scene. Returns a list of warnings."""
    warnings = []
    r = scene.render
    r.resolution_x = settings.resolution_x
    r.resolution_y = settings.resolution_y
    r.resolution_percentage = 100
    image = r.image_settings
    image.file_format = 'PNG'
    image.color_depth = settings.color_depth
    image.compression = settings.compression
    # Pixel density in pixels per inch: base 1 inch = 0.0254 m.
    r.ppm_base = 0.0254
    r.ppm_factor = settings.ppi

    view = scene.view_settings
    try:
        view.view_transform = settings.view_transform
    except TypeError:
        warnings.append(f"View '{settings.view_transform}' is not available in this "
                        f"Blender version")
    try:
        view.look = settings.look
    except TypeError:
        warnings.append(f"Look '{settings.look}' is not available for "
                        f"{view.view_transform}")

    safe = scene.safe_areas
    safe.title = (settings.title_x, settings.title_y)
    safe.action = (settings.action_x, settings.action_y)
    safe.title_center = (settings.center_title_x, settings.center_title_y)
    safe.action_center = (settings.center_action_x, settings.center_action_y)
    cameras = 0
    for camera in bpy.data.cameras:
        if camera.library is not None:
            continue
        camera.show_safe_areas = True
        camera.show_safe_center = True
        cameras += 1

    apply_theme_and_overlays(settings, context)
    return cameras, warnings


def before_scene_save(context):
    """Called by Render > Save Scene As before the file is written."""
    settings = get_settings(context)
    if settings is None or not settings.auto_apply:
        return None
    cameras, warnings = apply_global(context.scene, settings, context)
    note = f"Global parameters applied ({cameras} camera(s))."
    if warnings:
        note += " " + "; ".join(warnings) + "."
    return note


# =============================================================================
# OPERATORS
# =============================================================================

class STBG_OT_global_apply(Operator):
    bl_idname = "stbg_render.global_apply"
    bl_label = "Apply to This Scene"
    bl_description = ("Set output, colour management, safe areas of every camera and "
                      "the green overlay lines now")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        settings = get_settings(context)
        if settings is None:
            self.report({'ERROR'}, "STBG_Render preferences are not available")
            return {'CANCELLED'}
        cameras, warnings = apply_global(context.scene, settings, context)
        for warning in warnings:
            self.report({'WARNING'}, warning)
        message = f"Global parameters applied to '{context.scene.name}' " \
                  f"and {cameras} camera(s)."
        self.report({'INFO'}, message)
        ra.set_status(context, message)
        return {'FINISHED'}


class STBG_OT_global_defaults(Operator):
    bl_idname = "stbg_render.global_defaults"
    bl_label = "Reset to Defaults"
    bl_description = ("4550 x 4550 px, PNG 16 bit, 15 %, 300 ppi, ACES 2.0, Look None, "
                      "the standard safe-area margins, green lines")
    bl_options = {'INTERNAL'}

    def execute(self, context):
        settings = get_settings(context)
        if settings is None:
            return {'CANCELLED'}
        for name in settings.bl_rna.properties.keys():
            if name not in ("rna_type", "name", "auto_apply"):
                settings.property_unset(name)
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


# =============================================================================
# PANELS
# =============================================================================

class STBG_PanelBase:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "STBG_Render"


def _check(layout, ok, text):
    layout.label(text=text, icon='CHECKMARK' if ok else 'DOT')


def _close(a, b):
    return abs(a - b) < 1e-4


class STBG_PT_global(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_global"
    bl_label = "Global Parameters"

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        if s is None:
            layout.label(text="Preferences not available.", icon='ERROR')
            return
        layout.prop(s, "auto_apply")
        ra.ui_note(layout, "The same output, colour and camera settings for every "
                           "_Szene file. Save Scene As applies them before writing.")
        ra.ui_action(layout, STBG_OT_global_apply.bl_idname, "Apply to This Scene",
                     'CHECKMARK', big=True)


class STBG_PT_global_output(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_global_output"
    bl_label = "01   Output"
    bl_parent_id = "STBG_PT_global"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = get_settings(context)
        col = layout.column(align=True)
        col.prop(s, "resolution_x")
        col.prop(s, "resolution_y")
        layout.prop(s, "color_depth", expand=True)
        layout.prop(s, "compression")
        layout.prop(s, "ppi", text="Pixels/Inch")
        r = context.scene.render
        im = r.image_settings
        ok = (r.resolution_x == s.resolution_x and r.resolution_y == s.resolution_y
              and r.resolution_percentage == 100 and im.file_format == 'PNG'
              and im.color_depth == s.color_depth and im.compression == s.compression
              and _close(r.ppm_factor * 0.0254 / max(r.ppm_base, 1e-9), s.ppi))
        layout.use_property_split = False
        _check(layout, ok, "This scene matches" if ok else
               f"This scene: {r.resolution_x} x {r.resolution_y}, {im.file_format}")


class STBG_PT_global_color(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_global_color"
    bl_label = "02   Color Management"
    bl_parent_id = "STBG_PT_global"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = get_settings(context)
        layout.prop(s, "view_transform")
        layout.prop(s, "look")
        v = context.scene.view_settings
        ok = v.view_transform == s.view_transform and v.look == s.look
        layout.use_property_split = False
        _check(layout, ok, "This scene matches" if ok else
               f"This scene: {v.view_transform}, Look {v.look}")


class STBG_PT_global_safe(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_global_safe"
    bl_label = "03   Camera Safe Areas"
    bl_parent_id = "STBG_PT_global"

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        split = layout.column()
        split.use_property_split = True
        split.use_property_decorate = False
        col = split.column(align=True)
        col.prop(s, "title_x", text="Title Safe X")
        col.prop(s, "title_y")
        col = split.column(align=True)
        col.prop(s, "action_x", text="Action Safe X")
        col.prop(s, "action_y")
        split.label(text="Center-Cut")
        col = split.column(align=True)
        col.prop(s, "center_title_x", text="Title Safe X")
        col.prop(s, "center_title_y")
        col = split.column(align=True)
        col.prop(s, "center_action_x", text="Action Safe X")
        col.prop(s, "center_action_y")
        split.prop(s, "line_color")

        cams = [c for c in bpy.data.cameras if c.library is None]
        shown = [c for c in cams if c.show_safe_areas and c.show_safe_center]
        _check(layout, bool(cams) and len(shown) == len(cams),
               f"{len(shown)} of {len(cams)} camera(s) show both safe areas")
        ra.ui_note(layout, "Lines are visible when looking through a camera "
                           "(Numpad 0). Line Color is the theme colour View Overlay.")
        layout.operator(STBG_OT_global_defaults.bl_idname, icon='LOOP_BACK')


property_classes = (STBG_GlobalSettings,)

classes = (
    STBG_OT_global_apply, STBG_OT_global_defaults,
    STBG_PT_global, STBG_PT_global_output, STBG_PT_global_color, STBG_PT_global_safe,
)


def register_properties():
    """Before Render Automation registers: its preferences hold the values."""
    for cls in property_classes:
        bpy.utils.register_class(cls)
    ra.RA_AddonPreferences.__annotations__["global_params"] = PointerProperty(
        type=STBG_GlobalSettings)


def unregister_properties():
    for cls in reversed(property_classes):
        bpy.utils.unregister_class(cls)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    ra.BEFORE_SAVE_HOOKS[:] = [h for h in ra.BEFORE_SAVE_HOOKS
                               if getattr(h, "__name__", "") != "before_scene_save"]
    ra.BEFORE_SAVE_HOOKS.append(before_scene_save)
    # Green lines always: also when the add-on starts.
    bpy.app.timers.register(_startup_theme, first_interval=0.5)


def _startup_theme():
    settings = get_settings()
    if settings is not None:
        try:
            apply_theme_and_overlays(settings)
        except Exception as exc:  # noqa: BLE001 - only cosmetic
            print("STBG_Render: overlay colour:", exc)
    return None


def unregister():
    ra.BEFORE_SAVE_HOOKS[:] = [h for h in ra.BEFORE_SAVE_HOOKS
                               if getattr(h, "__name__", "") != "before_scene_save"]
    if bpy.app.timers.is_registered(_startup_theme):
        bpy.app.timers.unregister(_startup_theme)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
