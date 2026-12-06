# SPDX-License-Identifier: GPL-3.0-or-later
"""Material tab: UV rotation and Material Index (Pass Index) animation.

Ported from STGB Tools 1.2.3 (materials.GMR_OT_RotateUVs and the Material
Pass Animator in passes.py). Identifiers are renamed (stbg_render.*,
Scene.stbg_mpa) so both add-ons can be enabled at the same time.
"""

import uuid
from array import array

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import render_automation as ra


# =============================================================================
# UV ROTATION
# =============================================================================

def editable(id_block):
    return id_block.library is None and getattr(id_block, "override_library", None) is None


class STBG_OT_rotate_uvs(Operator):
    bl_idname = "stbg_render.rotate_uvs"
    bl_label = "Rotate UVs 90°"
    bl_description = ("Rotate the active UV map of the selected meshes 90° counterclockwise "
                      "around its UV bounding-box center. Shared meshes are separated when "
                      "needed so unselected objects stay unchanged")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(
            obj.type == 'MESH' for obj in context.selected_objects)

    def execute(self, context):
        groups = {}
        skipped = 0
        for obj in context.selected_objects:
            if obj.type != 'MESH':
                continue
            mesh = obj.data
            if (not editable(obj) or not editable(mesh) or mesh.is_editmode
                    or mesh.uv_layers.active is None or not mesh.loops):
                skipped += 1
                continue
            groups.setdefault(mesh, []).append(obj)
        if not groups:
            self.report({'WARNING'}, "No selected editable meshes with an active UV map.")
            return {'CANCELLED'}

        rotated = copies = 0
        for original, objects in groups.items():
            # Rotate each shared mesh once. A copy protects unselected users.
            mesh = original
            if original.users > len(objects):
                mesh = original.copy()
                copies += 1
                for obj in objects:
                    obj.data = mesh
            # Attribute access keeps copied UV buffers independent
            # (Blender 4.x implicit sharing).
            uv = mesh.attributes[mesh.uv_layers.active.name].data
            coords = array('f', [0.0]) * (len(uv) * 2)
            uv.foreach_get("vector", coords)
            us, vs = coords[0::2], coords[1::2]
            cu = (min(us) + max(us)) * 0.5
            cv = (min(vs) + max(vs)) * 0.5
            for i in range(0, len(coords), 2):
                u, v = coords[i], coords[i + 1]
                coords[i] = cu - (v - cv)
                coords[i + 1] = cv + (u - cu)
            uv.foreach_set("vector", coords)
            mesh.update()
            rotated += len(objects)

        context.view_layer.update()
        message = f"Rotated the active UV map 90° on {rotated} object(s)"
        if copies:
            message += f"; separated {copies} shared mesh(es)"
        if skipped:
            message += f"; skipped {skipped} mesh(es) without editable UVs"
        self.report({'INFO'}, message)
        return {'FINISHED'}


# =============================================================================
# MATERIAL INDEX ANIMATION (Material Pass Animator)
# =============================================================================

class STBG_MPA_Material(PropertyGroup):
    uid: StringProperty()
    material: PointerProperty(type=bpy.types.Material)
    base_index: IntProperty(name="Base", min=0, max=32767,
                            description="Index used outside the ranges")


def individual_frame(value, field, fallback):
    # Unedited fields inherit the parent range.
    if field in value:
        return int(value[field])
    settings = getattr(value.id_data, "stbg_mpa", None)
    if settings:
        for frame_range in settings.ranges:
            if any(v.as_pointer() == value.as_pointer() for v in frame_range.values):
                return getattr(frame_range, field)
    return fallback


class STBG_MPA_Value(PropertyGroup):
    material_uid: StringProperty()
    enabled: BoolProperty(name="Include Material", default=True,
                          description="Include this material in this range")
    index: IntProperty(name="Pass Index", min=0, max=32767)
    start: IntProperty(name="Start", min=-1048573, max=1048573,
                       get=lambda self: individual_frame(self, 'start', 1),
                       set=lambda self, value: self.__setitem__('start', value))
    end: IntProperty(name="End", min=-1048573, max=1048573,
                     get=lambda self: individual_frame(self, 'end', 24),
                     set=lambda self, value: self.__setitem__('end', value))


