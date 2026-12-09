# SPDX-License-Identifier: GPL-3.0-or-later
"""STBG_Render: one Sidebar tab ("STBG_Render") with a tab switcher. The tabs
follow the work order:

  * Render   - import models at paired empties (reusing the scene's
               materials), save [Set_]{model}_Szene.blend, render with
               automatic output names                 (render_automation/)
  * Material - UV rotation and Material Pass Index animation (material_tools)
  * Schlauch - shower hose / parabola tube between S_01 and S_02
                                                      (parabola_tube_generator/)
  * Batch    - render a list of .blend files in background Blender processes
                                                      (batch_render, batch_worker)
  * GMRep    - replace materials in many .blend files at once with materials
               from a library .blend file             (gmrep)
  * Global Parameters - output, colour management and camera safe areas,
               applied when the _Szene file is saved  (global_params)
  * Export   - preset folders (Original PNG + centre crops as JPG) written
               after every render                     (export_presets)

Helpers shared by all tabs are in common.py; the Reset button of the tab
bar (every setting back to its default) is in reset.py; the switch above the
tabs (STBG_Render settings on, or Blender's defaults) is in master_switch.py. This file registers the tools,
moves their panels into the STBG_Render category and shows the panels of
the active tab.

Packaging: ``bl_info`` for the legacy installer, ``blender_manifest.toml`` for
Blender 4.2+ Extensions (see build.py).
"""

bl_info = {
    "name": "STBG_Render",
    "author": "STBG",
    "version": (1, 6, 1),
    "blender": (4, 0, 0),
    "location": "3D Viewport > Sidebar (N) > STBG_Render",
    "description": "Render Automation, Material tools, Schlauch (hose), Batch Render, "
                   "GMRep material replacement, Global Parameters and Export presets, "
                   "separated by tabs",
    "category": "Render",
}

if "bpy" in locals():
    # Re-enable in the same session (update over an older version, Reload
    # Scripts): reload the sub-modules that were loaded before. A module that
    # the older version did not have is simply imported below.
    import importlib
    for _name in ("common", "render_automation", "batch_render", "material_tools",
                  "global_params", "export_presets", "parabola_tube_generator", "gmrep",
                  "master_switch", "reset"):
        if _name in globals():
            importlib.reload(globals()[_name])

import bpy  # noqa: E402
from bpy.props import EnumProperty, PointerProperty  # noqa: E402
from bpy.types import Panel  # noqa: E402

from . import common, parabola_tube_generator, render_automation  # noqa: E402
from . import batch_render, export_presets, global_params, material_tools  # noqa: E402
from . import gmrep, master_switch, reset  # noqa: E402
from .common import CATEGORY, draw_wrapped, redraw  # noqa: E402
from .parabola_tube_generator import ui as ptg_ui  # noqa: E402

