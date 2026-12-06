# SPDX-License-Identifier: GPL-3.0-or-later
"""STBG_Render.

One Sidebar tab ("STBG_Render") with a tab switcher:

Tabs follow the work order: import and render, prepare the materials, add
the hose, batch render.

  * Render   - Render Automation 1.5.0 (import models at paired empties,
               reusing materials that already exist in the scene, save scene
               files, render with automatic output names).
  * Material - UV rotation and Material Index (Pass Index) animation, ported
               from STGB Tools.
  * Schlauch - Parabola Tube Generator 1.3.0 (shower hose / parabola tube
               between empties S_01 and S_02).
  * Batch    - Batch Render: renders a list of .blend files in background
               Blender processes; files prepared with Render Automation are
               saved with its output folder and naming structure.
  * Global Parameters - output (4550 x 4550 px, PNG 16 bit, 300 ppi), colour
               management (ACES 2.0) and camera safe areas, applied when the
               _Szene file is saved.
  * Export   - presets of sub-folders (Original PNG, centre crops as JPG with
               their own name rules) written after every rendered frame.

Render Automation and Parabola Tube Generator are kept as sub-packages with
their logic untouched; this file registers them, moves their panels into one
Sidebar category and shows the panels of the active tab.

Packaging: ``bl_info`` for the legacy installer, ``blender_manifest.toml`` for
Blender 4.2+ Extensions. The same zip works for both.
"""

bl_info = {
    "name": "STBG_Render",
    "author": "STBG",
    "version": (1, 4, 4),
    "blender": (4, 0, 0),
    "location": "3D Viewport > Sidebar (N) > STBG_Render",
    "description": "Render Automation, Material tools, Schlauch (hose), Batch Render, "
                   "Global Parameters and Export presets, separated by tabs",
    "category": "Render",
}

if "bpy" in locals():
    # Re-enable in the same session (update over an older version, Reload
    # Scripts): reload the sub-modules that were loaded before. A module that
    # the older version did not have is simply imported below.
    import importlib
    for _name in ("render_automation", "batch_render", "material_tools",
                  "global_params", "export_presets", "parabola_tube_generator"):
        if _name in globals():
            importlib.reload(globals()[_name])

import bpy  # noqa: E402
from bpy.props import EnumProperty  # noqa: E402
from bpy.types import Panel  # noqa: E402

from . import parabola_tube_generator, render_automation  # noqa: E402
from . import batch_render, export_presets, global_params, material_tools  # noqa: E402
from .parabola_tube_generator import ui as ptg_ui  # noqa: E402

CATEGORY = "STBG_Render"

TABS = (
    ('RENDER', "Render", "Render Automation: import models, save scenes, render",
     'RENDER_STILL', 0),
    ('MATERIAL', "Material", "UV rotation and Material Index animation",
     'MATERIAL', 3),
    ('HOSE', "Schlauch", "Hose (Parabola Tube Generator): shower hose / tube between "
     "S_01 and S_02", 'CURVE_BEZCURVE', 1),
    ('BATCH', "Batch", "Batch Render: render several .blend files in the background",
     'RENDER_ANIMATION', 2),
    ('GLOBAL', "Global Parameters", "Output, colour management and camera safe areas "
     "for every _Szene file", 'PREFERENCES', 4),
    ('EXPORT', "Export", "Export presets: the folders and crops written after every "
     "rendered frame", 'FILE_FOLDER', 5),
)

# Add-ons that must not run at the same time (same operators, panels and
# scene properties): the stand-alone versions and the earlier combined one.
CONFLICTING = ("render_automation", "parabola_tube_generator", "render_tube_suite")


# ---------------------------------------------------------------------------
# Tab bar
# ---------------------------------------------------------------------------

class STBG_PT_tabs(Panel):
    bl_idname = "STBG_PT_tabs"
    bl_label = "STBG_Render"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY
    bl_options = {'HIDE_HEADER'}
    bl_order = 0

    def draw(self, context):
        wm = context.window_manager
        self._draw_tabs(context, wm)
        error = _ERRORS.get(wm.stbg_active_tab)
        if error:
            # A tool that failed to load says why instead of an empty tab.
            box = self.layout.box()
            box.alert = True
            box.label(text="This tool could not be loaded:", icon='ERROR')
            render_automation.draw_wrapped(box, str(error).splitlines()[0])
            render_automation.draw_wrapped(
                box, "Restart Blender. If it remains, the details are in "
                     "Window > Toggle System Console.")

    def _draw_tabs(self, context, wm):
        width = context.region.width / max(0.5, context.preferences.system.ui_scale)
        # Work order in one row (wide sidebar) or a 2 x 2 grid (narrow), so
        # names are not cut off; Global Parameters and Export below.
        rows = (TABS[0:4],) if width >= 400 else (TABS[0:2], TABS[2:4])
        col = self.layout.column(align=True)
        for items in rows + (TABS[4:6],):
            row = col.row(align=True)
            row.scale_y = 1.3
            for item in items:
                # The narrow grid shows "Global"; the panel keeps the full name.
                text = "Global" if (item[0] == 'GLOBAL' and width < 400) else item[1]
                row.prop_enum(wm, "stbg_active_tab", item[0], text=text)