class STBG_MPA_Range(PropertyGroup):
    name: StringProperty(name="Name", default="Range")
    start: IntProperty(name="Start", default=1, min=-1048573, max=1048573)
    end: IntProperty(name="End", default=24, min=-1048573, max=1048573)
    apply_all: BoolProperty(name="Same for All Materials", default=True,
                            description="Use this range's Start, End and Pass Index for every "
                                        "listed material; turn off for values per material")
    index: IntProperty(name="Pass Index", min=0, max=32767,
                       description="Pass Index of every listed material in this range")
    values: CollectionProperty(type=STBG_MPA_Value)


class STBG_MPA_Settings(PropertyGroup):
    materials: CollectionProperty(type=STBG_MPA_Material)
    material_active: IntProperty()
    material_picker: PointerProperty(name="Material", type=bpy.types.Material)
    ranges: CollectionProperty(type=STBG_MPA_Range)
    range_active: IntProperty()
    value_active: IntProperty()
    fill_index: IntProperty(name="Index for All", min=0, max=32767)
    outside: EnumProperty(name="Outside Ranges", items=[
        ('BASE', "Return to Base", "Use the base index before, between and after the ranges"),
        ('HOLD', "Hold Last", "Hold the last index in gaps and after the last range"),
    ], default='BASE')
    replace_existing: BoolProperty(
        name="Replace Existing Keys",
        description="Rebuild the whole Pass Index curve of the listed materials; "
                    "other animated properties are kept",
        default=False)


def active_range(settings):
    if 0 <= settings.range_active < len(settings.ranges):
        return settings.ranges[settings.range_active]
    return None


def find_value(frame_range, uid):
    return next((v for v in frame_range.values if v.material_uid == uid), None)


def add_material(settings, material):
    if material is None or any(r.material == material for r in settings.materials):
        return False
    row = settings.materials.add()
    row.uid = uuid.uuid4().hex
    row.material = material
    row.base_index = material.pass_index
    for frame_range in settings.ranges:
        value = frame_range.values.add()
        value.material_uid = row.uid
        value.index = row.base_index
    settings.material_active = len(settings.materials) - 1
    return True


def curve_containers(material):
    """F-Curve containers of this material's slot (legacy and layered Actions)."""
    ad = material.animation_data
    if not ad or not ad.action:
        return []
    action = ad.action
    if getattr(action, "is_action_layered", False):
        slot = ad.action_slot
        if slot is None:
            return []
        result = []
        for layer in action.layers:
            for strip in layer.strips:
                if strip.type == 'KEYFRAME':
                    bag = strip.channelbag(slot)
                    if bag is not None:
                        result.append(bag.fcurves)
        return result
    return [action.fcurves]


def pass_curves(material):
    return [(container, curve) for container in curve_containers(material)
            for curve in container if curve.data_path == 'pass_index']


def material_ranges(settings, uid):
    result = []
    for frame_range in settings.ranges:
        if frame_range.apply_all:
            result.append((frame_range.start, frame_range.end, frame_range.index, frame_range.name))
        else:
            value = find_value(frame_range, uid)
            if value is None:
                raise ValueError(f"Missing material entry in {frame_range.name}.")
            if value.enabled:
                result.append((value.start, value.end, value.index, frame_range.name))
    return sorted(result, key=lambda item: item[0])


