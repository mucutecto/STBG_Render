# SPDX-License-Identifier: GPL-3.0-or-later
"""Export tab: save every rendered frame into the folders of a preset.

Right after Render Automation has given a frame its final name, the PNG is
moved into the first PNG folder of the preset ("Original"): one version only.
When the whole render has ended, the crops of every frame are written (one
file per timer step, so Blender stays usable). All folders sit inside the
output folder:

  Original                PNG, as rendered                 ..._st1_q_o.png
  Steinberg               JPG, centre crop 3550 x 3550     ..._st1_q.jpg
  2500x2500 Reuter        JPG, centre crop 2500 x 2500     ..._m1_q.jpg
  2665x3550 Hochkante     JPG, centre crop 2665 x 3550     ..._st1_q.jpg

Crops are cut equally from all edges towards the centre (no scaling).
Transparent pixels become white in JPG files. The pixel density of the
rendered file (300 ppi) is kept. Presets can be added, duplicated and edited;
they live in the add-on preferences.

Image work uses the OpenImageIO module that ships with Blender; it runs in
the render_write handler and reads no Blender data (a plain snapshot of the
preset is taken when the render starts).
"""

import os
import shutil

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import render_automation as ra

# Folder, format, width, height, remove suffix, find, replace.
DEFAULT_PRESET = ("Steinberg", (
    ("Original", 'PNG', 0, 0, "", "", ""),
    ("Steinberg", 'JPEG', 3550, 3550, "_o", "", ""),
    ("2500x2500 Reuter", 'JPEG', 2500, 2500, "_o", "_st", "_m"),
    ("2665x3550 Hochkante", 'JPEG', 2665, 3550, "_o", "", ""),
))
EXAMPLE_FINISH = "_S"


def _dirty(self, context):
    ra.mark_prefs_dirty(self, context)


# =============================================================================
# SETTINGS
# =============================================================================

class STBG_ExportOutput(PropertyGroup):
    use: BoolProperty(name="Use", description="Write this folder", default=True,
                      update=_dirty)
    folder: StringProperty(name="Folder", description="Sub-folder of the output folder",
                           default="New Folder", update=_dirty)
    file_format: EnumProperty(
        name="Format",
        items=(('PNG', "PNG", "PNG, 16 bit like the render, with alpha"),
               ('JPEG', "JPG", "JPEG, 8 bit, transparent pixels become white")),
        default='JPEG', update=_dirty)
    width: IntProperty(name="Width", description="Crop width in pixels (0 = full width)",
                       min=0, default=0, subtype='PIXEL', update=_dirty)
    height: IntProperty(name="Height", description="Crop height in pixels (0 = full height)",
                        min=0, default=0, subtype='PIXEL', update=_dirty)
    quality: IntProperty(name="Quality", description="JPEG quality", min=1, max=100,
                         default=95, subtype='PERCENTAGE', update=_dirty)
    remove_suffix: StringProperty(
        name="Remove Suffix", description="Removed from the end of the name, e.g. '_o'",
        default="", update=_dirty)
    find: StringProperty(name="Replace", description="Text in the name to replace, "
                         "e.g. '_st'", default="", update=_dirty)
    replace: StringProperty(name="With", description="Replacement, e.g. '_m'",
                            default="", update=_dirty)


class STBG_ExportPreset(PropertyGroup):
    name: StringProperty(name="Name", default="Preset", update=_dirty)
    outputs: CollectionProperty(type=STBG_ExportOutput)
    active_output: IntProperty(default=0)


class STBG_ExportSettings(PropertyGroup):
    enabled: BoolProperty(
        name="Export When Rendering",
        description="After every rendered frame, write the folders of the active preset "
                    "inside the output folder",
        default=True, update=_dirty)
    keep_source: BoolProperty(
        name="Keep File in Output Folder",
        description="Also keep the rendered PNG directly in the output folder",
        default=False, update=_dirty)
    presets: CollectionProperty(type=STBG_ExportPreset)
    active_preset: IntProperty(default=0, update=_dirty)


