# SPDX-License-Identifier: GPL-3.0-or-later
"""Helpers shared by every tab: preferences, sidebar layout, list editing,
redraw. Nothing here depends on another module of the add-on."""

import os
import sys
import textwrap

import bpy
from bpy.props import StringProperty
from bpy.types import Operator

# Key under which Blender stores the add-on preferences: the package name
# ("stbg_render" or "bl_ext.<repo>.stbg_render").
ADDON_ID = __package__

CATEGORY = "STBG_Render"


# =============================================================================
# Preferences
# =============================================================================

def get_prefs(context=None):
    """The add-on preferences, or None if they are not available."""
    addon = (context or bpy.context).preferences.addons.get(ADDON_ID)
    return addon.preferences if addon else None


def addon_version():
    """'1.4.5': bl_info (legacy) or the manifest (Extension; Blender then
    removes bl_info from the module)."""
    import addon_utils
    module = sys.modules.get(ADDON_ID)
    info = addon_utils.module_bl_info(module) if module else {}
    return ".".join(str(v) for v in info.get("version", ()))


def prefs_group(name, context=None):
    """A settings group of the preferences (batch, export, global_params)."""
    prefs = get_prefs(context)
    return getattr(prefs, name, None) if prefs else None


def reset_group(group, keep=()):
    """Every property of a settings group back to its default: lists are
    emptied, nested groups reset too, picked data-blocks cleared."""
    for prop in group.bl_rna.properties:
        key = prop.identifier
        if key in ("rna_type", "name") or key in keep:
            continue
        if prop.type == 'COLLECTION':
            getattr(group, key).clear()
        elif prop.type == 'POINTER' and isinstance(getattr(group, key),
                                                   bpy.types.PropertyGroup):
            reset_group(getattr(group, key))
        elif not prop.is_readonly:
            group.property_unset(key)


def mark_prefs_dirty(_self=None, context=None):
    """Flag the preferences as changed so auto-save stores them. Also usable
    directly as a property update callback."""
    try:
        (context or bpy.context).preferences.is_dirty = True
    except Exception:
        pass


# =============================================================================
# Lists (CollectionProperty + active index)
# =============================================================================

def active_item(collection, index):
    return collection[index] if 0 <= index < len(collection) else None


def edit_list(owner, coll_attr, index_attr, action):
    """REMOVE / UP / DOWN / CLEAR the active row of owner.<coll_attr>.
    Returns True when something changed."""
    items, i = getattr(owner, coll_attr), getattr(owner, index_attr)
    if action == 'CLEAR':
        items.clear()
        setattr(owner, index_attr, 0)
        return True
    if not 0 <= i < len(items):
        return False
    if action == 'REMOVE':
        items.remove(i)
        setattr(owner, index_attr, max(0, min(i, len(items) - 1)))
        return True
    j = i - 1 if action == 'UP' else i + 1
    if action in {'UP', 'DOWN'} and 0 <= j < len(items):
        items.move(i, j)
        setattr(owner, index_attr, j)
        return True
    return False


# =============================================================================
# Sidebar layout
# =============================================================================

class SidebarPanel:
    """Base of every panel: 3D Viewport sidebar, tab STBG_Render."""
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY


def fit_width(width, icon='NONE'):
    """Characters per line that fit the sidebar, so wrapped text is never cut
    off. The given width is the upper limit (and the value outside it)."""
    try:
        region = bpy.context.region
        scale = bpy.context.preferences.view.ui_scale or 1.0
        if region is not None and region.type == 'UI' and region.width > 60:
            usable = region.width / scale - (62 if icon != 'NONE' else 40)
            return max(16, min(width, int(usable / 6.7)))
    except Exception:
        pass
    return width


def draw_wrapped(layout, text, icon='NONE', width=42):
    """A long text as several labels (labels do not wrap by themselves)."""
    col = layout.column(align=True)
    for i, line in enumerate(textwrap.wrap(text, fit_width(width, icon)) or [""]):
        col.label(text=line, icon=icon if i == 0 else ('BLANK1' if icon != 'NONE' else 'NONE'))


def ui_field(layout, data, prop, label, **kwargs):
    """A small label above a full-width field."""
    col = layout.column(align=True)
    col.label(text=label)
    col.prop(data, prop, text="", **kwargs)
    return col


def ui_note(layout, text, icon='NONE'):
    """A quiet, wrapped explanatory line."""
    col = layout.column(align=True)
    col.scale_y = 0.85
    draw_wrapped(col, text, icon=icon)


def ui_action(layout, operator, text, icon='NONE', enabled=True, big=False):
    """A full-width button. The main action of a section is drawn taller."""
    row = layout.row()
    row.scale_y = 1.8 if big else 1.4
    row.enabled = enabled
    return row.operator(operator, text=text, icon=icon)


def list_buttons(layout, operator, actions, **props):
    """Column of icon buttons next to a list: actions = ((action, icon), ...),
    None draws a gap. Extra props are set on every button."""
    col = layout.column(align=True)
    for entry in actions:
        if entry is None:
            col.separator()
            continue
        op = col.operator(operator, text="", icon=entry[1])
        op.action = entry[0]
        for key, value in props.items():
            setattr(op, key, value)
    return col


def redraw(area_type=None):
    """Redraw the areas of every window (all, or only one type)."""
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area_type is None or area.type == area_type:
                    area.tag_redraw()
    except Exception:
        pass


# =============================================================================
# Shared operator
# =============================================================================

class STBG_OT_open_folder(Operator):
    """Open a folder in the file explorer"""
    bl_idname = "stbg_render.open_folder"
    bl_label = "Open Folder"
    bl_options = {'INTERNAL'}

    path: StringProperty()

    def execute(self, context):
        if not self.path or not os.path.isdir(self.path):
            self.report({'WARNING'}, "The folder does not exist yet: %s" % self.path)
            return {'CANCELLED'}
        bpy.ops.wm.path_open(filepath=self.path)
        return {'FINISHED'}


# Registered by the package __init__.
classes = (STBG_OT_open_folder,)