def prepare(settings):
    """Validate the whole batch before any animation is changed."""
    if not settings.materials:
        raise ValueError("Add at least one material.")
    if not settings.ranges:
        raise ValueError("Add at least one range.")
    seen = set()
    plans = []
    for row in settings.materials:
        material = row.material
        if material is None:
            raise ValueError("The list contains a deleted material. Remove that row.")
        if material.as_pointer() in seen:
            raise ValueError(f"Duplicate material: {material.name}.")
        seen.add(material.as_pointer())
        ranges = material_ranges(settings, row.uid)
        if not ranges:
            continue
        previous = None
        for start, end, index, name in ranges:
            if end < start:
                raise ValueError(f"{material.name}, {name}: end must be equal to or after start.")
            if previous and start <= previous[1]:
                raise ValueError(f"{material.name}: ranges '{previous[3]}' and '{name}' overlap.")
            previous = (start, end, index, name)
        if not material.is_editable or material.override_library:
            raise ValueError(f"{material.name}: use an editable local material.")
        ad = material.animation_data
        if ad:
            if any(d.data_path == 'pass_index' for d in ad.drivers):
                raise ValueError(f"{material.name}: Pass Index has a driver.")
            if ad.use_tweak_mode or (ad.use_nla and any(not t.mute for t in ad.nla_tracks)):
                raise ValueError(f"{material.name}: mute its NLA tracks and exit Tweak mode.")
            if ad.action and (ad.action_blend_type != 'REPLACE' or ad.action_influence != 1.0):
                raise ValueError(f"{material.name}: its Action must use Replace blending "
                                 f"and influence 1.")
        if pass_curves(material) and not settings.replace_existing:
            raise ValueError(f"{material.name} already has Pass Index keys. "
                             f"Enable 'Replace Existing Keys'.")
        keys = {ranges[0][0] - 1: row.base_index}
        for start, end, index, _name in ranges:
            keys[start] = index
            keys[end] = index
            if settings.outside == 'BASE':
                keys[end + 1] = row.base_index
        plans.append((material, sorted(keys.items())))
    if not plans:
        raise ValueError("Include at least one material in a range.")
    return plans


def generate(settings, scene):
    plans = prepare(settings)
    snapshots = []
    created_actions = []
    frame, subframe = scene.frame_current, scene.frame_subframe
    try:
        # Work on copied Actions: rollback is possible and shared Actions stay intact.
        for material, keys in plans:
            had_ad = material.animation_data is not None
            ad = material.animation_data_create()
            original_action = ad.action
            original_slot = getattr(ad, 'action_slot', None)
            snapshots.append((material, had_ad, original_action, original_slot, material.pass_index))
            if original_action:
                work = original_action.copy()
                work.use_fake_user = False
                created_actions.append(work)
                slot_handle = original_slot.handle if original_slot else None
                ad.action = work
                if slot_handle is not None:
                    ad.action_slot = next(s for s in work.slots if s.handle == slot_handle)
            for container, curve in pass_curves(material):
                container.remove(curve)
            for key_frame, index in keys:
                material.pass_index = index
                if not material.keyframe_insert(data_path='pass_index', frame=key_frame,
                                                group="Material Index"):
                    raise RuntimeError(f"Could not create a keyframe for {material.name}.")
                if ad.action not in created_actions:
                    created_actions.append(ad.action)
            for _container, curve in pass_curves(material):
                curve.extrapolation = 'CONSTANT'
                for point in curve.keyframe_points:
                    point.interpolation = 'CONSTANT'
                curve.update()
            material.update_tag()
        scene.frame_set(frame, subframe=subframe)
    except Exception:
        for material, had_ad, action, slot, original_index in reversed(snapshots):
            ad = material.animation_data
            if ad and ad.action and ad.action not in created_actions and ad.action != action:
                created_actions.append(ad.action)
            ad.action = action
            if slot is not None:
                ad.action_slot = slot
            if not had_ad:
                material.animation_data_clear()
            material.pass_index = original_index
        for action in created_actions:
            if action.users == 0:
                bpy.data.actions.remove(action)
        scene.frame_set(frame, subframe=subframe)
        raise
    # Remove only orphaned originals; other users and fake-user backups remain.
    for action in {s[2] for s in snapshots if s[2] is not None}:
        if action.users == 0:
            bpy.data.actions.remove(action)
    return len(plans), sum(len(keys) for _material, keys in plans)


class STBG_OT_mpa_add_material(Operator):
    bl_idname = "stbg_render.mpa_add_material"
    bl_label = "Add Material"
    bl_description = "Add the chosen material to the list"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.stbg_mpa
        if not add_material(s, s.material_picker):
            self.report({'WARNING'}, "Choose a material that is not already in the list.")
            return {'CANCELLED'}
        s.material_picker = None
        return {'FINISHED'}