def get_settings(context=None):
    prefs = ra.get_prefs(context)
    return getattr(prefs, "export", None) if prefs else None


def active(collection, index):
    return collection[index] if 0 <= index < len(collection) else None


def fill_output(out, folder, fmt, width, height, remove, find, replace):
    out.folder, out.file_format = folder, fmt
    out.width, out.height = width, height
    out.remove_suffix, out.find, out.replace = remove, find, replace


def add_default_preset(settings):
    name, outputs = DEFAULT_PRESET
    preset = settings.presets.add()
    preset.name = name
    for row in outputs:
        fill_output(preset.outputs.add(), *row)
    return preset


# =============================================================================
# NAMES AND IMAGES (no Blender data: safe in the render thread)
# =============================================================================

def output_stem(stem, cfg):
    suffix = cfg["remove_suffix"]
    if suffix and stem.endswith(suffix):
        stem = stem[:-len(suffix)]
    if cfg["find"]:
        stem = stem.replace(cfg["find"], cfg["replace"])
    return stem


def output_name(stem, cfg):
    return output_stem(stem, cfg) + (".png" if cfg["format"] == 'PNG' else ".jpg")


def is_plain_copy(cfg):
    return cfg["format"] == 'PNG' and not cfg["width"] and not cfg["height"]


def snapshot(prefs, ignore_enabled=False):
    """Plain dict of the active preset, or None when exporting is off."""
    settings = getattr(prefs, "export", None)
    if settings is None or not (settings.enabled or ignore_enabled):
        return None
    if not settings.presets:
        add_default_preset(settings)
        settings.active_preset = 0
    preset = active(settings.presets, settings.active_preset)
    if preset is None:
        return None
    outputs = [dict(folder=o.folder.strip(), format=o.file_format, width=o.width,
                    height=o.height, quality=o.quality, remove_suffix=o.remove_suffix,
                    find=o.find, replace=o.replace)
               for o in preset.outputs if o.use and o.folder.strip()]
    if not outputs:
        return None
    # Crop sizes are meant for the base resolution of Global Parameters
    # (4550 x 4550); a render of another size gets proportional crops.
    gp = getattr(prefs, "global_params", None)
    base = (gp.resolution_x, gp.resolution_y) if gp else None
    return dict(preset=preset.name, keep_source=settings.keep_source, outputs=outputs,
                base=base)


def snapshot_any(prefs):
    """Like snapshot(), also when Export When Rendering is off."""
    return snapshot(prefs, ignore_enabled=True)


def _write_crop(src_buf, cfg, path):
    import OpenImageIO as oiio
    spec = src_buf.spec()
    width = cfg["width"] or spec.width
    height = cfg["height"] or spec.height
    if width > spec.width or height > spec.height:
        return (f"{cfg['folder']}: the render ({spec.width} x {spec.height}) is smaller "
                f"than {width} x {height}")
    x0 = spec.x + (spec.width - width) // 2
    y0 = spec.y + (spec.height - height) // 2
    buf = oiio.ImageBufAlgo.cut(src_buf, oiio.ROI(x0, x0 + width, y0, y0 + height))
    if cfg["format"] == 'JPEG':
        if spec.nchannels >= 4:
            white = oiio.ImageBufAlgo.fill((1.0, 1.0, 1.0, 1.0),
                                           oiio.ROI(0, width, 0, height, 0, 1, 0, 4))
            buf = oiio.ImageBufAlgo.over(buf, white)
        buf = oiio.ImageBufAlgo.channels(buf, (0, 1, 2))
        buf.specmod().attribute("compression", "jpeg:%d" % cfg["quality"])
        fmt = "uint8"
    else:
        fmt = spec.format
    for key in ("XResolution", "YResolution"):
        value = spec.get_float_attribute(key, 0.0)
        if value:
            buf.specmod().attribute(key, value)
    # The PNG reader reports "inch", but the JPEG writer only stores the
    # pixel density with "in" or "cm" (otherwise viewers show 72 dpi).
    unit = spec.get_string_attribute("ResolutionUnit", "").lower()
    unit = {"inch": "in", "inches": "in", "centimeter": "cm"}.get(unit, unit or "in")
    buf.specmod().attribute("ResolutionUnit", unit)
    if not buf.write(path, fmt):
        return f"{cfg['folder']}: {buf.geterror() or oiio.geterror()}"
    return None


