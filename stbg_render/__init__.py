# SPDX-License-Identifier: GPL-3.0-or-later
"""STBG_Render: one Sidebar tab ("STBG_Render") with three tabs in the
order of the work (1.7):

  * Prepare  - one scene file, top to bottom:
               01 Scene, 02 Import (render_automation/), 03 Materials (GMRep in
               this file), 04 Finish (Pass Index animation, UV rotation,
               material_tools), 05 Cameras (+ Camera Fit, camera_fit), 06 Hose (parabola_tube_generator/),
               07 Output, 08 Save, then Save & close (empty file).
  * Create   - scene files from a base scene, in background Blenders: one
               model per scene (a folder), or groups of models with a choice
               per camera (scene_creator, scene_worker).
  * Batch    - in the empty file: 01 Scenes, 02 Images (export_presets),
               03 Frames, 04 Materials in files (gmrep), Render
               (batch_render, batch_worker).
  * Settings - Global Parameters (global_params), preferences, Reset.

workflow.py holds the new step panels, the value + tick of each step header
and Save & close; STEPS below turns the panels of the tools into the
numbered steps. Helpers shared by all tabs are in common.py; Reset is in
reset.py; the switch above the tabs (STBG_Render settings on, or Blender's
defaults) is in master_switch.py.

Packaging: ``bl_info`` for the legacy installer, ``blender_manifest.toml`` for
Blender 4.2+ Extensions (see build.py).
"""

bl_info = {
    "name": "STBG",
    "author": "STBG",
    "version": (1, 9, 0),
    "blender": (4, 0, 0),
    "location": "3D Viewport > Sidebar (N) > STBG_Render",
    "description": "Product scenes in work order: Prepare (scene, import, materials, "
                   "finish, cameras, hose, output, save), Batch render with export "
                   "presets, Settings",
    "category": "Render",
}

if "bpy" in locals():
    # Re-enable in the same session (update over an older version, Reload
    # Scripts): reload the sub-modules that were loaded before. A module that
    # the older version did not have is simply imported below.
    import importlib
    for _name in ("common", "render_automation", "batch_render", "material_tools",
                  "global_params", "export_presets", "parabola_tube_generator", "gmrep",
                  "master_switch", "reset", "workflow", "camera_fit", "scene_creator"):
        if _name in globals():
            importlib.reload(globals()[_name])

import bpy  # noqa: E402
from bpy.props import EnumProperty, PointerProperty  # noqa: E402
from bpy.types import Panel  # noqa: E402

from . import common, parabola_tube_generator, render_automation  # noqa: E402
from . import batch_render, export_presets, global_params, material_tools  # noqa: E402
from . import camera_fit, gmrep, master_switch, reset, scene_creator, workflow  # noqa: E402
from .common import CATEGORY, draw_wrapped, redraw  # noqa: E402
from .parabola_tube_generator import ui as ptg_ui  # noqa: E402

TABS = (
    ('PREPARE', "Prepare", "Prepare one scene file: scene, import, materials, finish, "
     "cameras, hose, output, save", 'SCENE_DATA', 0),
    ('CREATE', "Create", "Create scene files from a base scene in the background: one "
     "model per scene, or groups of models", 'DUPLICATE', 1),
    ('BATCH', "Batch", "In an empty file: render every prepared scene, export the "
     "images, replace materials in many files", 'RENDER_ANIMATION', 2),
    ('SETTINGS', "Settings", "Global Parameters, preferences and Reset", 'PREFERENCES', 4),
)

# Add-ons that must not run at the same time (same operators, panels and
# scene properties): the stand-alone versions, the earlier combined one and
# the original STBG_Render (id "stbg_render"; this one installs as "stbg").
CONFLICTING = ("render_automation", "parabola_tube_generator", "render_tube_suite",
               "stbg_render")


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
        for error in _ERRORS.get(wm.stbg_active_tab, ()):
            # A tool that failed to load says why instead of an empty tab.
            box = self.layout.box()
            box.alert = True
            box.label(text="A tool could not be loaded:", icon='ERROR')
            draw_wrapped(box, str(error).splitlines()[0])
            draw_wrapped(
                box, "Restart Blender. If it remains, the details are in "
                     "Window > Toggle System Console.")

    def _draw_tabs(self, context, wm):
        width = context.region.width / max(0.5, context.preferences.system.ui_scale)
        row = self.layout.row(align=True)
        row.scale_y = 1.4
        for item in TABS:
            row.prop_enum(wm, "stbg_active_tab", item[0],
                          text=item[1] if width >= 260 else "")
        sub = row.row(align=True)
        sub.operator(reset.STBG_OT_reset_addon.bl_idname, text="", icon='LOOP_BACK')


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
        cls.bl_order = max(1, cls.__dict__.get("bl_order", 1))


# Tools in registration order: (tab, module, panel classes). Render comes
# first because the others use its preferences and hooks; workflow before
# Material (its 04 Finish panel is their parent). A tool that fails to load
# leaves the rest working and shows why in its tab.
TOOLS = (
    ('PREPARE', render_automation, render_automation.classes),
    ('PREPARE', camera_fit, camera_fit.classes),
    ('SETTINGS', workflow, workflow.classes),
    ('PREPARE', material_tools, material_tools.classes),
    ('CREATE', scene_creator, scene_creator.classes),
    ('BATCH', batch_render, batch_render.classes),
    ('BATCH', gmrep, gmrep.classes),
    ('PREPARE', parabola_tube_generator, ptg_ui.classes),
    ('SETTINGS', global_params, global_params.classes),
    ('BATCH', export_presets, export_presets.classes),
)