class STBG_OT_mpa_add_selected(Operator):
    bl_idname = "stbg_render.mpa_add_selected"
    bl_label = "Add from Selection"
    bl_description = "Add the materials of the selected objects (duplicates are skipped)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        count = 0
        for obj in context.selected_objects:
            for slot in obj.material_slots:
                count += add_material(context.scene.stbg_mpa, slot.material)
        self.report({'INFO'}, f"{count} material(s) added.")
        return {'FINISHED'}


class STBG_OT_mpa_add_finish(Operator):
    bl_idname = "stbg_render.mpa_add_finish"
    bl_label = "Add Finish Material"
    bl_description = ("Add the scene materials whose name contains the finish text of "
                      "Render Automation (e.g. 'Steinberg_Flat')")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        prefs = ra.get_prefs(context)
        wanted = prefs.finish_material.strip() if prefs else ""
        if not wanted:
            self.report({'WARNING'}, "No finish material is set in Render Automation.")
            return {'CANCELLED'}
        mats = {slot.material for obj in context.scene.objects for slot in obj.material_slots
                if ra.material_matches(slot.material, wanted)}
        count = sum(add_material(context.scene.stbg_mpa, m)
                    for m in sorted(mats, key=lambda m: m.name))
        self.report({'INFO'}, f"{count} finish material(s) added.")
        return {'FINISHED'}


class STBG_OT_mpa_remove_material(Operator):
    bl_idname = "stbg_render.mpa_remove_material"
    bl_label = "Remove Material from List"
    bl_description = "Remove the row; the material and its keyframes are not deleted"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.stbg_mpa
        if not 0 <= s.material_active < len(s.materials):
            return {'CANCELLED'}
        uid = s.materials[s.material_active].uid
        for frame_range in s.ranges:
            for i in reversed(range(len(frame_range.values))):
                if frame_range.values[i].material_uid == uid:
                    frame_range.values.remove(i)
        s.materials.remove(s.material_active)
        s.material_active = max(0, min(s.material_active, len(s.materials) - 1))
        return {'FINISHED'}


class STBG_OT_mpa_add_range(Operator):
    bl_idname = "stbg_render.mpa_add_range"
    bl_label = "Add Range"
    bl_description = ("Append a range after the last one, as long as the timeline "
                      "(Start to End, both included)")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.stbg_mpa
        source = active_range(s)
        duration = max(1, context.scene.frame_end - context.scene.frame_start + 1)
        values = {v.material_uid: (v.index, v.start, v.end, v.enabled)
                  for v in source.values} if source else {}
        try:
            schedules = {m.uid: material_ranges(s, m.uid) for m in s.materials}
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        ends = [span[1] for spans in schedules.values() for span in spans]
        start = max(ends, default=max((r.end for r in s.ranges),
                                      default=context.scene.frame_start - 1)) + 1
        individual = {}
        for material in s.materials:
            local_start = max((r[1] for r in schedules[material.uid]), default=start - 1) + 1
            individual[material.uid] = (local_start, local_start + duration - 1)
        if max([start + duration - 1] + [v[1] for v in individual.values()]) > 1048573:
            self.report({'ERROR'}, "The new range exceeds the frame limit.")
            return {'CANCELLED'}
        apply_all = source.apply_all if source else True
        row = s.ranges.add()
        row.name = f"Range {len(s.ranges)}"
        row.start, row.end = start, start + duration - 1
        row.apply_all = apply_all
        row.index = (source.index + 1) if source else s.fill_index
        for material in s.materials:
            value = row.values.add()
            value.material_uid = material.uid
            old = values.get(material.uid)
            value.index = old[0] if old else material.base_index
            value.enabled = old[3] if old else True
            if source and not apply_all:
                value.start, value.end = individual[material.uid]
        s.range_active = len(s.ranges) - 1
        return {'FINISHED'}