def original_output(config):
    """The output that receives the rendered PNG itself (first plain PNG)."""
    return next((c for c in config["outputs"] if is_plain_copy(c)), None)


def process(config, path, overwrite):
    """render_write (render thread): move the rendered PNG into the original
    folder ('Original'), so there is only one version of it. The crops are
    made after the whole render (finish()).
    Returns (final path of the rendered file, [], problems)."""
    cfg = original_output(config)
    if cfg is None:
        return path, [], []
    root = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    folder = os.path.join(root, cfg["folder"])
    try:
        os.makedirs(folder, exist_ok=True)
        dst = ra.unique_path(os.path.join(folder, output_name(stem, cfg)), overwrite)
        if config["keep_source"]:
            shutil.copy2(path, dst)
            return path, [], []
        os.replace(path, dst)
        return dst, [], []
    except OSError as exc:
        return path, [], [f"{cfg['folder']}: {exc}"]


def export_root(path, config):
    """Folder that holds the preset folders for a rendered file."""
    folder = os.path.dirname(path)
    cfg = original_output(config)
    if cfg and os.path.basename(os.path.normpath(folder)).lower() == cfg["folder"].lower():
        return os.path.dirname(folder)
    return folder


def scaled(cfg, spec, base, notes):
    """Crop size for this render: as set when the render has the base
    resolution, proportional otherwise (e.g. a 1000 px test render)."""
    if not base or (spec.width, spec.height) == tuple(base) or not (cfg["width"] or cfg["height"]):
        return cfg
    fx, fy = spec.width / base[0], spec.height / base[1]
    cfg = dict(cfg)
    if cfg["width"]:
        cfg["width"] = max(1, min(spec.width, round(cfg["width"] * fx)))
    if cfg["height"]:
        cfg["height"] = max(1, min(spec.height, round(cfg["height"] * fy)))
    notes.add(f"renders are {spec.width} x {spec.height} px, not {base[0]} x {base[1]}: "
              f"crops made proportionally")
    return cfg


def export_file(config, path, overwrite):
    """Write every folder of the preset except the original for one file.
    Returns (written paths, problems)."""
    root = export_root(path, config)
    stem = os.path.splitext(os.path.basename(path))[0]
    original = original_output(config)
    others = [c for c in config["outputs"] if c is not original]
    written, problems, notes = [], [], set()
    if not others:
        return written, problems

    def target(cfg):
        folder = os.path.join(root, cfg["folder"])
        os.makedirs(folder, exist_ok=True)
        return ra.unique_path(os.path.join(folder, output_name(stem, cfg)), overwrite)

    src_buf = None
    for cfg in others:
        try:
            if is_plain_copy(cfg):
                dst = target(cfg)
                shutil.copy2(path, dst)
                written.append(dst)
                continue
            if src_buf is None:
                import OpenImageIO as oiio
                src_buf = oiio.ImageBuf(path)
                src_buf.read(force=True)
                if src_buf.has_error:
                    raise RuntimeError(src_buf.geterror())
            spec = src_buf.spec()
            cfg = scaled(cfg, spec, config.get("base"), notes)
            width, height = cfg["width"] or spec.width, cfg["height"] or spec.height
            if width > spec.width or height > spec.height:
                problems.append(f"{cfg['folder']}: {os.path.basename(path)} is only "
                                f"{spec.width} x {spec.height} px, smaller than the crop "
                                f"{width} x {height} (check the resolution and its %)")
                continue
            dst = target(cfg)
            error = _write_crop(src_buf, cfg, dst)
            if error:
                problems.append(error)
            else:
                written.append(dst)
        except Exception as exc:  # noqa: BLE001 - reported to the user
            problems.append(f"{cfg['folder']}: {os.path.basename(path)}: {exc}")
    _QUEUE["notes"].update(notes)
    return written, problems


