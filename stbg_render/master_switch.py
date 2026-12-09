# SPDX-License-Identifier: GPL-3.0-or-later
"""Master switch at the top of the sidebar: STBG_Render settings on or off.

On (default): the add-on sets Blender up its way - the Global Parameters
(resolution, PNG 16 bit, ACES 2.0, safe areas, green lines) are written into
the open scene and applied by Save Scene As, and Ctrl+F12 / Render Animation
save the frames with the automatic names.

Off: Blender behaves as without the add-on - the same settings of the open
scene go back to the values of a new Blender scene (1920 x 1080, PNG 8 bit,
AgX, 72 ppi, standard safe areas, safe areas hidden, theme line colour of the
default theme), Ctrl+F12 is Blender's own again and Save Scene As no longer
applies the Global Parameters. The tools of the tabs still work when used.
"""

import bpy
from bpy.props import BoolProperty

from . import global_params
from . import render_automation as ra
from .common import get_prefs, mark_prefs_dirty, redraw

PREFS_KEY = "use_stbg_settings"

# Theme colour "View Overlay" of Blender's default theme.
BLENDER_OVERLAY = (0.0, 0.0, 0.0)


def enabled(context=None):
    """True when the add-on may change Blender's settings (also when the
    preferences are not available, as before this switch existed)."""
    prefs = get_prefs(context)
    return True if prefs is None else bool(getattr(prefs, PREFS_KEY, True))


def _set_keymaps(active):
    """Ctrl+F12 of the add-on on or off (off: Blender's own Ctrl+F12)."""
    for _keymap, item in ra._addon_keymaps:
        try:
            item.active = active
        except ReferenceError:
            pass


def apply_blender_defaults(scene, context=None):
    """The settings the add-on changes, back to the values of a new Blender
    scene. Returns (cameras, warnings)."""
    context = context or bpy.context
    warnings = []
    tmp = bpy.data.scenes.new("_stbg_blender_defaults")
    try:
        r, d = scene.render, tmp.render
        for key in ("resolution_x", "resolution_y", "resolution_percentage",
                    "ppm_base", "ppm_factor"):
            setattr(r, key, getattr(d, key))
        r.image_settings.file_format = d.image_settings.file_format
        for key in ("color_depth", "compression"):
            setattr(r.image_settings, key, getattr(d.image_settings, key))
        view, dview = scene.view_settings, tmp.view_settings
        for key in ("view_transform", "look"):
            try:
                setattr(view, key, getattr(dview, key))
            except TypeError:
                warnings.append(f"{key} '{getattr(dview, key)}' is not available")
        for key in ("title", "action", "title_center", "action_center"):
            setattr(scene.safe_areas, key, getattr(tmp.safe_areas, key))
    finally:
        bpy.data.scenes.remove(tmp)

    default_cam = bpy.data.cameras.new("_stbg_blender_defaults")
    cameras = 0
    try:
        for camera in bpy.data.cameras:
            if camera == default_cam or camera.library is not None:
                continue
            camera.show_safe_areas = default_cam.show_safe_areas
            camera.show_safe_center = default_cam.show_safe_center
            cameras += 1
    finally:
        bpy.data.cameras.remove(default_cam)

    theme = context.preferences.themes[0].view_3d
    theme.view_overlay = BLENDER_OVERLAY
    mark_prefs_dirty(None, context)
    for window in getattr(context.window_manager, "windows", ()):
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
    return cameras, warnings


def apply_state(context, on, scene=True):
    """Make Blender follow the switch. scene=False only sets Ctrl+F12 and the
    line colour (start-up, Reset); the open scene stays as it is."""
    _set_keymaps(on)
    settings = global_params.get_settings(context)
    if on:
        if settings is None:
            return
        if scene:
            cameras, warnings = global_params.apply_global(context.scene, settings, context)
            note = (f"STBG_Render settings on: Global Parameters applied to this scene "
                    f"({cameras} camera(s)); Ctrl+F12 uses the automatic names.")
            ra.set_status(context, " ".join([note] + warnings), bool(warnings))
        else:
            global_params.apply_theme_and_overlays(settings, context)
    elif scene:
        cameras, warnings = apply_blender_defaults(context.scene, context)
        note = (f"STBG_Render settings off: this scene uses Blender's defaults "
                f"({cameras} camera(s)); Ctrl+F12 is Blender's own.")
        ra.set_status(context, " ".join([note] + warnings), bool(warnings))
    else:
        context.preferences.themes[0].view_3d.view_overlay = BLENDER_OVERLAY
    redraw('VIEW_3D')


def _on_toggle(prefs, context):
    mark_prefs_dirty(None, context)
    try:
        apply_state(context, getattr(prefs, PREFS_KEY), scene=True)
    except Exception as exc:  # noqa: BLE001 - an update callback must not raise
        ra.set_status(context, f"Could not apply the settings: {exc}", True)


def add_preference(annotations):
    """Add the switch to the add-on preferences (before they are registered)."""
    annotations[PREFS_KEY] = BoolProperty(
        name="Use STBG_Render Settings",
        description="On: STBG_Render sets up Blender (Global Parameters in the scene, "
                    "green safe-area lines, automatic names for Ctrl+F12, applied on "
                    "Save Scene As). Off: the open scene goes back to Blender's default "
                    "values and Blender works as without the add-on",
        default=True, update=_on_toggle)


def draw(layout, context):
    prefs = get_prefs(context)
    if prefs is None:
        return
    on = getattr(prefs, PREFS_KEY)
    col = layout.column(align=True)
    row = col.row(align=True)
    row.scale_y = 1.5
    row.prop(prefs, PREFS_KEY, toggle=True,
             icon='CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT',
             text="STBG_Render Settings: On" if on else "STBG_Render Settings: Off")
    if not on:
        box = col.box()
        box.label(text="Blender's default settings are used.", icon='BLENDER')
    layout.separator(factor=0.5)


def _startup():
    try:
        apply_state(bpy.context, enabled(), scene=False)
    except Exception as exc:  # noqa: BLE001 - only cosmetic
        print("STBG_Render: settings switch:", exc)
    return None


def register():
    # After the keymaps and the theme colour of the other tabs.
    bpy.app.timers.register(_startup, first_interval=0.6)


def unregister():
    if bpy.app.timers.is_registered(_startup):
        bpy.app.timers.unregister(_startup)