class STBG_OT_mpa_remove_range(Operator):
    bl_idname = "stbg_render.mpa_remove_range"
    bl_label = "Remove Range"
    bl_description = "Remove the range; generate again to update the keyframes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.stbg_mpa
        if active_range(s) is None:
            return {'CANCELLED'}
        s.ranges.remove(s.range_active)
        s.range_active = max(0, min(s.range_active, len(s.ranges) - 1))
        return {'FINISHED'}


class STBG_OT_mpa_fill(Operator):
    bl_idname = "stbg_render.mpa_fill"
    bl_label = "Fill All"
    bl_description = "Give every material of this range the same Pass Index"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.stbg_mpa
        frame_range = active_range(s)
        if frame_range is None:
            return {'CANCELLED'}
        frame_range.index = s.fill_index
        for value in frame_range.values:
            value.index = s.fill_index
        return {'FINISHED'}


class STBG_OT_mpa_generate(Operator):
    bl_idname = "stbg_render.mpa_generate"
    bl_label = "Generate Keyframes"
    bl_description = "Create constant Pass Index keyframes for all listed materials"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            count, keys = generate(context.scene.stbg_mpa, context.scene)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f"{count} material(s) animated; {keys} constant keyframes.")
        return {'FINISHED'}


# =============================================================================
# UI
# =============================================================================