# Crops after the render: one file per timer step, so Blender stays usable.
_QUEUE = {"items": [], "written": 0, "problems": [], "total": 0, "config": None,
          "overwrite": True, "notes": set()}


def _summary():
    q = _QUEUE
    text = (f"Export ({q['config']['preset']}): {q['total']} file(s) cropped, "
            f"{q['written']} file(s) written.")
    if q["notes"]:
        text += " Note: " + "; ".join(sorted(q["notes"])) + "."
    if q["problems"]:
        shown = q["problems"][:3]
        more = len(q["problems"]) - len(shown)
        text += " Problems: " + " | ".join(shown) + (f" (+{more} more)" if more else "")
    return text


def _crop_tick():
    q = _QUEUE
    try:
        if not q["items"]:
            ra.set_status(bpy.context, _summary(), is_error=bool(q["problems"]))
            print("STBG_Render:", _summary())
            ra.tag_redraw_all(bpy.context)
            return None
        path = q["items"].pop(0)
        written, problems = export_file(q["config"], path, q["overwrite"])
        q["written"] += len(written)
        q["problems"].extend(problems)
        done = q["total"] - len(q["items"])
        ra.set_status(bpy.context, f"Export: cropping {done} of {q['total']}  ·  "
                                   f"{os.path.basename(path)}")
        ra.tag_redraw_all(bpy.context)
    except Exception as exc:  # noqa: BLE001 - a timer must not raise
        q["problems"].append(str(exc))
    return 0.01


def crops_running():
    return bpy.app.timers.is_registered(_crop_tick)


def start_crops(config, paths, overwrite):
    """Crop the files: at once in a background Blender (batch), otherwise
    step by step with a timer. Returns a status text in background mode."""
    paths = [p for p in paths if p.lower().endswith(".png") and os.path.isfile(p)]
    if not config or not paths:
        return None
    if crops_running():
        _QUEUE["items"].extend(paths)
        _QUEUE["total"] += len(paths)
        return None
    _QUEUE.update(items=list(paths), written=0, problems=[], total=len(paths),
                  config=config, overwrite=overwrite, notes=set())
    if bpy.app.background:
        while _QUEUE["items"]:
            written, problems = export_file(config, _QUEUE["items"].pop(0), overwrite)
            _QUEUE["written"] += len(written)
            _QUEUE["problems"].extend(problems)
        return _summary()
    bpy.app.timers.register(_crop_tick, first_interval=0.2)
    return None


def finish(config, paths, overwrite):
    """Called by Render Automation when the whole render has ended."""
    return start_crops(config, paths, overwrite)


# =============================================================================
# OPERATORS
# =============================================================================

