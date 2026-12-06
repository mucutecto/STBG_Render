"""Sidebar panel (3D Viewport > N panel > "Parabola")."""

import textwrap

import bpy
from bpy.types import Panel

from . import compat, core
from . import parabola_math as pm

ICONS = {'ERROR': 'ERROR', 'WARNING': 'ERROR', 'INFO': 'INFO'}


def fit_width(width, icon='NONE'):
    """Characters per line that fit the sidebar, so wrapped text is never cut
    off ("..."). Uses the region width and the interface scale; the given
    width is the upper limit (and the value outside the sidebar)."""
    try:
        region = bpy.context.region
        scale = bpy.context.preferences.view.ui_scale or 1.0
        if region is not None and region.type == 'UI' and region.width > 60:
            usable = region.width / scale - (62 if icon != 'NONE' else 40)
            return max(16, min(width, int(usable / 6.7)))
    except Exception:
        pass
    return width


def _wrapped(layout, text, icon='NONE', width=44):
    lines = textwrap.wrap(text, fit_width(width, icon)) or [""]
    col = layout.column(align=True)
    for i, line in enumerate(lines):
        col.label(text=line, icon=icon if i == 0 else 'BLANK1')


class PTG_PT_main(Panel):
    bl_label = "Parabola Tube Generator"
    bl_idname = "PTG_PT_main"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Parabola"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = getattr(scene, "parabola_tube", None)
        if props is None:
            layout.label(text="Settings not registered.", icon='ERROR')
            return

        # ---- Blender version -----------------------------------------------
        box = layout.box()
        box.label(text="Blender %s" % compat.VERSION_STRING, icon='BLENDER')
        warn = compat.version_warning()
        if warn:
            _wrapped(box, warn, 'ERROR')

        # ---- Empties ------------------------------------------------------
        box = layout.box()
        box.label(text="Empties", icon='EMPTY_AXIS')
        s1, s2, errors = core.find_empties(scene)
        col = box.column(align=True)
        col.label(text="S_01 (start): %s" % ("OK" if s1 else "missing"),
                  icon='CHECKMARK' if s1 else 'ERROR')
        col.label(text="S_02 (end): %s" % ("OK" if s2 else "missing"),
                  icon='CHECKMARK' if s2 else 'ERROR')
        for e in errors:
            _wrapped(box, e, 'ERROR')
        if s1 and s2:
            p1, p2 = core.world_location(s1), core.world_location(s2)
            dist = pm.v_len(pm.v_sub(p2, p1))
            horiz = ((p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2) ** 0.5
            col = box.column(align=True)
            col.label(text="Straight distance: %.4f m" % dist)
            col.label(text="Horizontal distance: %.4f m" % horiz)
            if horiz < pm.MIN_HORIZONTAL:
                _wrapped(box, "S_01 and S_02 are vertically aligned: the projecting "
                         "plane is undefined.", 'ERROR')
            elif props.length_mode == 'ARC_LENGTH':
                plane = pm.ProjectingPlane(p1, p2)
                if props.curve_model == 'HOSE':
                    min_len = dist + 2.0 * props.stub_length
                else:
                    min_len = pm.minimum_length(plane, props.stub_length, props.bend_radius)
                ok = props.length > min_len + pm.MIN_EXCESS_LENGTH
                col.label(text="Minimum length: > %.4f m" % min_len,
                          icon='CHECKMARK' if ok else 'ERROR')
            else:
                min_sag = (props.stub_length if props.curve_model == 'HOSE' else
                           pm.minimum_sag(props.stub_length, props.bend_radius))
                ok = props.length > min_sag + pm.MIN_EXCESS_LENGTH
                col.label(text="Minimum sag: > %.4f m" % min_sag,
                          icon='CHECKMARK' if ok else 'ERROR')

        # ---- Curve --------------------------------------------------------
        box = layout.box()
        box.label(text="Curve", icon='CURVE_BEZCURVE')
        box.row().prop(props, "curve_model", expand=True)
        box.row().prop(props, "length_mode", expand=True)
        label = "Total length" if props.length_mode == 'ARC_LENGTH' else "Sag depth"
        box.prop(props, "length", text=label)
        row = box.row(align=True)
        for value, text in ((1.0, "1 m"), (1.5, "1.5 m"), (2.0, "2 m")):
            row.operator("parabola_tube.set_length", text=text).value = value
        col = box.column(align=True)
        if props.curve_model == 'HOSE':
            col.prop(props, "stiffness")
            col.prop(props, "stub_length")
        else:
            box.prop(props, "roundness", slider=True)
            col = box.column(align=True)
            col.prop(props, "stub_length", text="Vertical stub")
            sub = col.row(align=True)
            sub.enabled = props.stub_length > 0.0
            sub.prop(props, "bend_radius")

        # ---- Tube ---------------------------------------------------------
        box = layout.box()
        box.label(text="Tube", icon='MESH_CYLINDER')
        box.prop(props, "diameter")
        row = box.row(align=True)
        row.prop(props, "segments")
        row.prop(props, "sides")
        box.prop(props, "caps")
        box.prop(props, "normalize_uv")
        box.prop(props, "use_default_material")
        sub = box.column()
        sub.enabled = props.use_default_material
        row = sub.row(align=True)
        row.prop(props, "use_checker")
        sub2 = row.row()
        sub2.enabled = props.use_checker
        sub2.prop(props, "checker_scale", text="Scale")

        # ---- Collisions ---------------------------------------------------
        box = layout.box()
        box.prop(props, "avoid_collisions", icon='MOD_PHYSICS')
        sub = box.column(align=True)
        sub.enabled = props.avoid_collisions
        sub.prop(props, "collision_radius")
        sub.prop(props, "collision_clearance")
        sub.prop(props, "max_extension")

        # ---- Display / update ---------------------------------------------
        row = layout.row(align=True)
        row.prop(props, "show_plane", toggle=True)
        row.prop(props, "live_update", toggle=True)

        col = layout.column(align=True)
        big = col.row(align=True)
        big.scale_y = 1.5
        big.operator("parabola_tube.generate", icon='FILE_REFRESH')
        col.operator("parabola_tube.apply_static", icon='CHECKMARK')

        # ---- Status -------------------------------------------------------
        result = core.get_status(scene)
        if result is not None:
            box = layout.box()
            box.label(text="Last result", icon=ICONS.get(result.level, 'INFO'))
            for level, text in result.messages:
                _wrapped(box, text, ICONS.get(level, 'INFO'))
            info = result.info
            if result.ok and "arc_length" in info:
                col = box.column(align=True)
                col.label(text="Total length: %.4f m" % info["arc_length"])
                col.label(text="Curve: %.4f m, %d segments, %d rings" % (
                    info["parabola_length"], info["curve_segments"], info["ring_count"]))
                col.label(text="Sag below lower empty: %.4f m" % info["sag_below_lower"])
                if not info.get("is_hose"):
                    col.label(text="a = %.6g  (vertex %s)" % (
                        info["a"], "inside" if info["vertex_inside"] else "outside span"))
                kv = info.get("vertex_curvature", 0.0)
                col.label(text="Bottom bend radius: %s" % (
                    "flat" if kv < 1e-9 else "%.4f m" % (1.0 / kv)))
                col.label(text="Tightest bend radius: %.4f m" % info["min_bend_radius"])
                m = info.get("metrics", {})
                if m:
                    col.label(text="Plane dev.: %.2e mm" % (m["max_plane_distance"] * 1000))


class PTG_PT_diagnostics(Panel):
    bl_label = "Diagnostics"
    bl_idname = "PTG_PT_diagnostics"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Parabola"
    bl_parent_id = "PTG_PT_main"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.operator("parabola_tube.self_test", icon='CONSOLE')
        _wrapped(layout, "Results are printed to the system console "
                 "(Window > Toggle System Console on Windows).", 'INFO')


classes = (PTG_PT_main, PTG_PT_diagnostics)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