# Tools whose settings are a group in the add-on preferences
# (prefs.batch, prefs.global_params, prefs.export, prefs.camera_fit).
SETTINGS_MODULES = (batch_render, global_params, export_presets, camera_fit,
                    scene_creator)

# The work order: panel -> (parent, label, order, closed). The panels of the
# tools become the numbered steps of Prepare and Batch (workflow.py).
_RA, _MT, _GM, _EX = render_automation, material_tools, gmrep, export_presets
STEPS = {
    _RA.RA_PT_main: (None, "Prepare  ·  scene file", 1, False),
    _RA.RA_PT_source: ("RA_PT_main", "01   Scene", 1, False),
    _RA.RA_PT_model: ("RA_PT_main", "02   Import", 2, True),
    _MT.STBG_PT_mpa_materials: ("STBG_PT_prep_finish", "Index Materials", 1, False),
    _MT.STBG_PT_mpa_ranges: ("STBG_PT_prep_finish", "Frame Ranges", 2, False),
    _MT.STBG_PT_mpa_keys: ("STBG_PT_prep_finish", "Build Animation", 3, False),
    _MT.STBG_PT_uv: ("STBG_PT_prep_finish", "UV Rotation", 4, True),
    _RA.RA_PT_cameras: ("RA_PT_main", "05   Cameras", 5, True),
    ptg_ui.PTG_PT_main: ("RA_PT_main", "06   Hose", 6, True),
    _RA.RA_PT_output: ("RA_PT_main", "07   Output", 7, True),
    _RA.RA_PT_save: ("RA_PT_main", "08   Save", 8, True),
    _RA.RA_PT_render: ("RA_PT_main", "Test Render", 10, True),
    _EX.STBG_PT_export: ("STBG_PT_batch", "02   Images", 2, True),
    _EX.STBG_PT_export_presets: ("STBG_PT_export", "Preset", 1, False),
    _EX.STBG_PT_export_folders: ("STBG_PT_export", "Folders", 2, False),
    _EX.STBG_PT_export_result: ("STBG_PT_export", "Result", 3, False),
    _GM.STBG_PT_gmrep_main: ("STBG_PT_batch", "04   Materials in files", 4, True),
}
# Panels whose content moved elsewhere (drawn by workflow.STBG_PT_prep_finish,
# or only an introduction): kept registered, never shown.
HIDDEN = (_RA.RA_PT_finish, _MT.STBG_PT_material)


def _apply_steps():
    for cls, (parent, label, order, closed) in STEPS.items():
        cls.bl_label = label
        cls.bl_order = order
        if parent:
            cls.bl_parent_id = parent
        options = set(getattr(cls, "bl_options", set())) - {'DEFAULT_CLOSED'}
        cls.bl_options = options | ({'DEFAULT_CLOSED'} if closed else set())
    for name, func in workflow.STEP_VALUES.items():
        for _tab, _module, classes in TOOLS:
            for cls in classes:
                if getattr(cls, "__name__", "") == name:
                    cls.draw_header_preset = workflow.header_value(func)


def _never(cls, context):
    return False


_apply_steps()
for _tab, _module, _classes in TOOLS:
    _adopt_panels(_classes, _tab)
for _cls in HIDDEN:
    _cls.poll = classmethod(_never)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def _conflicts():
    own = __name__
    return [key for key in bpy.context.preferences.addons.keys()
            if key.rpartition(".")[2] in CONFLICTING and not key.startswith(own + ".")]


_registered = []   # unregister callables, undone in reverse order
_ERRORS = {}       # tab id -> messages of tools that failed to register


def _register_tool(tab_id, module):
    try:
        module.register()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        if module is render_automation:
            raise  # Every other tool depends on it.
        import traceback
        traceback.print_exc()
        _ERRORS.setdefault(tab_id, []).append("%s: %s" % (type(exc).__name__, exc))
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


def _disable_conflicts():
    """Turn off the add-ons this one replaces (they would register the same
    operators and properties). Returns the names that were turned off."""
    import addon_utils
    turned_off = []
    for key in _conflicts():
        try:
            addon_utils.disable(key, default_set=True)
            turned_off.append(key.rpartition(".")[2])
        except Exception as exc:  # noqa: BLE001 - reported below if still on
            print("STBG: could not disable %s: %s" % (key, exc))
    if turned_off:
        try:
            bpy.context.preferences.is_dirty = True   # auto-save stores it
        except Exception:  # noqa: BLE001
            pass
    return turned_off


def _report_disabled(names):
    def show():
        try:
            render_automation.set_status(
                bpy.context, "STBG: turned off the add-on(s) it replaces: %s."
                % ", ".join(names))
        except Exception:  # noqa: BLE001 - only a message
            pass
        return None
    return show


def register():
    turned_off = _disable_conflicts()
    found = _conflicts()
    if found:
        raise RuntimeError(
            "STBG: disable the add-on(s) %s first (Preferences > Add-ons), "
            "then enable this one." % ", ".join(found))
    if turned_off:
        print("STBG: turned off the add-on(s) it replaces: %s" % ", ".join(turned_off))

    bpy.types.WindowManager.stbg_active_tab = EnumProperty(
        name="Tab", description="Tool shown in the sidebar", items=TABS, default='PREPARE',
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
    if turned_off:
        bpy.app.timers.register(_report_disabled(turned_off), first_interval=0.5)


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