class STBG_OT_export_preset_add(Operator):
    bl_idname = "stbg_render.export_preset_add"
    bl_label = "Add Preset"
    bl_description = "New preset with an Original folder (PNG, as rendered)"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        s = get_settings(context)
        preset = s.presets.add()
        preset.name = "Preset %d" % len(s.presets)
        fill_output(preset.outputs.add(), "Original", 'PNG', 0, 0, "", "", "")
        s.active_preset = len(s.presets) - 1
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_preset_copy(Operator):
    bl_idname = "stbg_render.export_preset_copy"
    bl_label = "Duplicate Preset"
    bl_description = "Copy the active preset, to change it without losing the original"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active(s.presets, s.active_preset) is not None

    def execute(self, context):
        s = get_settings(context)
        src = s.presets[s.active_preset]
        preset = s.presets.add()
        preset.name = src.name + " copy"
        for o in src.outputs:
            new = preset.outputs.add()
            for key in ("use", "folder", "file_format", "width", "height", "quality",
                        "remove_suffix", "find", "replace"):
                setattr(new, key, getattr(o, key))
        s.active_preset = len(s.presets) - 1
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_preset_remove(Operator):
    bl_idname = "stbg_render.export_preset_remove"
    bl_label = "Remove Preset"
    bl_description = "Remove the active preset"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active(s.presets, s.active_preset) is not None

    def execute(self, context):
        s = get_settings(context)
        s.presets.remove(s.active_preset)
        s.active_preset = max(0, min(s.active_preset, len(s.presets) - 1))
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_preset_default(Operator):
    bl_idname = "stbg_render.export_preset_default"
    bl_label = "Add Steinberg Preset"
    bl_description = ("Original (PNG), Steinberg 3550 x 3550, 2500x2500 Reuter and "
                      "2665x3550 Hochkante (JPG)")
    bl_options = {'INTERNAL'}

    def execute(self, context):
        s = get_settings(context)
        add_default_preset(s)
        s.active_preset = len(s.presets) - 1
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_output_add(Operator):
    bl_idname = "stbg_render.export_output_add"
    bl_label = "Add Folder"
    bl_description = "Add a folder to the active preset"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active(s.presets, s.active_preset) is not None

    def execute(self, context):
        s = get_settings(context)
        preset = s.presets[s.active_preset]
        out = preset.outputs.add()
        fill_output(out, "New Folder", 'JPEG', 2500, 2500, "_o", "", "")
        preset.active_output = len(preset.outputs) - 1
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_output_remove(Operator):
    bl_idname = "stbg_render.export_output_remove"
    bl_label = "Remove Folder"
    bl_description = "Remove the selected folder from the preset"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        preset = s and active(s.presets, s.active_preset)
        return bool(preset) and active(preset.outputs, preset.active_output) is not None

    def execute(self, context):
        s = get_settings(context)
        preset = s.presets[s.active_preset]
        preset.outputs.remove(preset.active_output)
        preset.active_output = max(0, min(preset.active_output, len(preset.outputs) - 1))
        ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_output_move(Operator):
    bl_idname = "stbg_render.export_output_move"
    bl_label = "Move Folder"
    bl_description = "Move the selected folder up or down"
    bl_options = {'INTERNAL'}

    direction: EnumProperty(items=(('UP', "Up", ""), ('DOWN', "Down", "")))

    def execute(self, context):
        s = get_settings(context)
        preset = active(s.presets, s.active_preset)
        if preset is None:
            return {'CANCELLED'}
        i = preset.active_output
        j = i - 1 if self.direction == 'UP' else i + 1
        if 0 <= j < len(preset.outputs):
            preset.outputs.move(i, j)
            preset.active_output = j
            ra.mark_prefs_dirty(None, context)
        return {'FINISHED'}


class STBG_OT_export_existing(Operator):
    bl_idname = "stbg_render.export_existing"
    bl_label = "Crop Existing Renders"
    bl_description = ("Make the preset folders for PNG renders that already exist: pick "
                      "the folder with the PNG files (e.g. Original). The folders are "
                      "created next to it")
    bl_options = {'INTERNAL'}

    directory: StringProperty(subtype='DIR_PATH')
    filter_folder: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return not crops_running()

    def invoke(self, context, event):
        prefs = ra.get_prefs(context)
        folder = ra.abs_dir(prefs.output_folder)
        config = snapshot_any(prefs)
        cfg = original_output(config) if config else None
        if folder and cfg and os.path.isdir(os.path.join(folder, cfg["folder"])):
            folder = os.path.join(folder, cfg["folder"])
        self.directory = (folder or "") + os.sep if folder else ""
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        prefs = ra.get_prefs(context)
        config = snapshot_any(prefs)
        if config is None:
            self.report({'ERROR'}, "The active preset has no folder")
            return {'CANCELLED'}
        folder = bpy.path.abspath(self.directory)
        if not os.path.isdir(folder):
            self.report({'ERROR'}, "Folder not found")
            return {'CANCELLED'}
        paths = sorted(os.path.join(folder, f) for f in os.listdir(folder)
                       if f.lower().endswith(".png"))
        if not paths:
            self.report({'WARNING'}, "No PNG files in this folder")
            return {'CANCELLED'}
        note = start_crops(config, paths, prefs.overwrite)
        ra.set_status(context, note or f"Export: cropping {len(paths)} file(s) from {folder}")
        return {'FINISHED'}