def _tab_poll(tab_id, original_poll=None):
    """poll() for a top-level panel: visible only on its tab."""
    def poll(cls, context):
        wm = context.window_manager
        if getattr(wm, "stbg_active_tab", tab_id) != tab_id:
            return False
        return original_poll(context) if original_poll else True
    return classmethod(poll)


def _adopt_panels(classes, tab_id):
    """Move panels into the STBG_Render category and bind the top-level ones
    to a tab (child panels follow their parent)."""
    for cls in classes:
        if not (isinstance(cls, type) and issubclass(cls, Panel)):
            continue
        cls.bl_category = CATEGORY
        if getattr(cls, "bl_parent_id", ""):
            continue
        original = cls.__dict__.get("poll")
        original = original.__get__(None, cls) if original else None
        cls.poll = _tab_poll(tab_id, original)
        cls.bl_order = 1


_adopt_panels(render_automation.classes, 'RENDER')
_adopt_panels(material_tools.classes, 'MATERIAL')
_adopt_panels(batch_render.classes, 'BATCH')
_adopt_panels(global_params.classes, 'GLOBAL')
_adopt_panels(export_presets.classes, 'EXPORT')
_adopt_panels(ptg_ui.classes, 'HOSE')


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def _conflicts():
    own = __name__
    return [key for key in bpy.context.preferences.addons.keys()
            if key.rpartition(".")[2] in CONFLICTING and not key.startswith(own + ".")]


def _redraw_sidebars(self, context):
    """Redraw every 3D viewport sidebar, so the panels of the new tab show
    at once (also when the tab is changed from a script or another area)."""
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type == 'UI':
                        region.tag_redraw()


_registered = []
_ERRORS = {}   # tab id -> message of a tool that failed to register


def _register_optional(tab_id, module):
    """Register a tool; on failure keep the rest of the add-on working and
    show the reason in its tab."""
    try:
        module.register()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        import traceback
        traceback.print_exc()
        _ERRORS[tab_id] = "%s: %s" % (type(exc).__name__, exc)
        try:
            module.unregister()
        except Exception:  # noqa: BLE001 - partial registration
            pass
        return
    _registered.append(module.unregister)


def register():
    found = _conflicts()
    if found:
        raise RuntimeError(
            "STBG_Render: disable the add-on(s) %s first (Preferences > Add-ons), "
            "then enable this one." % ", ".join(found))

    bpy.types.WindowManager.stbg_active_tab = EnumProperty(
        name="Tab", description="Tool shown in the sidebar", items=TABS, default='RENDER',
        update=_redraw_sidebars)
    bpy.utils.register_class(STBG_PT_tabs)
    _registered.append(STBG_PT_tabs)

    # Batch settings live in Render Automation's preferences (the add-on's
    # preferences page), so they are registered first.
    batch_render.register_properties()
    _registered.append(batch_render.unregister_properties)
    global_params.register_properties()
    _registered.append(global_params.unregister_properties)
    export_presets.register_properties()
    _registered.append(export_presets.unregister_properties)
    render_automation.register()
    _registered.append(render_automation.unregister)
    _ERRORS.clear()
    _register_optional('MATERIAL', material_tools)
    batch_render.register()
    _registered.append(batch_render.unregister)
    _register_optional('HOSE', parabola_tube_generator)
    _register_optional('GLOBAL', global_params)
    _register_optional('EXPORT', export_presets)


def unregister():
    while _registered:
        item = _registered.pop()
        try:
            if isinstance(item, type):
                bpy.utils.unregister_class(item)
            else:
                item()
        except (RuntimeError, ValueError) as exc:
            print("STBG_Render: unregister %r: %s" % (item, exc))
    if hasattr(bpy.types.WindowManager, "stbg_active_tab"):
        del bpy.types.WindowManager.stbg_active_tab