TABS = (
    ('RENDER', "Render", "Render Automation: import models, save scenes, render",
     'RENDER_STILL', 0),
    ('MATERIAL', "Material", "UV rotation and Material Index animation",
     'MATERIAL', 3),
    ('HOSE', "Schlauch", "Hose (Parabola Tube Generator): shower hose / tube between "
     "S_01 and S_02", 'CURVE_BEZCURVE', 1),
    ('BATCH', "Batch", "Batch Render: render several .blend files in the background",
     'RENDER_ANIMATION', 2),
    ('GMREP', "GMRep", "GMRep (Global Material Replacer): replace materials in many "
     ".blend files at once with materials from a library file", 'NODE_MATERIAL', 6),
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
        master_switch.draw(self.layout, context)
        self._draw_tabs(context, wm)
        error = _ERRORS.get(wm.stbg_active_tab)
        if error:
            # A tool that failed to load says why instead of an empty tab.
            box = self.layout.box()
            box.alert = True
            box.label(text="This tool could not be loaded:", icon='ERROR')
            draw_wrapped(box, str(error).splitlines()[0])
            draw_wrapped(
                box, "Restart Blender. If it remains, the details are in "
                     "Window > Toggle System Console.")

    def _draw_tabs(self, context, wm):
        width = context.region.width / max(0.5, context.preferences.system.ui_scale)
        # The five tools in work order: one row (wide sidebar), 3 + 2 or
        # 2 + 2 + 1 (narrow), so names are not cut off; Global Parameters and
        # Export below.
        tools = TABS[0:5]
        if width >= 520:
            rows = (tools,)
        elif width >= 330:
            rows = (tools[0:3], tools[3:5])
        else:
            rows = (tools[0:2], tools[2:4], tools[4:5])
        col = self.layout.column(align=True)
        for items in rows + (TABS[5:7],):
            row = col.row(align=True)
            row.scale_y = 1.3
            for item in items:
                # The narrow grid shows "Global"; the panel keeps the full name.
                text = "Global" if (item[0] == 'GLOBAL' and width < 400) else item[1]
                row.prop_enum(wm, "stbg_active_tab", item[0], text=text)
        # Reset the add-on, at the end of the Global / Export row (it asks first).
        row.operator(reset.STBG_OT_reset_addon.bl_idname,
                     text="Reset" if width >= 400 else "", icon='LOOP_BACK')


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


# Tools in registration order: (tab, module, panel classes). Render comes
# first because the others use its preferences and hooks; a tool that fails
# to load leaves the rest working and shows why in its tab.
TOOLS = (
    ('RENDER', render_automation, render_automation.classes),
    ('MATERIAL', material_tools, material_tools.classes),
    ('BATCH', batch_render, batch_render.classes),
    ('GMREP', gmrep, gmrep.classes),
    ('HOSE', parabola_tube_generator, ptg_ui.classes),
    ('GLOBAL', global_params, global_params.classes),
    ('EXPORT', export_presets, export_presets.classes),
)

# Tools whose settings are a group in the add-on preferences
# (prefs.batch, prefs.global_params, prefs.export).
SETTINGS_MODULES = (batch_render, global_params, export_presets)

for _tab, _module, _classes in TOOLS:
    _adopt_panels(_classes, _tab)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def _conflicts():
    own = __name__
    return [key for key in bpy.context.preferences.addons.keys()
            if key.rpartition(".")[2] in CONFLICTING and not key.startswith(own + ".")]


_registered = []   # unregister callables, undone in reverse order
_ERRORS = {}       # tab id -> message of a tool that failed to register


def _register_tool(tab_id, module):
    try:
        module.register()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        if tab_id == 'RENDER':
            raise  # Every other tab depends on it.
        import traceback
        traceback.print_exc()
        _ERRORS[tab_id] = "%s: %s" % (type(exc).__name__, exc)
        try:
            module.unregister()
        except Exception:  # noqa: BLE001 - partial registration
            pass
        return
    _registered.append(module.unregister)


def _register_settings(module):
    """Register the settings classes of a tool and add its group to the
    preferences (before Render Automation registers its preferences)."""
    for cls in module.property_classes:
        bpy.utils.register_class(cls)
    annotations = render_automation.RA_AddonPreferences.__annotations__
    annotations[module.PREFS_KEY] = PointerProperty(type=module.property_classes[-1])

    def unregister():
        for cls in reversed(module.property_classes):
            bpy.utils.unregister_class(cls)
    _registered.append(unregister)


def register():
    found = _conflicts()
    if found:
        raise RuntimeError(
            "STBG_Render: disable the add-on(s) %s first (Preferences > Add-ons), "
            "then enable this one." % ", ".join(found))

    bpy.types.WindowManager.stbg_active_tab = EnumProperty(
        name="Tab", description="Tool shown in the sidebar", items=TABS, default='RENDER',
        update=lambda self, context: redraw('VIEW_3D'))
    for cls in (STBG_PT_tabs,) + common.classes + reset.classes:
        bpy.utils.register_class(cls)
        _registered.append(cls)
    for module in SETTINGS_MODULES:
        _register_settings(module)
    master_switch.add_preference(render_automation.RA_AddonPreferences.__annotations__)
    _ERRORS.clear()
    for tab_id, module, _classes in TOOLS:
        _register_tool(tab_id, module)
    master_switch.register()
    _registered.append(master_switch.unregister)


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