class STBG_OT_export_open_folder(Operator):
    bl_idname = "stbg_render.export_open_folder"
    bl_label = "Open Output Folder"
    bl_description = "Open the output folder in the file browser"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        folder = ra.abs_dir(ra.get_prefs(context).output_folder)
        if not folder or not os.path.isdir(folder):
            self.report({'WARNING'}, "The output folder does not exist yet")
            return {'CANCELLED'}
        bpy.ops.wm.path_open(filepath=folder)
        return {'FINISHED'}


# =============================================================================
# UI
# =============================================================================

class STBG_UL_export_presets(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname,
                  index=0):
        layout.prop(item, "name", text="", emboss=False, icon='PRESET')


class STBG_UL_export_outputs(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname,
                  index=0):
        row = layout.row(align=True)
        row.prop(item, "use", text="")
        row.label(text=item.folder or "(no name)", icon='FILE_FOLDER')


class STBG_PanelBase:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "STBG_Render"


def example_stem(context):
    prefs = ra.get_prefs(context)
    model = context.scene.ra_model_name.strip() or "100_1830_0"
    name = ra.build_file_name(prefs, model, EXAMPLE_FINISH, "1")
    return os.path.splitext(name)[0]


class STBG_PT_export(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_export"
    bl_label = "Export"

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        if s is None:
            layout.label(text="Preferences not available.", icon='ERROR')
            return
        layout.prop(s, "enabled")
        ra.ui_note(layout, "Every rendered frame is written into the folders of the "
                           "active preset, inside the output folder.")


class STBG_PT_export_presets(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_export_presets"
    bl_label = "01   Preset"
    bl_parent_id = "STBG_PT_export"

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        row = layout.row()
        row.template_list("STBG_UL_export_presets", "", s, "presets", s, "active_preset",
                          rows=2)
        col = row.column(align=True)
        col.operator(STBG_OT_export_preset_add.bl_idname, text="", icon='ADD')
        col.operator(STBG_OT_export_preset_remove.bl_idname, text="", icon='REMOVE')
        col.separator()
        col.operator(STBG_OT_export_preset_copy.bl_idname, text="", icon='DUPLICATE')
        if not s.presets:
            ra.ui_action(layout, STBG_OT_export_preset_default.bl_idname,
                         "Add Steinberg Preset", 'PRESET_NEW')


class STBG_PT_export_folders(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_export_folders"
    bl_label = "02   Folders"
    bl_parent_id = "STBG_PT_export"

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active(s.presets, s.active_preset) is not None

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        preset = s.presets[s.active_preset]
        row = layout.row()
        row.template_list("STBG_UL_export_outputs", "", preset, "outputs", preset,
                          "active_output", rows=4)
        col = row.column(align=True)
        col.operator(STBG_OT_export_output_add.bl_idname, text="", icon='ADD')
        col.operator(STBG_OT_export_output_remove.bl_idname, text="", icon='REMOVE')
        col.separator()
        col.operator(STBG_OT_export_output_move.bl_idname, text="",
                     icon='TRIA_UP').direction = 'UP'
        col.operator(STBG_OT_export_output_move.bl_idname, text="",
                     icon='TRIA_DOWN').direction = 'DOWN'

        out = active(preset.outputs, preset.active_output)
        if out is None:
            return
        box = layout.box()
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(out, "folder")
        col.prop(out, "file_format", expand=True)
        sub = col.column(align=True)
        sub.prop(out, "width", text="Crop Width")
        sub.prop(out, "height", text="Height")
        if out.file_format == 'JPEG':
            col.prop(out, "quality")
        col.prop(out, "remove_suffix")
        sub = col.column(align=True)
        sub.prop(out, "find")
        sub.prop(out, "replace")
        ra.ui_note(box, "Crop: cut equally from every edge towards the centre. "
                        "0 = full size. Sizes are for renders at the Global Parameters "
                        "resolution; smaller test renders get proportional crops.")


class STBG_PT_export_result(STBG_PanelBase, Panel):
    bl_idname = "STBG_PT_export_result"
    bl_label = "03   Result"
    bl_parent_id = "STBG_PT_export"

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return s is not None and active(s.presets, s.active_preset) is not None

    def draw(self, context):
        layout = self.layout
        s = get_settings(context)
        preset = s.presets[s.active_preset]
        prefs = ra.get_prefs(context)
        stem = example_stem(context)
        folder = ra.abs_dir(prefs.output_folder)
        layout.label(text=("Inside " + os.path.basename(os.path.normpath(folder))) if folder
                     else "Output folder (not set)", icon='FILEBROWSER')
        col = layout.column(align=True)
        for o in preset.outputs:
            if not o.use or not o.folder.strip():
                continue
            cfg = dict(remove_suffix=o.remove_suffix, find=o.find, replace=o.replace,
                       format=o.file_format)
            col.label(text=o.folder.strip(), icon='FILE_FOLDER')
            row = col.row()
            row.separator(factor=2.0)
            row.label(text=output_name(stem, cfg), icon='FILE_IMAGE')
        layout.prop(s, "keep_source")
        ra.ui_note(layout, "The render goes straight into the first PNG folder. The crops "
                           "are made when the whole render has finished.")
        layout.operator(STBG_OT_export_existing.bl_idname, icon='IMAGE_DATA')
        layout.operator(STBG_OT_export_open_folder.bl_idname, icon='FILEBROWSER')


property_classes = (STBG_ExportOutput, STBG_ExportPreset, STBG_ExportSettings)

classes = (
    STBG_OT_export_preset_add, STBG_OT_export_preset_copy, STBG_OT_export_preset_remove,
    STBG_OT_export_preset_default, STBG_OT_export_output_add, STBG_OT_export_output_remove,
    STBG_OT_export_output_move, STBG_OT_export_existing, STBG_OT_export_open_folder,
    STBG_UL_export_presets, STBG_UL_export_outputs,
    STBG_PT_export, STBG_PT_export_presets, STBG_PT_export_folders, STBG_PT_export_result,
)


def register_properties():
    """Before Render Automation registers: its preferences hold the presets."""
    for cls in property_classes:
        bpy.utils.register_class(cls)
    ra.RA_AddonPreferences.__annotations__["export"] = PointerProperty(
        type=STBG_ExportSettings)


def unregister_properties():
    for cls in reversed(property_classes):
        bpy.utils.unregister_class(cls)


def _init_default_preset():
    s = get_settings()
    if s is not None and not s.presets:
        add_default_preset(s)
        s.active_preset = 0
        ra.mark_prefs_dirty()
    return None


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    ra.AFTER_WRITE["snapshot"] = snapshot
    ra.AFTER_WRITE["process"] = process
    ra.AFTER_WRITE["finish"] = finish
    bpy.app.timers.register(_init_default_preset, first_interval=0.2)


def unregister():
    ra.AFTER_WRITE["snapshot"] = None
    ra.AFTER_WRITE["process"] = None
    ra.AFTER_WRITE["finish"] = None
    if crops_running():
        bpy.app.timers.unregister(_crop_tick)
    if bpy.app.timers.is_registered(_init_default_preset):
        bpy.app.timers.unregister(_init_default_preset)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