class STBG_UL_mpa_materials(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        row = layout.split(factor=0.75, align=True)
        row.label(text=item.material.name if item.material else "Deleted material",
                  icon='MATERIAL' if item.material else 'ERROR')
        row.label(text=f"Base {item.base_index}")


class STBG_UL_mpa_ranges(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False)
        if item.apply_all:
            row.label(text=f"{item.start}–{item.end}  ·  {item.index}")
        else:
            row.label(text="per material")


class STBG_UL_mpa_values(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        material = next((m.material for m in context.scene.stbg_mpa.materials
                         if m.uid == item.material_uid), None)
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        sub = row.row(align=True)
        sub.enabled = item.enabled
        sub.label(text=material.name if material else "Deleted material", icon='MATERIAL')
        sub.label(text=f"{item.start}–{item.end}  ·  {item.index}")


class STBG_PanelBase:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "STBG_Render"


def selected(collection, index):
    return collection[index] if 0 <= index < len(collection) else None


def span(layout, data):
    row = layout.row(align=True)
    row.alert = data.end < data.start
    row.prop(data, "start")
    row.prop(data, "end")


class STBG_PT_material(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_material"
    bl_label = "Material"

    def draw(self, context):
        ra.ui_note(self.layout, "Prepare the imported models: turn UVs and animate the "
                                "finish (Material Pass Index) per frame range.")


class STBG_PT_uv(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_uv"
    bl_label = "01   UV Rotation"
    bl_parent_id = "STBG_PT_material"

    def draw(self, context):
        layout = self.layout
        meshes = [o for o in context.selected_objects if o.type == 'MESH']
        ready = [o for o in meshes if o.data.uv_layers.active]
        layout.label(text=f"{len(meshes)} mesh(es) selected  ·  {len(ready)} with UVs")
        ra.ui_action(layout, STBG_OT_rotate_uvs.bl_idname, "Rotate UVs 90°", 'FILE_REFRESH',
                     enabled=bool(ready) and context.mode == 'OBJECT', big=True)
        if context.mode != 'OBJECT':
            ra.ui_note(layout, "Switch to Object Mode to rotate.", icon='INFO')
        elif not meshes:
            ra.ui_note(layout, "Select one or more mesh objects.")
        else:
            ra.ui_note(layout, "Rotates the active UV map around its center. "
                               "Undo is available.")


class STBG_PT_mpa_materials(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_mpa_materials"
    bl_label = "02   Index Materials"
    bl_parent_id = "STBG_PT_material"

    def draw(self, context):
        layout = self.layout
        s = context.scene.stbg_mpa
        row = layout.row(align=True)
        row.prop(s, "material_picker", text="")
        row.operator(STBG_OT_mpa_add_material.bl_idname, text="", icon='ADD')
        row = layout.row(align=True)
        row.operator(STBG_OT_mpa_add_finish.bl_idname, text="Finish Material")
        row.operator(STBG_OT_mpa_add_selected.bl_idname, text="From Selection")
        if not s.materials:
            ra.ui_note(layout, "Add the finish material, or the materials of the "
                               "selected objects.")
            return
        row = layout.row()
        row.template_list("STBG_UL_mpa_materials", "", s, "materials", s, "material_active",
                          rows=3)
        row.column().operator(STBG_OT_mpa_remove_material.bl_idname, text="", icon='REMOVE')
        current = selected(s.materials, s.material_active)
        if current:
            layout.prop(current, "base_index", text="Base Index")


class STBG_PT_mpa_ranges(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_mpa_ranges"
    bl_label = "03   Frame Ranges"
    bl_parent_id = "STBG_PT_material"

    def draw(self, context):
        layout = self.layout
        s = context.scene.stbg_mpa
        if not s.materials:
            ra.ui_note(layout, "Add materials before creating a range.")
            return
        duration = max(1, context.scene.frame_end - context.scene.frame_start + 1)
        ra.ui_note(layout, f"A new range is {duration} frame(s) long (timeline length).")
        row = layout.row()
        row.template_list("STBG_UL_mpa_ranges", "", s, "ranges", s, "range_active", rows=3)
        col = row.column(align=True)
        col.operator(STBG_OT_mpa_add_range.bl_idname, text="", icon='ADD')
        col.operator(STBG_OT_mpa_remove_range.bl_idname, text="", icon='REMOVE')
        current = active_range(s)
        if current is None:
            ra.ui_note(layout, "Add a range to set frames and Pass Index.")
            return
        box = layout.box()
        box.prop(current, "apply_all")
        if current.apply_all:
            span(box, current)
            box.prop(current, "index")
            prefs = ra.get_prefs(context)
            if prefs:
                hit = next((f for f in prefs.finish_map if f.index == current.index), None)
                if hit is not None:
                    ra.ui_note(box, f"Finish suffix: '{hit.suffix}'", icon='CHECKMARK')
        else:
            box.template_list("STBG_UL_mpa_values", "", current, "values", s, "value_active",
                              rows=3)
            value = selected(current.values, s.value_active)
            if value:
                sub = box.column()
                sub.enabled = value.enabled
                span(sub, value)
                sub.prop(value, "index")
            row = box.row(align=True)
            row.prop(s, "fill_index", text="Index")
            row.operator(STBG_OT_mpa_fill.bl_idname, icon='COPYDOWN')


class STBG_PT_mpa_keys(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_mpa_keys"
    bl_label = "04   Build Animation"
    bl_parent_id = "STBG_PT_material"

    def draw(self, context):
        layout = self.layout
        s = context.scene.stbg_mpa
        layout.label(text=f"{len(s.materials)} material(s)  ·  {len(s.ranges)} range(s)")
        layout.prop(s, "outside")
        layout.prop(s, "replace_existing")
        ra.ui_action(layout, STBG_OT_mpa_generate.bl_idname, "Generate Keyframes", 'KEY_HLT',
                     enabled=bool(s.materials and s.ranges), big=True)
        ra.ui_note(layout, "Constant keys: the Pass Index jumps at each range. "
                           "Generate again after editing.")


classes = (
    STBG_OT_rotate_uvs,
    STBG_MPA_Material, STBG_MPA_Value, STBG_MPA_Range, STBG_MPA_Settings,
    STBG_OT_mpa_add_material, STBG_OT_mpa_add_selected, STBG_OT_mpa_add_finish,
    STBG_OT_mpa_remove_material, STBG_OT_mpa_add_range, STBG_OT_mpa_remove_range,
    STBG_OT_mpa_fill, STBG_OT_mpa_generate,
    STBG_UL_mpa_materials, STBG_UL_mpa_ranges, STBG_UL_mpa_values,
    STBG_PT_material, STBG_PT_uv, STBG_PT_mpa_materials, STBG_PT_mpa_ranges,
    STBG_PT_mpa_keys,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.stbg_mpa = PointerProperty(type=STBG_MPA_Settings)


def unregister():
    if hasattr(bpy.types.Scene, "stbg_mpa"):
        del bpy.types.Scene.stbg_mpa
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
